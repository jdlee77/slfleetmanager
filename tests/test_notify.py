"""Email notifications: which problems email whom, when, and how often.

Run:  python3 -m unittest discover -s tests -v
Emails go to a fake sender; nothing is sent.
"""
import base64
import datetime as dt
import json
import os
import smtplib
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "receiver"))
import starlink_notify as sn  # noqa: E402
import starlink_receiver as rcv  # noqa: E402

NEWEST, BEHIND_35, BEHIND_70 = "2026.12.10.mr53120", "2026.11.05.mr52000", "2026.10.01.mr51000"
AGENT = {"agent_id": "pi-1", "site": "EOC", "region": "Central", "version": "0.6.0", "interval_s": 60}
GOOD = {"enabled": True, "admin_emails": ["admin@example.com", "esf2@example.com"], "smtp_host": "smtp.example.com",
        "smtp_port": 587, "smtp_security": "starttls", "smtp_user": "fleet@example.com", "from_addr": "",
        "dashboard_url": "http://192.168.1.46:8080/", "daily_summary": False}


def reading(tid, minutes_ago, fw=NEWEST, name=None):
    ts = rcv.now_utc() - dt.timedelta(minutes=minutes_ago)
    return {"ts": rcv.iso(ts), "terminal_id": tid, "dish_name": name or tid, "reachable": True, "state": "CONNECTED",
            "latency_ms": 30, "software_version": fw, "hardware_version": "rev3_proto2"}


def tz_at(hour, now):
    """A time zone where it's `hour` o'clock at `now`."""
    d = (hour - now.hour) % 24
    return dt.timezone(dt.timedelta(hours=d - 24 if d > 12 else d))


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        self.sent = []
        self.broken = None

        def sender(cfg, password, to, subject, body, reply_to=None):
            if self.broken:
                raise smtplib.SMTPAuthenticationError(535, b"bad password")
            self.sent.append({"to": to, "subject": subject, "body": body, "reply_to": reply_to, "password": password})

        self.n = sn.Notifier(self.store, os.path.join(self.tmp.name, "smtp-password"), sender)
        self.now = rcv.now_utc()
        self.n.tz = tz_at(10, self.now)          # mid-morning: custodians can be emailed
        self.n.set_password("app-password-123")
        self.assertIsNone(self.n.save_settings(GOOD))
        self.store.ingest(AGENT, [reading("ut-new", 1, name="Mini")])
        self.store.ingest({**AGENT, "agent_id": "pi-2", "site": "Shelter 3"}, [reading("ut-old", 1, BEHIND_35, "EOC roof")])
        self.store.set_custodian("ut-old", {"name": "Jane Doe", "phone": "555-0100", "email": "jane@example.com", "notes": ""})

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, days=0, hour=None):
        if hour is not None:
            self.n.tz = tz_at(hour, self.now + dt.timedelta(days=days))
        self.sent.clear()
        self.n.tick(self.now + dt.timedelta(days=days))
        return self.sent

    def to(self, who):
        return [m for m in self.sent if m["to"] == ([who] if "@" in who and who != "admin" else GOOD["admin_emails"])]

    def test_settings_are_checked(self):
        for bad, why in (({"admin_emails": "nope"}, "email"), ({"firmware_warn_days": 60, "firmware_crit_days": 30}, "critical"),
                         ({"smtp_security": "none"}, "STARTTLS"), ({"rules": {"rm -rf": {}}}, "unknown"),
                         ({"smtp_port": "25"}, "whole number"), ({"enabled": "yes"}, "true or false"),
                         ({"dashboard_url": "javascript:alert(1)"}, "http")):
            self.assertIn(why, self.n.save_settings({**GOOD, **bad}) or "", bad)
        self.assertIsNone(self.n.save_settings({**GOOD, "admin_emails": "a@example.com, b@example.com"}))
        self.assertEqual(self.n.settings()["admin_emails"], ["a@example.com", "b@example.com"])

    def test_nothing_without_settings(self):
        self.n.save_settings({**GOOD, "enabled": False})
        self.assertEqual(self.tick(), [])
        self.n.save_settings(GOOD)
        self.n.set_password("")
        self.assertIn("password", self.n.status()["problem"])
        self.assertEqual(self.tick(), [])

    def test_firmware_warning_then_critical_then_fixed(self):
        sent = self.tick()
        self.assertEqual(len(sent), 2)                                   # one to the admins, one to the custodian
        admin, = self.to("admin")
        self.assertIn("Warning: EOC roof: Firmware 35 days out of date", admin["subject"])
        self.assertIn("Custodian: Jane Doe, 555-0100, jane@example.com (emailed)", admin["body"])
        self.assertIn(f"the fleet's newest is {NEWEST}", admin["body"])
        jane, = self.to("jane@example.com")
        self.assertIn("Please help", jane["subject"])
        self.assertTrue(jane["body"].startswith("Hello Jane,"))
        self.assertIn("Leave it powered on for at least 24 hours", jane["body"])
        self.assertEqual(jane["reply_to"], GOOD["admin_emails"])
        self.assertEqual(self.tick(), [])                                # nothing new: no email
        self.assertEqual(self.tick(days=3), [])
        self.assertEqual(len(self.tick(days=7)), 2)                      # weekly reminder
        self.assertIn("reminder", self.to("jane@example.com")[0]["subject"])
        # the same dish, now 70 days behind: critical goes out at once
        self.store.ingest({**AGENT, "agent_id": "pi-2"}, [reading("ut-old", 0, BEHIND_70, "EOC roof")])
        self.tick(days=8)
        self.assertIn("CRITICAL: EOC roof: Firmware 70 days out of date", self.to("admin")[0]["subject"])
        self.assertIn("This is critical", self.to("jane@example.com")[0]["body"])
        # updated: resolved to the admins, thanks to the custodian
        self.store.ingest({**AGENT, "agent_id": "pi-2"}, [reading("ut-old", -1, NEWEST, "EOC roof")])  # a minute later
        self.tick(days=9)
        self.assertIn("Resolved: EOC roof", self.to("admin")[0]["subject"])
        self.assertIn("Thank you", self.to("jane@example.com")[0]["subject"])
        self.assertEqual(self.tick(days=20), [])
        kinds = [r[0] for r in self.store.db.execute("SELECT kind FROM events WHERE terminal_id='ut-old' AND kind='Email sent'")]
        self.assertEqual(len(kinds), 8)

    def test_custodian_only_in_the_daytime(self):
        sent = self.tick(hour=23)
        self.assertEqual([m["to"] for m in sent], [GOOD["admin_emails"]])
        sent = self.tick(hour=9)
        self.assertEqual([m["to"] for m in sent], [["jane@example.com"]])   # the admins were told already

    def test_rules_and_terminal_choices(self):
        self.n.save_settings({**GOOD, "rules": {"firmware_warning": {"custodian": False}}})
        self.assertEqual([m["to"] for m in self.tick()], [GOOD["admin_emails"]])
        self.store.db.execute("DELETE FROM notices")
        self.n.save_settings(GOOD)
        self.store.set_terminal_settings("ut-old", "always", False, False)  # don't email this custodian
        self.assertEqual([m["to"] for m in self.tick()], [GOOD["admin_emails"]])
        self.store.set_terminal_settings("ut-old", "always", True, True)    # muted: closes quietly
        self.assertEqual(self.tick(days=1), [])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM notices WHERE closed_ts IS NULL").fetchone()[0], 0)

    def test_offline_only_for_always_on_terminals(self):
        self.store.ingest({**AGENT, "agent_id": "pi-3"}, [reading("ut-kit", 3 * 1440, name="Go-kit")])
        self.store.ingest({**AGENT, "agent_id": "pi-4"}, [reading("ut-tower", 3 * 1440, name="Tower")])
        self.store.set_terminal_settings("ut-kit", "incident", True, False)
        self.store.mark_stale()
        rows = {r["terminal_id"]: r for r in self.store.terminal_rows()}
        kit = rows["ut-kit"]["attention"]
        self.assertIn("standby", [a["key"] for a in kit])
        self.assertEqual({a["level"] for a in kit}, {"info"})                    # not urgent
        self.tick()
        body = self.to("admin")[0]["body"]
        self.assertIn("Offline 3 days", body)
        self.assertIn("Tower", body)
        self.assertNotIn("Go-kit", body)
        self.assertIn("1 critical, 1 warning", self.to("admin")[0]["subject"])
        self.store.set_terminal_settings("ut-tower", "incident", True, False)   # it's a standby kit after all
        self.assertEqual(self.tick(days=1), [])                                  # closed without a "resolved" email

    def test_failed_send_is_retried(self):
        self.broken = True
        self.tick()
        self.assertEqual(self.n.status()["log"][0]["ok"], 0)
        self.assertIn("bad password", self.n.status()["log"][0]["error"])
        self.broken = None
        self.assertEqual(len(self.tick()), 2)                                  # still due

    def test_daily_summary_once_a_day(self):
        self.n.save_settings({**GOOD, "daily_summary": True, "summary_hour": 7, "rules": {
            k: {"admin": False, "custodian": False} for k in sn.KINDS}})
        self.assertEqual(self.tick(hour=6), [])
        summary, = self.tick(hour=7)
        self.assertIn("Daily summary: 1 terminal needs attention", summary["subject"])
        self.assertIn("EOC roof (Shelter 3): Firmware 35 days out of date. Custodian: Jane Doe, 555-0100", summary["body"])
        self.assertEqual(self.tick(hour=8), [])

    def test_failed_pi_update(self):
        self.store.push_update(["pi-2"], "v9.0.0")
        self.store.agent_checkin({**AGENT, "agent_id": "pi-2", "remote_update": True,
                                  "updater": {"state": "error", "message": "no token", "updated_at": rcv.iso(self.now + dt.timedelta(seconds=5))}})
        self.n.save_settings({**GOOD, "rules": {"firmware_warning": {"admin": False, "custodian": False}}})
        self.assertIn("Field Pi pi-2: software update to v9.0.0 failed", self.tick()[0]["subject"])


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        self.store.ingest(AGENT, [reading("ut-1", 1)])
        self.sent = []
        self.notifier = sn.Notifier(self.store, os.path.join(self.tmp.name, "smtp-password"),
                                    lambda cfg, pw, to, subj, body, rt=None: self.sent.append((to, subj)))
        with open(os.path.join(self.tmp.name, "status.json"), "w") as f:
            json.dump({"state": "idle"}, f)
        admin = rcv.Admin(os.path.join(self.tmp.name, "update-request.json"), os.path.join(self.tmp.name, "status.json"))
        dash = rcv.Dashboard(os.path.join(ROOT, "receiver", "web"), rcv.hash_password("right-password", iterations=1000))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), rcv.make_handler(self.store, {"agent-token"}, dash, admin, self.notifier))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.auth = "Basic " + base64.b64encode(b"admin:right-password").decode()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None, auth=None, headers=None):
        h = {"Authorization": auth or self.auth, **({"Content-Type": "application/json"} if body is not None else {}), **(headers or {})}
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_notify_endpoint(self):
        self.assertEqual(self.call("/ui/notify", {"action": "test"}, auth="Basic eDp5")[0], 401)
        self.assertEqual(self.call("/ui/notify", {"action": "test"}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("/ui/notify", {"action": "nope"})[0], 400)
        self.assertEqual(self.call("/ui/notify", {"action": "settings", "settings": {**GOOD, "admin_emails": "x"}})[0], 400)
        self.assertEqual(self.call("/ui/notify", {"action": "settings", "settings": GOOD})[0], 200)
        code, msg = self.call("/ui/notify", {"action": "test"})
        self.assertEqual(code, 502)
        self.assertIn("password", msg)
        self.assertEqual(self.call("/ui/notify", {"action": "password", "password": "s3cret-app-pw"})[0], 200)
        self.assertEqual(os.stat(os.path.join(self.tmp.name, "smtp-password")).st_mode & 0o777, 0o600)
        self.assertEqual(self.call("/ui/notify", {"action": "test"})[0], 200)
        self.assertEqual(self.sent, [(GOOD["admin_emails"], "[Starlink fleet] Test email")])
        code, body = self.call("/ui/admin.json")
        self.assertNotIn("s3cret", body)
        d = json.loads(body)["notify"]
        self.assertTrue(d["password_set"])
        self.assertEqual(d["settings"]["smtp_host"], "smtp.example.com")
        self.assertEqual(d["log"][0]["subject"], "[Starlink fleet] Test email")

    def test_terminal_settings_endpoint(self):
        good = {"terminal_id": "ut-1", "deployment": "incident", "notify_custodian": False, "notify_muted": False}
        self.assertEqual(self.call("/ui/terminal-settings", good, auth="Basic eDp5")[0], 401)
        self.assertEqual(self.call("/ui/terminal-settings", {**good, "deployment": "sometimes"})[0], 400)
        self.assertEqual(self.call("/ui/terminal-settings", {**good, "notify_muted": "no"})[0], 400)
        self.assertEqual(self.call("/ui/terminal-settings", {**good, "terminal_id": "nope"})[0], 404)
        self.assertEqual(self.call("/ui/terminal-settings", good)[0], 200)
        t = json.loads(self.call("/ui/data.json")[1])["terminals"][0]
        self.assertEqual((t["deployment"], t["notify_custodian"], t["notify_muted"]), ("incident", False, False))
        self.assertIn("deployment", self.call("/v1/terminals.csv", auth="Bearer agent-token")[1].splitlines()[0])


if __name__ == "__main__":
    unittest.main()
