"""Email notifications for the Starlink fleet receiver. Standard library only.

Every couple of minutes the receiver calls Notifier.tick(). It works out which
problems each terminal has right now, from the same rules as "Needs attention":

    firmware_warning   firmware this many days behind the fleet's newest (default 30)
    firmware_critical  ... (default 60)
    update_failed      the dish's last firmware update failed
    offline            offline longer than offline_minutes; never for incident-only terminals
    pi_update_failed   a field Pi's software update, pushed from the dashboard, failed

Each problem is a "notice" that stays open until the problem clears. The admin
emails and the custodian get one email when it opens (or gets worse), a reminder
every repeat_days while it lasts, and the admin one when it clears. Everything
due at the same moment goes out as one email per person. Custodians are emailed
only during the day (custodian_start to custodian_end, this Pi's local time).

Which problems email whom is chosen per kind (settings "rules"), and per terminal:
a terminal can be incident-only (offline is normal), muted, or not email its custodian.

The mail account's password is kept in its own file, readable only by the receiver.
"""
from __future__ import annotations

import datetime as dt
import email.message
import email.utils
import json
import logging
import os
import re
import smtplib
import ssl

log = logging.getLogger("starlink-receiver")

# kind: (label for the Admin page, admin on by default, custodian on by default)
KINDS = {
    "firmware_warning": ("Firmware out of date: warning", True, True),
    "firmware_critical": ("Firmware out of date: critical", True, True),
    "update_failed": ("Firmware update failed", True, False),
    "offline": ("Offline (always-on terminals only)", True, False),
    "pi_update_failed": ("Field Pi software update failed", True, False),
}
DEFAULTS = {
    "enabled": False,
    "admin_emails": [],
    "smtp_host": "", "smtp_port": 587, "smtp_security": "starttls", "smtp_user": "", "from_addr": "",
    "dashboard_url": "",
    "rules": {k: {"admin": a, "custodian": c} for k, (_, a, c) in KINDS.items()},
    "resolved": True,
    "firmware_warn_days": 30, "firmware_crit_days": 60,
    "offline_minutes": 60,
    "repeat_days": 7,
    "daily_summary": True, "summary_hour": 7,
    "custodian_start": 8, "custodian_end": 20,
}
EMAIL_RE = re.compile(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+")
HOST_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.\-]{0,252})")
LEVEL_WORD = {"critical": "CRITICAL", "warning": "Warning", "info": "Info"}


def _iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _span(seconds: float) -> str:
    m = seconds / 60
    return f"{m:.0f} min" if m < 90 else f"{m / 60:.0f} h" if m < 48 * 60 else f"{m / 1440:.0f} days"


def validate(body: dict) -> tuple[dict | None, str | None]:
    """Check settings from the Admin page. Returns (settings, None) or (None, error)."""
    if not isinstance(body, dict):
        return None, "expected an object"
    s = json.loads(json.dumps(DEFAULTS))

    def num(key, lo, hi):
        v = body.get(key, s[key])
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not lo <= v <= hi:
            raise ValueError(f"{key.replace('_', ' ')} must be a whole number from {lo} to {hi}")
        s[key] = int(v)

    def text(key, limit):
        v = body.get(key, s[key])
        if not isinstance(v, str) or len(v.strip()) > limit:
            raise ValueError(f"{key.replace('_', ' ')} must be text up to {limit} characters")
        s[key] = v.strip()

    try:
        for key in ("enabled", "resolved", "daily_summary"):
            v = body.get(key, s[key])
            if not isinstance(v, bool):
                raise ValueError(f"{key.replace('_', ' ')} must be true or false")
            s[key] = v
        emails = body.get("admin_emails", [])
        if isinstance(emails, str):
            emails = [e for e in re.split(r"[\s,;]+", emails) if e]
        if not isinstance(emails, list) or not all(isinstance(e, str) for e in emails) or len(emails) > 10:
            raise ValueError("admin emails: up to 10 addresses")
        for e in emails:
            if not EMAIL_RE.fullmatch(e) or len(e) > 200:
                raise ValueError(f"“{e[:60]}” doesn’t look like an email address")
        s["admin_emails"] = list(dict.fromkeys(emails))
        text("smtp_host", 253)
        if s["smtp_host"] and not HOST_RE.fullmatch(s["smtp_host"]):
            raise ValueError("mail server: a name like smtp.gmail.com")
        num("smtp_port", 1, 65535)
        if body.get("smtp_security", s["smtp_security"]) not in ("starttls", "ssl", "none"):
            raise ValueError("security must be starttls, ssl or none")
        s["smtp_security"] = body.get("smtp_security", s["smtp_security"])
        text("smtp_user", 200)
        text("from_addr", 200)
        if s["from_addr"] and not EMAIL_RE.fullmatch(s["from_addr"]):
            raise ValueError("“From” doesn’t look like an email address")
        text("dashboard_url", 200)
        if s["dashboard_url"] and not re.fullmatch(r"https?://[^\s<>\"]+", s["dashboard_url"]):
            raise ValueError("dashboard address must start with http:// or https://")
        rules = body.get("rules", {})
        if not isinstance(rules, dict):
            raise ValueError("rules must be an object")
        for kind, r in rules.items():
            if kind not in KINDS or not isinstance(r, dict) or any(not isinstance(r.get(w, True), bool) for w in ("admin", "custodian")):
                raise ValueError(f"unknown rule {kind[:40]}")
            s["rules"][kind] = {w: r.get(w, s["rules"][kind][w]) for w in ("admin", "custodian")}
        num("firmware_warn_days", 7, 365)
        num("firmware_crit_days", 8, 730)
        if s["firmware_crit_days"] <= s["firmware_warn_days"]:
            raise ValueError("critical must be more days than warning")
        num("offline_minutes", 10, 10080)
        num("repeat_days", 0, 60)
        num("summary_hour", 0, 23)
        num("custodian_start", 0, 23)
        num("custodian_end", 1, 24)
        if s["custodian_end"] <= s["custodian_start"]:
            raise ValueError("custodian hours: the end must be after the start")
        if s["smtp_security"] == "none" and s["smtp_user"]:
            raise ValueError("use STARTTLS or SSL when the mail server needs a sign-in, so the password isn’t sent in the clear")
    except ValueError as e:
        return None, str(e)
    return s, None


def smtp_send(cfg: dict, password: str, to: list[str], subject: str, body: str, reply_to: list[str] | None = None) -> None:
    msg = email.message.EmailMessage()
    msg["From"] = email.utils.formataddr(("Starlink fleet", cfg["from_addr"] or cfg["smtp_user"]))
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain="starlink-fleet.local")
    if reply_to:
        msg["Reply-To"] = ", ".join(reply_to)
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if cfg["smtp_security"] == "ssl":
        s = smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"], context=ctx, timeout=30)
    else:
        s = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=30)
    with s:
        if cfg["smtp_security"] == "starttls":
            s.starttls(context=ctx)
        if cfg["smtp_user"]:
            s.login(cfg["smtp_user"], password)
        s.send_message(msg)


class Notifier:
    def __init__(self, store, secret_path: str, sender=None, tz=None):
        self.store = store
        self.secret_path = secret_path
        self.sender = sender or smtp_send
        self.tz = tz   # None: this machine's local time

    # ------------------------------------------------------------ settings
    def _get(self, key: str):
        row = self.store.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _put(self, key: str, value) -> None:
        self.store.db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                              (key, json.dumps(value)))

    def settings(self) -> dict:
        s = json.loads(json.dumps(DEFAULTS))
        saved = self._get("notify") or {}
        rules = saved.pop("rules", {})
        s.update({k: v for k, v in saved.items() if k in s})
        for k, r in rules.items():
            if k in s["rules"]:
                s["rules"][k].update(r)
        return s

    def save_settings(self, body: dict) -> str | None:
        s, err = validate(body)
        if err:
            return err
        with self.store.lock:
            self._put("notify", s)
            self.store.fw_days = (s["firmware_warn_days"], s["firmware_crit_days"])
        return None

    def password(self) -> str:
        try:
            with open(self.secret_path) as f:
                return f.read().rstrip("\n")
        except OSError:
            return ""

    def set_password(self, pw: str) -> str | None:
        if not isinstance(pw, str) or len(pw) > 500 or "\n" in pw:
            return "the password must be one line of text"
        if not pw:
            if os.path.exists(self.secret_path):
                os.remove(self.secret_path)
            return None
        tmp = self.secret_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(pw + "\n")
        os.replace(tmp, self.secret_path)
        return None

    def problem(self, cfg: dict) -> str | None:
        """Why emails can't be sent with these settings, or None."""
        if not cfg["smtp_host"]:
            return "Add a mail server."
        if not (cfg["from_addr"] or cfg["smtp_user"]):
            return "Add a “From” address."
        if cfg["smtp_user"] and not self.password():
            return "Save the mail account’s password."
        if not cfg["admin_emails"]:
            return "Add at least one admin email."
        return None

    def status(self) -> dict:
        cfg = self.settings()
        with self.store.lock:
            logrows = [dict(r) for r in self.store.db.execute(
                "SELECT ts, role, recipients, subject, ok, error FROM notify_log ORDER BY rowid DESC LIMIT 25")]
            open_n = self.store.db.execute("SELECT COUNT(*) FROM notices WHERE closed_ts IS NULL").fetchone()[0]
        return {"settings": cfg, "password_set": bool(self.password()), "problem": self.problem(cfg),
                "kinds": {k: v[0] for k, v in KINDS.items()}, "log": logrows, "open_notices": open_n}

    # ------------------------------------------------------------ sending
    def _send(self, cfg, role: str, to: list[str], subject: str, body: str, reply_to=None) -> str | None:
        err = None
        try:
            self.sender(cfg, self.password(), to, subject, body, reply_to)
        except (OSError, smtplib.SMTPException, ssl.SSLError, ValueError) as e:
            err = f"{type(e).__name__}: {e}"[:300]
            log.warning("email to %s failed: %s", role, err)
        with self.store.lock:
            self.store.db.execute("INSERT INTO notify_log VALUES (?,?,?,?,?,?)",
                                  (_iso(dt.datetime.now(dt.timezone.utc)), role, ", ".join(to), subject[:200], int(err is None), err))
            self.store.db.execute("DELETE FROM notify_log WHERE rowid NOT IN (SELECT rowid FROM notify_log ORDER BY rowid DESC LIMIT 500)")
        return err

    def send_test(self) -> str | None:
        cfg = self.settings()
        if self.problem(cfg):
            return self.problem(cfg)
        return self._send(cfg, "test", cfg["admin_emails"], "[Starlink fleet] Test email",
                          "This is a test from your Starlink fleet dashboard.\n\nIf you can read this, email notifications work.\n" +
                          self._footer(cfg))

    @staticmethod
    def _footer(cfg) -> str:
        return ("\n--\nStarlink fleet monitoring" + (f"\nDashboard: {cfg['dashboard_url']}" if cfg["dashboard_url"] else "") +
                "\nChange which emails you get: dashboard → Admin → Notifications.\n")

    # ------------------------------------------------------------ what's wrong now
    def conditions(self, cfg: dict, now: dt.datetime) -> tuple[list[dict], set]:
        """Open problems, and the notices to close without a "resolved" email (muted terminals,
        incident-only terminals going offline)."""
        st = self.store
        ref = st.fleet_reference(None)
        conds, quiet = [], set()
        for t in st.db.execute("SELECT * FROM terminals").fetchall():
            tid = t["terminal_id"]
            if t["notify_muted"]:
                quiet.update((tid, g) for g in ("firmware", "update_failed", "offline"))
                continue
            if t["deployment"] == "incident":
                quiet.add((tid, "offline"))
            base = {"subject": tid, "terminal": t,
                    "cust_email": t["cust_email"] if t["notify_cust"] is None or t["notify_cust"] else None}
            reasons = {a["key"]: a for a in st.attention(t, ref, now)}
            fw = reasons.get("firmware_behind")
            if fw:
                crit = fw["level"] == "critical"
                conds.append({**base, "grp": "firmware", "kind": "firmware_critical" if crit else "firmware_warning",
                              "level": fw["level"], "text": fw["text"]})
            if "update_failed" in reasons:
                conds.append({**base, "grp": "update_failed", "kind": "update_failed", "level": "critical",
                              "text": "Firmware update failed"})
            seen = t["last_seen_ts"] or t["last_reading_ts"]
            if "offline" in reasons and seen and (now - _parse(seen)).total_seconds() >= cfg["offline_minutes"] * 60:
                conds.append({**base, "grp": "offline", "kind": "offline", "level": "critical", "text": reasons["offline"]["text"]})
        for a in st.db.execute("SELECT agent_id, want_tag FROM agents WHERE want_failed=1").fetchall():
            conds.append({"subject": "agent:" + a["agent_id"], "terminal": None, "cust_email": None, "grp": "pi_update",
                          "kind": "pi_update_failed", "level": "warning",
                          "text": f"Field Pi {a['agent_id']}: software update to {a['want_tag']} failed"})
        return conds, quiet

    # ------------------------------------------------------------ the regular run
    def tick(self, now: dt.datetime | None = None) -> None:
        cfg = self.settings()
        if not cfg["enabled"] or self.problem(cfg):
            return
        now = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        local = now.astimezone(self.tz)
        day_ok = cfg["custodian_start"] <= local.hour < cfg["custodian_end"]
        repeat = dt.timedelta(days=cfg["repeat_days"]) if cfg["repeat_days"] else None

        def due(ts):
            return ts is None or (repeat is not None and now - _parse(ts) >= repeat)

        admin_items, cust = [], {}   # cust: email -> list of items
        st = self.store
        with st.lock:
            conds, quiet = self.conditions(cfg, now)
            opened = {(n["subject"], n["grp"]): dict(n) for n in st.db.execute("SELECT * FROM notices WHERE closed_ts IS NULL")}
            live = set()
            for c in conds:
                key = (c["subject"], c["grp"])
                live.add(key)
                n = opened.get(key)
                worse = False
                if n and n["kind"] != c["kind"]:   # warning <-> critical: a new notice
                    worse = c["level"] == "critical"
                    st.db.execute("UPDATE notices SET closed_ts=? WHERE id=?", (_iso(now), n["id"]))
                    n = None
                if n is None:
                    cur = st.db.execute("INSERT INTO notices (subject, grp, kind, level, text, opened_ts) VALUES (?,?,?,?,?,?)",
                                        (c["subject"], c["grp"], c["kind"], c["level"], c["text"], _iso(now)))
                    n = {"id": cur.lastrowid, "admin_ts": None, "cust_ts": None, "admin_n": 0, "cust_n": 0, "opened_ts": _iso(now)}
                else:
                    st.db.execute("UPDATE notices SET text=? WHERE id=?", (c["text"], n["id"]))
                rule = cfg["rules"][c["kind"]]
                item = {**c, "notice": n, "worse": worse}
                if rule["admin"] and due(n["admin_ts"]):
                    admin_items.append({**item, "how": "new" if n["admin_ts"] is None else "reminder"})
                if rule["custodian"] and c["cust_email"] and day_ok and due(n["cust_ts"]):
                    cust.setdefault(c["cust_email"].lower(), []).append({**item, "how": "new" if n["cust_ts"] is None else "reminder"})
            for key, n in opened.items():
                if key in live:
                    continue
                st.db.execute("UPDATE notices SET closed_ts=? WHERE id=?", (_iso(now), n["id"]))
                if key in quiet:
                    continue
                t = st.db.execute("SELECT * FROM terminals WHERE terminal_id=?", (n["subject"],)).fetchone()
                item = {"subject": n["subject"], "terminal": t, "grp": n["grp"], "kind": n["kind"], "level": "info",
                        "text": n["text"], "notice": n, "how": "resolved"}
                if cfg["resolved"] and n["admin_ts"]:
                    admin_items.append(item)
                if n["cust_ts"] and t is not None and t["cust_email"] and day_ok:
                    cust.setdefault(t["cust_email"].lower(), []).append(item)
            ref = st.fleet_reference(None)

        if admin_items:
            subject, body = self.admin_email(cfg, admin_items, ref, local)
            if self._send(cfg, "admin", cfg["admin_emails"], subject, body) is None:
                self._mark(admin_items, "admin", now)
        for addr, items in cust.items():
            subject, body = self.custodian_email(cfg, items, ref)
            if self._send(cfg, "custodian", [addr], subject, body, reply_to=cfg["admin_emails"]) is None:
                self._mark(items, "cust", now)
        self.daily_summary(cfg, now, local)

    def _mark(self, items, who: str, now) -> None:
        with self.store.lock:
            for it in items:
                if it["how"] != "resolved":
                    self.store.db.execute(f"UPDATE notices SET {who}_ts=?, {who}_n={who}_n+1 WHERE id=?", (_iso(now), it["notice"]["id"]))
                tid = it["subject"]
                if not tid.startswith("agent:"):
                    who_text = "admin" if who == "admin" else "custodian"
                    self.store._event(_iso(now), tid, "Email sent", f"To the {who_text}: {it['text']}" +
                                      (" (resolved)" if it["how"] == "resolved" else " (reminder)" if it["how"] == "reminder" else ""),
                                      "info")

    # ------------------------------------------------------------ the emails
    @staticmethod
    def _where(t) -> str:
        if t is None:
            return ""
        return f"“{t['name'] or t['terminal_id']}”" + (f" at {t['site']}" if t["site"] else "") + (f", {t['region']}" if t["region"] else "")

    def admin_email(self, cfg, items, ref, local) -> tuple[str, str]:
        crit = [i for i in items if i["how"] != "resolved" and i["level"] == "critical"]
        warn = [i for i in items if i["how"] != "resolved" and i["level"] != "critical"]
        done = [i for i in items if i["how"] == "resolved"]
        if len(items) == 1:
            i = items[0]
            name = i["terminal"]["name"] if i["terminal"] is not None else i["subject"][6:]
            head = "Resolved" if i["how"] == "resolved" else LEVEL_WORD[i["level"]] + (" reminder" if i["how"] == "reminder" else "")
            subject = f"[Starlink fleet] {head}: {name}: {i['text']}"
        else:
            parts = [f"{len(crit)} critical" if crit else "", f"{len(warn)} warning{'s' if len(warn) != 1 else ''}" if warn else "",
                     f"{len(done)} resolved" if done else ""]
            subject = "[Starlink fleet] " + ", ".join(p for p in parts if p)
        L = [f"Starlink fleet notifications, {local:%d %b %Y %H:%M} local", ""]
        for title, group in (("NEEDS ACTION", [i for i in items if i["how"] == "new"]),
                             ("STILL OPEN (reminder)", [i for i in items if i["how"] == "reminder"]),
                             ("RESOLVED", done)):
            if not group:
                continue
            L += [title, ""]
            for i in sorted(group, key=lambda x: x["level"] != "critical"):
                t = i["terminal"]
                lvl = "" if i["how"] == "resolved" else LEVEL_WORD[i["level"]] + ": "
                L.append(f"- {lvl}{i['text']}" + (f" — {self._where(t)}" if t is not None else ""))
                if i["how"] == "resolved":
                    L.append(f"  Was open for {_span((local - _parse(i['notice']['opened_ts'])).total_seconds())}.")
                    continue
                if t is not None:
                    if i["grp"] == "firmware":
                        L.append(f"  Firmware {t['software_version']}; the fleet's newest is {ref.get('firmware_newest') or 'unknown'}.")
                    seen = t["last_seen_ts"] or t["last_reading_ts"]
                    L.append(f"  Status {t['status']}" + (f", last seen {seen[:16].replace('T', ' ')}Z" if seen else "") +
                             (", incident-only terminal" if t["deployment"] == "incident" else "") + ".")
                    who = ", ".join(x for x in (t["cust_name"], t["cust_phone"], t["cust_email"]) if x)
                    emailed = i["cust_email"] and cfg["rules"][i["kind"]]["custodian"]
                    L.append(f"  Custodian: {who}" + (" (emailed)" if emailed else "") if who else "  Custodian: none on file")
                    L.append(f"  Terminal ID {t['terminal_id']}")
                if i["how"] == "reminder":
                    L.append(f"  Open for {_span((local - _parse(i['notice']['opened_ts'])).total_seconds())}.")
                L.append("")
        return subject, "\n".join(L).rstrip() + "\n" + self._footer(cfg)

    def custodian_email(self, cfg, items, ref) -> tuple[str, str]:
        t0 = items[0]["terminal"]
        first = (t0["cust_name"] or "").split(" ")[0]
        open_items = [i for i in items if i["how"] != "resolved"]
        if not open_items:
            names = ", ".join(sorted({self._where(i["terminal"]) for i in items}))
            return (f"[Starlink fleet] Thank you: {t0['name']} is back in good shape",
                    f"Hello{' ' + first if first else ''},\n\nThe Starlink terminal {names} is fine again "
                    f"({'; '.join(i['text'].lower() for i in items)}: resolved). Thank you for your help!\n" + self._footer_c(cfg))
        crit = any(i["level"] == "critical" for i in open_items)
        again = all(i["how"] == "reminder" for i in open_items)
        subject = (f"[Starlink fleet] {'Action needed' if crit else 'Please help'}: Starlink terminal {t0['name']}" +
                   (" (reminder)" if again else ""))
        L = [f"Hello{' ' + first if first else ''},", ""]
        by_t = {}
        for i in open_items:
            by_t.setdefault(i["subject"], []).append(i)
        for tid, its in by_t.items():
            t = its[0]["terminal"]
            L.append(f"The Starlink terminal {self._where(t)} needs your help:")
            for i in its:
                if i["grp"] == "firmware":
                    L.append(f"- Its software (firmware) is out of date: {i['text'].lower().replace('firmware ', '')}." +
                             (" This is critical: it must be updated to stay ready for deployment." if i["level"] == "critical"
                              else " It needs updating to stay ready for deployment."))
                elif i["grp"] == "update_failed":
                    L.append("- Its last software update failed.")
                elif i["grp"] == "offline":
                    seen = t["last_seen_ts"] or t["last_reading_ts"]
                    L.append("- It is offline" + (f": it last connected {seen[:16].replace('T', ' ')} UTC." if seen else "."))
            L.append(f"  Terminal ID: {tid}")
            L.append("")
        grps = {i["grp"] for i in open_items}
        L.append("Could you please:")
        n = 1
        L.append(f"{n}. Set it up where it has a clear view of the sky, plug it in and power it on" +
                 (" (check the cable between the dish and its router too)." if "offline" in grps else "."))
        n += 1
        if "update_failed" in grps:
            L.append(f"{n}. If it was already on, restart it: unplug the power for 30 seconds, then plug it back in.")
            n += 1
        if grps & {"firmware", "update_failed"}:
            L.append(f"{n}. Leave it powered on for at least 24 hours (overnight is ideal). It downloads and installs the "
                     "latest software by itself; you don't need to do anything else.")
            n += 1
        L.append(f"{n}. Reply to this email when that's done, or if anything looks damaged or you need help.")
        L += ["", "Thank you!"]
        return subject, "\n".join(L) + "\n" + self._footer_c(cfg)

    @staticmethod
    def _footer_c(cfg) -> str:
        return "\n--\nSent by the Starlink fleet monitoring system. Replies go to the fleet administrator.\n"

    def daily_summary(self, cfg, now, local) -> None:
        if not cfg["daily_summary"] or local.hour != cfg["summary_hour"]:   # only in that hour: no surprise summary at night
            return
        today = local.date().isoformat()
        with self.store.lock:
            if (self._get("notify_state") or {}).get("summary_date") == today:
                return
            self._put("notify_state", {"summary_date": today})
            ref = self.store.fleet_reference(None)
            rows = []
            counts = {"Online": 0, "Degraded": 0, "Offline": 0}
            standby = 0
            for t in self.store.db.execute("SELECT * FROM terminals ORDER BY site, name").fetchall():
                counts[t["status"]] = counts.get(t["status"], 0) + 1
                if t["deployment"] == "incident" and t["status"] == "Offline":
                    standby += 1
                if t["notify_muted"]:
                    continue
                urgent = [a for a in self.store.attention(t, ref, now) if a["level"] != "info"]
                if urgent:
                    rows.append((max(a["weight"] for a in urgent), t, urgent))
        if not rows:
            return
        rows.sort(key=lambda r: -r[0])
        L = [f"Starlink fleet daily summary, {local:%A %d %b %Y}", "",
             f"Terminals: {sum(counts.values())} | Online {counts.get('Online', 0)} | Degraded {counts.get('Degraded', 0)} | "
             f"Offline {counts.get('Offline', 0)}" + (f" ({standby} incident-only, offline is normal)" if standby else ""),
             f"Newest firmware in the fleet: {ref.get('firmware_newest') or 'unknown'}", "",
             f"Needs attention ({len(rows)}):"]
        for _, t, urgent in rows:
            who = ", ".join(x for x in (t["cust_name"], t["cust_phone"]) if x)
            L.append(f"- {t['name']} ({t['site'] or 'no site'}): " + "; ".join(
                (LEVEL_WORD[a['level']] + ': ' if a['level'] == 'critical' else '') + a["text"] for a in urgent) +
                (f". Custodian: {who}" if who else ""))
        self._send(cfg, "summary", cfg["admin_emails"],
                   f"[Starlink fleet] Daily summary: {len(rows)} terminal{'s need' if len(rows) != 1 else ' needs'} attention",
                   "\n".join(L) + "\n" + self._footer(cfg))
