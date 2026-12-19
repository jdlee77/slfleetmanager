#!/usr/bin/env python3
"""Central receiver for Starlink field agents.

Accepts readings from agents, keeps them in SQLite, detects outages
(including sites that stop reporting at all), and serves CSV files in the
same columns the fleet dashboard uses.

Endpoints (all require  Authorization: Bearer <token>):
    POST /v1/readings          agents send {"agent": {...}, "readings": [...]}; the reply carries
                               {"update": {"id", "tag"}} while the dashboard wants that agent updated
    GET  /v1/terminals.csv     current state of every terminal
    GET  /v1/hourly.csv        hourly status per terminal, last 24 hours
    GET  /v1/outages.csv       outages that overlap the last 24 hours
    GET  /v1/events.csv        status changes, reboots, firmware and alert events
    GET  /healthz              no auth; returns "ok"

With --dashboard-password-file, it also serves a web dashboard for people:
    GET  /                     the dashboard (files in web/ next to this script)
    GET  /ui/data.json         everything the dashboard shows
    GET  /ui/series.json       one terminal's readings, ?terminal=ID&hours=6
    GET  /ui/export/<name>.csv the four CSV files, for download
    GET  /ui/admin.json        software version and updates, this machine's health, field Pi versions
    POST /ui/admin             ask the updater to {"action": "check"}, {"action": "install", "tag"},
                               {"action": "settings", "auto_install"} or {"action": "token", "token"}
    POST /ui/location          pin a terminal on the map: {"terminal_id", "lat", "lon"},
                               or {"terminal_id", "clear": true} to remove the pin
    POST /ui/custodian         who looks after a terminal: {"terminal_id", "name", "phone", "email",
                               "notes"} (all blank removes it)
    POST /ui/notify            email notifications: {"action": "settings", "settings": {...}},
                               {"action": "password", "password"} or {"action": "test"}
    POST /ui/terminal-settings {"terminal_id", "deployment": "always"|"incident", "notify_custodian",
                               "notify_muted"}
    POST /ui/push-update       update field Pis remotely: {"agents": [agent_id, ...] or "all"},
                               or {"agents": [...], "cancel": true}
These take a browser sign-in (HTTP Basic, user "admin") with the dashboard
password, or the agent Bearer token. Create the password file with:
    starlink_receiver.py hash-password > dashboard.pw   (reads the password from stdin)

Standard library only. Put it behind HTTPS (Caddy, nginx, or a Tailscale
address) before agents send over the internet.

    starlink_receiver.py --db fleet.db --port 8080 --token-file tokens.txt
"""
from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import gzip
import hashlib
import hmac
import io
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import starlink_notify  # noqa: E402  (next to this file)

log = logging.getLogger("starlink-receiver")

# Thresholds for "Degraded". Tune to your fleet.
DEGRADED_LATENCY_MS = 60
DEGRADED_OBSTRUCTION = 0.02   # fraction of sky obstructed
DEGRADED_DROP_RATE = 0.05     # fraction of pings lost
STALE_AFTER_INTERVALS = 3     # missed check-ins before a terminal is marked offline
RETENTION_DAYS = 8
MAX_BODY = 5 * 1024 * 1024


def _read_version() -> str:
    for p in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION"),
              os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERSION")):
        try:
            with open(p) as f:
                return f.read().strip()
        except OSError:
            pass
    return "0.6.0"


RECEIVER_VERSION = _read_version()

UPDATE_STATES = {
    "IDLE": "Up to date", "FETCHING": "Downloading", "PRE_CHECK": "Installing", "WRITING": "Installing",
    "POST_CHECK": "Installing", "REBOOT_REQUIRED": "Reboot required", "FAULTED": "Update failed",
    "DISABLED": "Updates disabled",
}
CAUSES = {
    "OBSTRUCTED": "Obstructed", "SEARCHING": "No satellites scheduled", "NO_SATS": "No satellites",
    "NO_DOWNLINK": "No downlink", "NO_PINGS": "No pings", "BOOTING": "Rebooting", "STOWED": "Stowed",
    "THERMAL_SHUTDOWN": "Thermal shutdown", "SLEEPING": "Sleeping (power save)", "UNKNOWN": "Unknown",
}
TERMINAL_COLUMNS = ["terminal_id", "name", "site", "region", "lat", "lon", "hardware", "plan", "status",
                    "latency_ms", "downlink_mbps", "uplink_mbps", "obstruction_pct", "uptime_24h_pct",
                    "data_used_gb", "data_allowance_gb", "software_version", "update_state",
                    "hours_since_reboot", "alerts", "last_seen",
                    # added after the prototype's columns, so they stay first and in order
                    "needs_attention", "custodian_name", "custodian_phone", "custodian_email", "custodian_notes",
                    "deployment"]

# "Needs attention": firmware this many days older than the fleet's newest is a warning, then
# critical (both can be changed on the Admin page), and firmware unchanged this long is stale.
FIRMWARE_WARN_DAYS = starlink_notify.DEFAULTS["firmware_warn_days"]
FIRMWARE_CRIT_DAYS = starlink_notify.DEFAULTS["firmware_crit_days"]
FIRMWARE_STALE_DAYS = 30
DEPLOYMENTS = {"always": "Always on", "incident": "Incident only (offline is normal)"}
CUSTODIAN_FIELDS = {"name": 100, "phone": 40, "email": 120, "notes": 500}  # field -> max length

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
  terminal_id TEXT NOT NULL, ts TEXT NOT NULL, status TEXT NOT NULL, interval_s INTEGER,
  latency_ms REAL, downlink_mbps REAL, uplink_mbps REAL, obstruction_pct REAL, raw TEXT,
  PRIMARY KEY (terminal_id, ts));
CREATE TABLE IF NOT EXISTS terminals (
  terminal_id TEXT PRIMARY KEY, name TEXT, site TEXT, region TEXT, agent_id TEXT, lat REAL, lon REAL,
  hardware TEXT, software_version TEXT, update_state TEXT, alerts TEXT, uptime_s REAL,
  status TEXT, cause TEXT, latency_ms REAL, downlink_mbps REAL, uplink_mbps REAL, obstruction_pct REAL,
  interval_s INTEGER, last_reading_ts TEXT, last_seen_ts TEXT, plan TEXT, data_allowance_gb REAL,
  loc_source TEXT, loc_ts TEXT, pin_lat REAL, pin_lon REAL, pin_ts TEXT, agent_version TEXT);
CREATE TABLE IF NOT EXISTS outages (
  id INTEGER PRIMARY KEY, terminal_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT, cause TEXT);
CREATE TABLE IF NOT EXISTS events (
  ts TEXT NOT NULL, terminal_id TEXT NOT NULL, kind TEXT, detail TEXT, severity TEXT);
CREATE TABLE IF NOT EXISTS agents (
  agent_id TEXT PRIMARY KEY, remote INTEGER, updater TEXT, checkin_ts TEXT,
  want_tag TEXT, want_id TEXT, want_ts TEXT, want_failed INTEGER);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS notices (
  id INTEGER PRIMARY KEY, subject TEXT NOT NULL, grp TEXT NOT NULL, kind TEXT, level TEXT, text TEXT,
  opened_ts TEXT, admin_ts TEXT, admin_n INTEGER DEFAULT 0, cust_ts TEXT, cust_n INTEGER DEFAULT 0, closed_ts TEXT);
CREATE INDEX IF NOT EXISTS notices_open ON notices(closed_ts);
CREATE TABLE IF NOT EXISTS notify_log (ts TEXT, role TEXT, recipients TEXT, subject TEXT, ok INTEGER, error TEXT);
CREATE INDEX IF NOT EXISTS readings_ts ON readings(ts);
CREATE INDEX IF NOT EXISTS outages_open ON outages(terminal_id, end);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
"""


NEW_TERMINAL_COLUMNS = [("loc_source", "TEXT"), ("loc_ts", "TEXT"), ("pin_lat", "REAL"),
                        ("pin_lon", "REAL"), ("pin_ts", "TEXT"), ("agent_version", "TEXT"),
                        # v0.4: when the current firmware was first seen (fw_floor=1: it was already
                        # installed then), the last reading the dish answered, and its custodian
                        ("fw_since", "TEXT"), ("fw_floor", "INTEGER"), ("seen_latency_ms", "REAL"),
                        ("seen_downlink_mbps", "REAL"), ("seen_uplink_mbps", "REAL"), ("seen_obstruction_pct", "REAL"),
                        ("cust_name", "TEXT"), ("cust_phone", "TEXT"), ("cust_email", "TEXT"), ("cust_notes", "TEXT"),
                        ("cust_ts", "TEXT"),
                        # v0.6: incident-only terminals (offline is normal) and per-terminal email choices
                        ("deployment", "TEXT"), ("notify_muted", "INTEGER"), ("notify_cust", "INTEGER")]
# Where a reported position came from (the reading's "loc_source"); a map pin is "map".
LOCATION_SOURCES = {"dish": "Dish GPS", "gps": "GPS on the Pi", "router": "Router GPS",
                    "fixed": "Fixed in settings", "map": "Pinned on the map"}


def vkey(v) -> tuple:
    """Sort key for version strings: 0.3.1, v0.4.0, incontrol-0.3.1, 2026.12.09.mr53120."""
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "")))


def firmware_date(v) -> dt.date | None:
    """Starlink firmware is named by build date, like 2026.12.09.mr53120. Older hash names have none."""
    m = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})\b", str(v or ""))
    try:
        return dt.date(int(m[1]), int(m[2]), int(m[3])) if m else None
    except ValueError:
        return None


def span_text(seconds: float) -> str:
    m = max(0, int(seconds // 60))
    if m < 60:
        return f"{m} min"
    if m < 48 * 60:
        return f"{m // 60} h"
    return f"{m // 1440} days"


def valid_position(lat, lon) -> bool:
    return (isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and not isinstance(lat, bool)
            and not isinstance(lon, bool) and -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0))


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def classify(r: dict) -> tuple[str, str | None]:
    """Status and outage cause for one reading."""
    if not r.get("reachable"):
        return "Offline", "Dish not answering agent"
    state = r.get("state") or "UNKNOWN"
    if state != "CONNECTED":
        return "Offline", CAUSES.get(state, state.replace("_", " ").title())
    lat, obs, drop = r.get("latency_ms"), r.get("fraction_obstructed"), r.get("drop_rate")
    if r.get("alerts") or (lat and lat > DEGRADED_LATENCY_MS) or (obs and obs > DEGRADED_OBSTRUCTION) \
            or (drop and drop > DEGRADED_DROP_RATE) or r.get("currently_obstructed"):
        return "Degraded", None
    return "Online", None


def nice_alert(a: str) -> str:
    return a.replace("_", " ").capitalize()


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(terminals)")}
        for col, kind in NEW_TERMINAL_COLUMNS:  # databases made by older versions
            if col not in have:
                self.db.execute(f"ALTER TABLE terminals ADD COLUMN {col} {kind}")
        # firmware dates for databases made before v0.4: the last update event, else the first reading
        self.db.execute(
            "UPDATE terminals SET fw_since = COALESCE("
            " (SELECT MAX(ts) FROM events e WHERE e.terminal_id=terminals.terminal_id AND e.kind='Firmware updated'),"
            " (SELECT MIN(ts) FROM readings r WHERE r.terminal_id=terminals.terminal_id), last_seen_ts),"
            " fw_floor = NOT EXISTS (SELECT 1 FROM events e WHERE e.terminal_id=terminals.terminal_id"
            " AND e.kind='Firmware updated') WHERE fw_since IS NULL AND software_version IS NOT NULL")
        self.lock = threading.Lock()
        saved = self.db.execute("SELECT value FROM settings WHERE key='notify'").fetchone()
        saved = json.loads(saved[0]) if saved else {}
        self.fw_days = (saved.get("firmware_warn_days", FIRMWARE_WARN_DAYS), saved.get("firmware_crit_days", FIRMWARE_CRIT_DAYS))

    # ------------------------------------------------------------ ingest
    def ingest(self, agent: dict, readings: list[dict]) -> int:
        n = 0
        with self.lock:
            self.db.execute("BEGIN")
            try:
                for r in sorted(readings, key=lambda x: x.get("ts", "")):
                    if self._ingest_one(agent, r):
                        n += 1
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise
        return n

    def _event(self, ts, tid, kind, detail, severity):
        self.db.execute("INSERT INTO events VALUES (?,?,?,?,?)", (ts, tid, kind, detail, severity))

    def _ingest_one(self, agent: dict, r: dict) -> bool:
        ts = r.get("ts")
        if not ts:
            return False
        ts = iso(parse(ts))
        tid = r.get("terminal_id") or f"{agent.get('agent_id', 'agent')}:{r.get('dish_name', 'dish')}"
        status, cause = classify(r)
        down = (r.get("downlink_bps") or 0) / 1e6 if r.get("reachable") else None
        up = (r.get("uplink_bps") or 0) / 1e6 if r.get("reachable") else None
        obs = r["fraction_obstructed"] * 100 if r.get("fraction_obstructed") is not None else None
        cur = self.db.execute(
            "INSERT OR IGNORE INTO readings VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, ts, status, r.get("interval_s") or agent.get("interval_s"), r.get("latency_ms") if r.get("reachable") else None,
             down, up, obs, json.dumps(r)))
        if cur.rowcount == 0:
            return False  # duplicate (agent re-sent after a timeout)

        prev = self.db.execute("SELECT * FROM terminals WHERE terminal_id=?", (tid,)).fetchone()
        if prev and prev["last_reading_ts"] and ts <= prev["last_reading_ts"]:
            return True  # late reading: kept for history, doesn't change current state

        name = r.get("dish_name") or tid
        if not prev:
            self.db.execute("INSERT INTO terminals (terminal_id, name, status) VALUES (?,?,?)", (tid, name, "New"))
            self._event(ts, tid, "First seen", f"Reporting from {agent.get('site', '')}", "info")
            prev = self.db.execute("SELECT * FROM terminals WHERE terminal_id=?", (tid,)).fetchone()

        # status transitions -> outages and events
        was_off = prev["status"] == "Offline"
        if status == "Offline" and not was_off:
            self.db.execute("INSERT INTO outages (terminal_id, start, cause) VALUES (?,?,?)", (tid, ts, cause))
            self._event(ts, tid, "Went offline", cause, "critical")
        elif status != "Offline" and was_off:
            self._close_outage(tid, ts)
        elif status == "Offline" and was_off and prev["cause"] == "Agent not reporting":
            pass  # still down; agent came back but dish didn't

        if r.get("reachable"):
            if prev["software_version"] and r.get("software_version") and r["software_version"] != prev["software_version"]:
                self._event(ts, tid, "Firmware updated", f"Installed {r['software_version']}", "info")
            if prev["uptime_s"] is not None and r.get("uptime_s") is not None and r["uptime_s"] < prev["uptime_s"]:
                self._event(ts, tid, "Rebooted", f"Up {int(r['uptime_s'] // 60)} min", "info")
            old_alerts = set(filter(None, (prev["alerts"] or "").split("; ")))
            new_alerts = {nice_alert(a) for a in r.get("alerts") or []}
            for a in sorted(new_alerts - old_alerts):
                self._event(ts, tid, "Alert raised", a, "warning")
            for a in sorted(old_alerts - new_alerts):
                self._event(ts, tid, "Alert cleared", a, "info")
            upd = UPDATE_STATES.get(r.get("software_update_state") or "", r.get("software_update_state") or "")
            if upd == "Update failed" and prev["update_state"] != "Update failed":
                self._event(ts, tid, "Update failed", f"On {r.get('software_version')}", "warning")
        else:
            new_alerts, upd = None, None

        fields = {
            "name": name, "site": agent.get("site"), "region": agent.get("region"), "agent_id": agent.get("agent_id"),
            "agent_version": str(agent.get("version") or "")[:40] or None,
            "status": status, "cause": cause, "last_reading_ts": ts,
            "interval_s": r.get("interval_s") or agent.get("interval_s") or 60,
            "latency_ms": r.get("latency_ms") if r.get("reachable") else None,
            "downlink_mbps": down, "uplink_mbps": up, "obstruction_pct": obs,
        }
        if r.get("reachable"):
            fields.update(last_seen_ts=ts, hardware=r.get("hardware_version"), software_version=r.get("software_version"),
                          update_state=upd, alerts="; ".join(sorted(new_alerts)), uptime_s=r.get("uptime_s"),
                          seen_latency_ms=r.get("latency_ms"), seen_downlink_mbps=down, seen_uplink_mbps=up,
                          seen_obstruction_pct=obs)
            if r.get("software_version") and r["software_version"] != prev["software_version"]:
                # first seen now; for a new terminal it was already installed (fw_floor)
                fields.update(fw_since=ts, fw_floor=0 if prev["software_version"] else 1)
        if valid_position(r.get("lat"), r.get("lon")):
            src = r.get("loc_source") if r.get("loc_source") in LOCATION_SOURCES else "dish"
            fields.update(lat=r["lat"], lon=r["lon"], loc_source=src, loc_ts=ts)
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE terminals SET {sets} WHERE terminal_id=?", (*fields.values(), tid))
        return True

    def _close_outage(self, tid: str, ts: str):
        o = self.db.execute("SELECT id, start FROM outages WHERE terminal_id=? AND end IS NULL ORDER BY start DESC LIMIT 1",
                            (tid,)).fetchone()
        if o:
            self.db.execute("UPDATE outages SET end=? WHERE id=?", (ts, o["id"]))
            mins = (parse(ts) - parse(o["start"])).total_seconds() / 60
            self._event(ts, tid, "Back online", f"After {mins:.0f} min", "info")
        self.db.execute("UPDATE outages SET end=? WHERE terminal_id=? AND end IS NULL", (ts, tid))

    # ------------------------------------------------------------ map pins
    def set_pin(self, tid: str, lat: float | None, lon: float | None) -> bool:
        """Pin a terminal on the map (or remove the pin with None). The pin wins over reported positions."""
        with self.lock:
            if not self.db.execute("SELECT 1 FROM terminals WHERE terminal_id=?", (tid,)).fetchone():
                return False
            ts = iso(now_utc())
            self.db.execute("UPDATE terminals SET pin_lat=?, pin_lon=?, pin_ts=? WHERE terminal_id=?",
                            (lat, lon, ts if lat is not None else None, tid))
            if lat is None:
                self._event(ts, tid, "Location pin removed", "Back to the reported position, if any", "info")
            else:
                self._event(ts, tid, "Location pinned", f"Set on the map at {lat:.5f}, {lon:.5f}", "info")
        return True

    def set_custodian(self, tid: str, cust: dict) -> bool:
        """Save who looks after a terminal on site (all fields blank removes it)."""
        with self.lock:
            if not self.db.execute("SELECT 1 FROM terminals WHERE terminal_id=?", (tid,)).fetchone():
                return False
            ts = iso(now_utc())
            vals = [cust.get(k) or None for k in CUSTODIAN_FIELDS]
            self.db.execute("UPDATE terminals SET cust_name=?, cust_phone=?, cust_email=?, cust_notes=?, cust_ts=? "
                            "WHERE terminal_id=?", (*vals, ts if any(vals) else None, tid))
            self._event(ts, tid, "Custodian updated" if any(vals) else "Custodian removed",
                        cust.get("name") or ("Contact details saved" if any(vals) else ""), "info")
        return True

    def set_terminal_settings(self, tid: str, deployment: str, notify_custodian: bool, muted: bool) -> bool:
        """Incident-only or always on, and which emails this terminal sends."""
        with self.lock:
            if not self.db.execute("SELECT 1 FROM terminals WHERE terminal_id=?", (tid,)).fetchone():
                return False
            self.db.execute("UPDATE terminals SET deployment=?, notify_cust=?, notify_muted=? WHERE terminal_id=?",
                            (deployment, int(notify_custodian), int(muted), tid))
            self._event(iso(now_utc()), tid, "Notification settings changed",
                        f"{DEPLOYMENTS[deployment]}; custodian emails {'on' if notify_custodian else 'off'}"
                        f"{'; all emails muted' if muted else ''}", "info")
        return True

    # ------------------------------------------------------------ remote software updates
    # The dashboard can't reach field Pis (they're behind cellular, Peplinks and firewalls), so it
    # answers them instead: while an update is wanted, every reply to that agent carries
    # {"update": {"id", "tag"}}. A v0.5+ agent hands it to its own updater once per id; the updater
    # only installs the latest release from GitHub whose SHA-256 matches. The agent reports the
    # updater's status with each batch, and the order is done when the agent reports the new version.

    def agent_checkin(self, agent: dict) -> dict | None:
        """Note what an agent said about its updater. Returns the update to ask it for, or None."""
        aid = agent.get("agent_id")
        if not isinstance(aid, str) or not aid or len(aid) > 200:
            return None
        upd = agent.get("updater") if isinstance(agent.get("updater"), dict) else None
        upd_json = json.dumps(upd)[:4000] if upd is not None else None
        remote = 1 if agent.get("remote_update") is True else 0
        ts = iso(now_utc())
        version = str(agent.get("version") or "")
        with self.lock:
            self.db.execute(
                "INSERT INTO agents (agent_id, remote, updater, checkin_ts) VALUES (?,?,?,?) ON CONFLICT(agent_id) "
                "DO UPDATE SET remote=excluded.remote, updater=excluded.updater, checkin_ts=excluded.checkin_ts",
                (aid, remote, upd_json, ts))
            row = self.db.execute("SELECT * FROM agents WHERE agent_id=?", (aid,)).fetchone()
            tag = row["want_tag"]
            if not tag:
                return None
            if version and vkey(version) >= vkey(tag):
                self.db.execute("UPDATE agents SET want_tag=NULL, want_id=NULL, want_ts=NULL, want_failed=NULL "
                                "WHERE agent_id=?", (aid,))
                self._agent_event(aid, "Pi software updated", f"{aid} now runs {version}", "info")
                return None
            if upd and not row["want_failed"] and self._push_failed(upd, tag, row["want_ts"]):
                self.db.execute("UPDATE agents SET want_failed=1 WHERE agent_id=?", (aid,))
                self._agent_event(aid, "Pi update failed", f"{aid}: {upd.get('message') or 'see the Admin page'}"[:300],
                                  "warning")
            return {"id": row["want_id"], "tag": tag}

    @staticmethod
    def _push_failed(upd: dict, tag: str, since: str | None) -> bool:
        """The updater reported an error, or a failed install of this tag, after the order was made."""
        since = since or ""
        last = upd.get("last_result") if isinstance(upd.get("last_result"), dict) else {}
        if last.get("ok") is False and vkey(str(last.get("tag") or "")) == vkey(tag) and str(last.get("at") or "") >= since:
            return True
        return upd.get("state") == "error" and str(upd.get("updated_at") or "") >= since

    def _agent_event(self, aid: str, kind: str, detail: str, severity: str) -> None:
        ts = iso(now_utc())
        for r in self.db.execute("SELECT terminal_id FROM terminals WHERE agent_id=?", (aid,)).fetchall():
            self._event(ts, r["terminal_id"], kind, detail, severity)

    def push_update(self, agent_ids: list[str] | None, tag: str) -> list[str]:
        """Ask these agents (None: every field Pi) to install tag. Skips connectors and agents
        already on tag or newer. Returns the agents asked."""
        tag = tag if tag.startswith("v") else "v" + tag
        rows = self.db.execute("SELECT agent_id, MAX(agent_version) AS version FROM terminals "
                               "WHERE agent_id IS NOT NULL GROUP BY agent_id").fetchall()
        want = None if agent_ids is None else set(agent_ids)
        asked, ts = [], iso(now_utc())
        for r in rows:
            aid, ver = r["agent_id"], r["version"] or ""
            if (want is not None and aid not in want) or aid.startswith("incontrol:") or ver.startswith("incontrol"):
                continue
            if ver and vkey(ver) >= vkey(tag):
                continue
            self.db.execute(
                "INSERT INTO agents (agent_id, want_tag, want_id, want_ts, want_failed) VALUES (?,?,?,?,NULL) "
                "ON CONFLICT(agent_id) DO UPDATE SET want_tag=excluded.want_tag, want_id=excluded.want_id, "
                "want_ts=excluded.want_ts, want_failed=NULL", (aid, tag, secrets.token_hex(8), ts))
            self._agent_event(aid, "Pi update requested", f"{aid}: {ver or 'unknown'} to {tag}", "info")
            asked.append(aid)
        return asked

    def cancel_update(self, agent_ids: list[str]) -> int:
        n = 0
        for aid in agent_ids:
            n += self.db.execute("UPDATE agents SET want_tag=NULL, want_id=NULL, want_ts=NULL, want_failed=NULL "
                                 "WHERE agent_id=? AND want_tag IS NOT NULL", (aid,)).rowcount
        return n

    def agent_rows(self) -> list[dict]:
        """One row per agent (field Pi or connector): its version, when it last sent, and its updates."""
        rows = self.db.execute(
            "SELECT t.agent_id, MAX(t.site) AS site, MAX(t.agent_version) AS version, MAX(t.last_reading_ts) AS last_reading, "
            "COUNT(*) AS terminals, a.remote, a.updater, a.checkin_ts, a.want_tag, a.want_ts, a.want_failed "
            "FROM terminals t LEFT JOIN agents a ON a.agent_id = t.agent_id WHERE t.agent_id IS NOT NULL "
            "GROUP BY t.agent_id ORDER BY MAX(t.site), t.agent_id")
        out = []
        for r in rows:
            d = dict(r)
            try:
                upd = json.loads(d.pop("updater") or "null")
            except ValueError:
                upd = None
            connector = d["agent_id"].startswith("incontrol:") or (d["version"] or "").startswith("incontrol")
            d["kind"] = "connector" if connector else "pi"
            d["updater"] = {k: upd.get(k) for k in ("state", "message", "installed", "auto_install", "token_set",
                                                    "target", "last_result", "updated_at")} if isinstance(upd, dict) else None
            d["remote"] = bool(d["remote"])
            d["push"] = self._push_state(d) if d["want_tag"] else None
            d.pop("want_failed")
            out.append(d)
        return out

    @staticmethod
    def _push_state(d: dict) -> dict:
        """Where a pushed update is, in words for the Admin page."""
        tag, upd = d["want_tag"], d["updater"]
        if not d["remote"]:
            return {"state": "waiting", "text": f"{tag} requested. This Pi's software is too old to take updates from "
                    "here: update it once over SSH (sudo starlink-update install) or turn on automatic updates on it."}
        if upd is None:
            return {"state": "error", "text": f"{tag} requested, but this Pi has no updater. Run the setup wizard on it again."}
        if Store._push_failed(upd, tag, d["want_ts"]):
            return {"state": "error", "text": f"Update to {tag} failed: {upd.get('message') or 'see sudo starlink-update status on the Pi'}"}
        if upd.get("state") in ("installing", "checking") and (upd.get("updated_at") or "") >= (d["want_ts"] or ""):
            return {"state": "installing", "text": f"Installing {tag}…"}
        return {"state": "sent", "text": f"{tag} requested. The Pi picks it up the next time it reports in."}

    # ------------------------------------------------------------ housekeeping
    def mark_stale(self) -> None:
        """Terminals whose agent stopped reporting are offline from their last reading."""
        now = now_utc()
        with self.lock:
            for t in self.db.execute("SELECT * FROM terminals WHERE status != 'Offline'").fetchall():
                if not t["last_reading_ts"]:
                    continue
                limit = dt.timedelta(seconds=(t["interval_s"] or 60) * STALE_AFTER_INTERVALS)
                if now - parse(t["last_reading_ts"]) > limit:
                    start = t["last_reading_ts"]
                    self.db.execute("UPDATE terminals SET status='Offline', cause='Agent not reporting' WHERE terminal_id=?",
                                    (t["terminal_id"],))
                    self.db.execute("INSERT INTO outages (terminal_id, start, cause) VALUES (?,?,?)",
                                    (t["terminal_id"], start, "Agent not reporting"))
                    self._event(start, t["terminal_id"], "Went offline", "Agent not reporting (site power or link down)", "critical")
                    log.info("%s marked offline: no report since %s", t["terminal_id"], start)

    def prune(self) -> None:
        cutoff = iso(now_utc() - dt.timedelta(days=RETENTION_DAYS))
        with self.lock:
            self.db.execute("DELETE FROM readings WHERE ts < ?", (cutoff,))
            self.db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self.db.execute("DELETE FROM outages WHERE end IS NOT NULL AND end < ?", (cutoff,))

    # ------------------------------------------------------------ exports
    def _window(self):
        end = now_utc()
        return end - dt.timedelta(hours=24), end

    def _outage_rows(self):
        start, end = self._window()
        return self.db.execute(
            "SELECT o.*, t.name, t.site FROM outages o LEFT JOIN terminals t USING (terminal_id) "
            "WHERE o.end IS NULL OR o.end >= ? ORDER BY o.start", (iso(start),)).fetchall()

    def terminals_csv(self) -> str:
        return _csv(TERMINAL_COLUMNS, self.terminal_rows())

    def hourly_csv(self) -> str:
        return _csv(HOURLY_COLUMNS, self.hourly_rows())

    def outages_csv(self) -> str:
        return _csv(OUTAGE_COLUMNS, self.outage_rows())

    def events_csv(self) -> str:
        return _csv(EVENT_COLUMNS, self.event_rows())

    def fleet_reference(self, software_latest: str | None = None) -> dict:
        """What "current" means for this fleet: the newest firmware any dish runs, and the newest
        agent software (this receiver's version, or a newer release the updater has seen)."""
        fws = [r[0] for r in self.db.execute("SELECT DISTINCT software_version FROM terminals WHERE software_version IS NOT NULL")
               if firmware_date(r[0])]
        sw = max([v for v in (RECEIVER_VERSION, software_latest) if v], key=vkey, default=None)
        return {"firmware_newest": max(fws, key=vkey) if fws else None, "software_latest": (sw or "").lstrip("v") or None}

    def attention(self, t, ref: dict, now: dt.datetime) -> list[dict]:
        """Why a terminal needs someone to look at it, most urgent first. Each: key, level, text, weight."""
        out = []

        def add(key, level, weight, text):
            out.append({"key": key, "level": level, "weight": weight, "text": text})

        off = t["status"] == "Offline"
        seen = t["last_seen_ts"] or t["last_reading_ts"]
        span = f" {span_text((now - parse(seen)).total_seconds())}" if seen else ""
        if off and t["deployment"] == "incident":   # kept for incidents: being off is normal
            add("standby", "info", 0, f"Incident-only, offline{span}")
        elif off:
            add("offline", "critical", 100, f"Offline{span}")
        elif t["status"] == "Degraded":
            add("degraded", "warning", 40, "Degraded")
        if t["update_state"] == "Update failed":
            add("update_failed", "critical", 80, "Firmware update failed")
        elif t["update_state"] == "Reboot required":
            add("reboot", "warning", 50, "Reboot needed to finish a firmware update")
        fw, newest = t["software_version"], ref.get("firmware_newest")
        a, b = firmware_date(fw), firmware_date(newest)
        warn_days, crit_days = self.fw_days
        if a and b and (b - a).days >= crit_days:
            add("firmware_behind", "critical", 90, f"Firmware {(b - a).days} days out of date")
        elif a and b and (b - a).days >= warn_days:
            add("firmware_behind", "warning", 60, f"Firmware {(b - a).days} days out of date")
        elif fw and t["fw_since"]:
            days = (now - parse(t["fw_since"])).days
            if days >= FIRMWARE_STALE_DAYS:
                add("firmware_stale", "warning", 30, f"No firmware update in {'over ' if t['fw_floor'] else ''}{days} days")
        av, latest = t["agent_version"], ref.get("software_latest")
        if av and latest and not av.startswith("incontrol") and vkey(av) < vkey(latest):
            add("software_behind", "info", 20, f"Pi software {av}, latest {latest}")
        if t["pin_lat"] is None and t["lat"] is None:
            add("no_location", "info", 10, "No map position")
        if out and not (t["cust_name"] or t["cust_phone"] or t["cust_email"]):
            add("no_custodian", "info", 5, "No custodian on file")
        return sorted(out, key=lambda x: -x["weight"])

    def terminal_rows(self, software_latest: str | None = None) -> list[dict]:
        start, end = self._window()
        ref = self.fleet_reference(software_latest)
        down = {}
        for o in self._outage_rows():
            a = max(parse(o["start"]), start)
            b = parse(o["end"]) if o["end"] else end
            down[o["terminal_id"]] = down.get(o["terminal_id"], 0) + max(0, (b - a).total_seconds())
        notices = {}
        for n in self.db.execute("SELECT subject, kind, level, text, opened_ts, admin_ts, admin_n, cust_ts, cust_n "
                                 "FROM notices WHERE closed_ts IS NULL"):
            notices.setdefault(n["subject"], []).append(dict(n))
        out = []
        for t in self.db.execute("SELECT * FROM terminals ORDER BY site, name"):
            att = self.attention(t, ref, end)
            off = t["status"] == "Offline"
            pinned = t["pin_lat"] is not None
            lat, lon = (t["pin_lat"], t["pin_lon"]) if pinned else (t["lat"], t["lon"])
            src = "map" if pinned else (t["loc_source"] or ("dish" if t["lat"] is not None else ""))
            out.append({
                "terminal_id": t["terminal_id"], "name": t["name"], "site": t["site"], "region": t["region"],
                "lat": _r(lat, 4), "lon": _r(lon, 4), "hardware": t["hardware"], "plan": t["plan"] or "",
                "status": t["status"], "latency_ms": "" if off else _r(t["latency_ms"], 0),
                "downlink_mbps": "" if off else _r(t["downlink_mbps"], 1), "uplink_mbps": "" if off else _r(t["uplink_mbps"], 1),
                "obstruction_pct": "" if off else _r(t["obstruction_pct"], 1),
                "uptime_24h_pct": round(100 * (1 - down.get(t["terminal_id"], 0) / 86400), 2),
                "data_used_gb": "", "data_allowance_gb": _r(t["data_allowance_gb"], 0),
                "software_version": t["software_version"] or "", "update_state": "" if off else (t["update_state"] or ""),
                "hours_since_reboot": "" if off or t["uptime_s"] is None else round(t["uptime_s"] / 3600, 1),
                "alerts": "" if off else (t["alerts"] or ""), "last_seen": t["last_seen_ts"] or t["last_reading_ts"] or "",
                "cause": (t["cause"] or "") if off else "", "agent_id": t["agent_id"] or "",
                "last_reading": t["last_reading_ts"] or "", "interval_s": t["interval_s"] or 60,
                "location_source": src, "location_time": (t["pin_ts"] if pinned else t["loc_ts"]) or "",
                "reported_lat": _r(t["lat"], 4), "reported_lon": _r(t["lon"], 4),
                "reported_source": (t["loc_source"] or "dish") if t["lat"] is not None else "",
                "attention": att, "attention_score": sum(a["weight"] for a in att),
                "needs_attention": "; ".join(a["text"] for a in att),
                "firmware_since": t["fw_since"] or "", "firmware_since_floor": bool(t["fw_floor"]),
                "agent_version": t["agent_version"] or "",
                "seen_latency_ms": _r(t["seen_latency_ms"], 0), "seen_downlink_mbps": _r(t["seen_downlink_mbps"], 1),
                "seen_uplink_mbps": _r(t["seen_uplink_mbps"], 1), "seen_obstruction_pct": _r(t["seen_obstruction_pct"], 1),
                "seen_alerts": t["alerts"] or "", "seen_update_state": t["update_state"] or "",
                "custodian_name": t["cust_name"] or "", "custodian_phone": t["cust_phone"] or "",
                "custodian_email": t["cust_email"] or "", "custodian_notes": t["cust_notes"] or "",
                "custodian_time": t["cust_ts"] or "",
                "deployment": t["deployment"] or "always", "notify_custodian": t["notify_cust"] is None or bool(t["notify_cust"]),
                "notify_muted": bool(t["notify_muted"]), "notices": notices.get(t["terminal_id"], []),
            })
        return out

    def hourly_rows(self) -> list[dict]:
        end = now_utc()
        first = (end - dt.timedelta(hours=23)).replace(minute=0, second=0)
        hours = [first + dt.timedelta(hours=i) for i in range(24)]
        rows = self.db.execute("SELECT terminal_id, ts, status, interval_s, latency_ms, downlink_mbps FROM readings WHERE ts >= ?",
                               (iso(first),)).fetchall()
        firsts = dict(self.db.execute("SELECT terminal_id, MIN(ts) FROM readings GROUP BY terminal_id").fetchall())
        by = {}
        for r in rows:
            h = parse(r["ts"]).replace(minute=0, second=0)
            by.setdefault((r["terminal_id"], h), []).append(r)
        out = []
        for (tid,) in self.db.execute("SELECT terminal_id FROM terminals ORDER BY terminal_id"):
            for h in hours:
                if firsts.get(tid) and parse(firsts[tid]) >= h + dt.timedelta(hours=1):
                    continue  # terminal not known yet
                rs = by.get((tid, h), [])
                span = min(3600, max(1, (end - h).total_seconds()))
                interval = (rs[0]["interval_s"] if rs else 60) or 60
                expected = max(1, span / interval)
                online_like = [x for x in rs if x["status"] != "Offline"]
                coverage = len(online_like) / expected
                if coverage < 0.5:
                    state = "Offline"
                elif sum(x["status"] != "Online" for x in rs) > 0.1 * len(rs) or coverage < 0.9:
                    state = "Degraded"
                else:
                    state = "Online"
                lats = [x["latency_ms"] for x in online_like if x["latency_ms"] is not None]
                dls = [x["downlink_mbps"] for x in online_like if x["downlink_mbps"] is not None]
                out.append({"terminal_id": tid, "hour": iso(h), "state": state,
                            "latency_ms": round(sum(lats) / len(lats)) if lats and state != "Offline" else "",
                            "downlink_mbps": round(sum(dls) / len(dls), 1) if dls and state != "Offline" else ""})
        return out

    def outage_rows(self) -> list[dict]:
        end = now_utc()
        out = []
        for o in self._outage_rows():
            b = parse(o["end"]) if o["end"] else end
            out.append({"terminal_id": o["terminal_id"], "name": o["name"], "site": o["site"], "start": o["start"],
                        "end": o["end"] or "", "duration_min": round((b - parse(o["start"])).total_seconds() / 60, 1),
                        "cause": o["cause"], "ongoing": "no" if o["end"] else "yes"})
        return out

    def event_rows(self) -> list[dict]:
        start, _ = self._window()
        rows = self.db.execute(
            "SELECT e.ts AS time, e.terminal_id, t.name, t.site, e.kind, e.detail, e.severity FROM events e "
            "LEFT JOIN terminals t USING (terminal_id) WHERE e.ts >= ? ORDER BY e.ts DESC", (iso(start),)).fetchall()
        return [dict(r) for r in rows]

    def series(self, terminal_id: str, hours: float) -> list[dict]:
        """One terminal's readings for the dashboard's charts, oldest first."""
        since = iso(now_utc() - dt.timedelta(hours=hours))
        rows = self.db.execute(
            "SELECT ts, status, latency_ms, downlink_mbps, uplink_mbps, obstruction_pct FROM readings "
            "WHERE terminal_id=? AND ts >= ? ORDER BY ts", (terminal_id, since)).fetchall()
        step = max(1, len(rows) // 720)  # at most about 720 points per chart
        return [dict(r) for r in rows[::step]]

    def dashboard(self, software_latest: str | None = None) -> dict:
        return {"generated": iso(now_utc()), "fleet": self.fleet_reference(software_latest), "thresholds": {
                    "latency_ms": DEGRADED_LATENCY_MS, "obstruction_pct": DEGRADED_OBSTRUCTION * 100,
                    "drop_pct": DEGRADED_DROP_RATE * 100, "stale_intervals": STALE_AFTER_INTERVALS,
                    "firmware_warn_days": self.fw_days[0], "firmware_crit_days": self.fw_days[1]},
                "terminals": [_nulls(r) for r in self.terminal_rows(software_latest)],
                "hourly": [_nulls(r) for r in self.hourly_rows()],
                "outages": [_nulls(r) for r in self.outage_rows()],
                "events": self.event_rows()}


HOURLY_COLUMNS = ["terminal_id", "hour", "state", "latency_ms", "downlink_mbps"]
OUTAGE_COLUMNS = ["terminal_id", "name", "site", "start", "end", "duration_min", "cause", "ongoing"]
EVENT_COLUMNS = ["time", "terminal_id", "name", "site", "kind", "detail", "severity"]


def _nulls(row: dict) -> dict:
    return {k: (None if v == "" else v) for k, v in row.items()}


def _r(v, nd):
    if v is None:
        return ""
    return int(round(v)) if nd == 0 else round(v, nd)


def _csv(cols, rows) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


PBKDF2_ITERATIONS = 200_000
WEB_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
             ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml"}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; style-src 'self'; script-src 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
}


def hash_password(password: str, salt: bytes | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, want = stored.strip().split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters)).hex()
        return hmac.compare_digest(got, want)
    except ValueError:
        return False


class Dashboard:
    """The web dashboard's files and sign-in. Password checks are cached so the
    slow hash runs once per browser session, not once per request."""

    def __init__(self, web_dir: str, password_hash: str):
        self.web_dir = os.path.realpath(web_dir)
        self.password_hash = password_hash
        self._ok: set[str] = set()
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[bytes, bytes | None]] = {}

    def check(self, header: str, client: str) -> bool:
        if not header.startswith("Basic "):
            return False
        with self._lock:
            if header in self._ok:
                return True
            recent = [t for t in self._fails.get(client, []) if time.time() - t < 300]
            self._fails[client] = recent
            if len(recent) >= 10:
                return False  # 10 wrong passwords in 5 minutes: wait
        try:
            user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
        except ValueError:
            return False
        ok = user == "admin" and check_password(pw, self.password_hash)
        with self._lock:
            if ok:
                self._ok.add(header)
            else:
                self._fails.setdefault(client, []).append(time.time())
        if not ok:
            time.sleep(1)
        return ok

    def file(self, name: str) -> tuple[bytes, bytes | None] | None:
        """(raw, gzipped) bytes of a file in web_dir, or None."""
        if name not in self._cache:
            path = os.path.realpath(os.path.join(self.web_dir, name))
            if not path.startswith(self.web_dir + os.sep) or not os.path.isfile(path):
                return None
            with open(path, "rb") as f:
                raw = f.read()
            self._cache[name] = (raw, gzip.compress(raw, 6) if len(raw) > 1024 else None)
        return self._cache[name]


class Admin:
    """The dashboard's Admin page: reads the updater's status and hands it requests.

    The receiver never installs anything itself. It writes a small request file
    in its own state folder; starlink-update.path sees it and runs the updater
    (as root), which writes status.json back for this page to show."""

    ACTIONS = {"check", "install", "settings", "token"}

    def __init__(self, request_path: str, status_path: str = "/var/lib/starlink-update/status.json"):
        self.request_path = request_path
        self.status_path = status_path

    def status(self) -> dict:
        try:
            with open(self.status_path) as f:
                st = json.load(f)
        except FileNotFoundError:
            st = {"state": "missing", "message": "The updater isn't installed on this machine. Run the setup wizard again "
                                                 "(sudo /opt/starlink-setup/wizard.sh) to add it."}
        except (OSError, ValueError):
            st = {"state": "error", "message": "Can't read the updater's status."}
        st.pop("token", None)
        st["request_pending"] = os.path.exists(self.request_path)
        return st

    def request(self, body: dict) -> str | None:
        """Validate and queue a request. Returns an error message, or None."""
        action = body.get("action")
        if action not in self.ACTIONS:
            return "unknown action"
        req = {"action": action, "at": iso(now_utc())}
        if action == "install":
            tag = body.get("tag")
            if not isinstance(tag, str) or not re.fullmatch(r"v?\d+(\.\d+){0,3}[A-Za-z0-9.\-]*", tag):
                return "tag is required"
            req["tag"] = tag
        elif action == "settings":
            if not isinstance(body.get("auto_install"), bool):
                return "auto_install must be true or false"
            req["auto_install"] = body["auto_install"]
        elif action == "token":
            tok = body.get("token")
            if not isinstance(tok, str) or (tok and not re.fullmatch(r"[A-Za-z0-9_\-]{20,255}", tok.strip())):
                return "that doesn't look like a GitHub token"
            req["token"] = tok.strip()
        if os.path.exists(self.request_path):
            return "the updater is still busy with the last request"
        tmp = self.request_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(req, f)
        os.replace(tmp, self.request_path)
        return None


def system_info() -> dict:
    """This machine's health, from /proc and /sys. Fields it can't read are left out."""
    info = {"hostname": socket.gethostname(), "receiver_version": RECEIVER_VERSION, "kernel": platform.release()}
    def read(path):
        try:
            with open(path) as f:
                return f.read()
        except OSError:
            return None
    if (osr := read("/etc/os-release")) and (m := re.search(r'^PRETTY_NAME="?([^"\n]+)', osr, re.M)):
        info["os"] = m.group(1)
    if model := read("/proc/device-tree/model"):
        info["model"] = model.strip("\x00\n ")
    if up := read("/proc/uptime"):
        info["uptime_s"] = int(float(up.split()[0]))
    try:
        info["load"] = [round(x, 2) for x in os.getloadavg()]
        info["cpus"] = os.cpu_count()
    except OSError:
        pass
    if mem := read("/proc/meminfo"):
        kv = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in mem.splitlines() if ":" in line)}
        if "MemTotal" in kv:
            info["mem_total_mb"] = kv["MemTotal"] // 1024
            info["mem_available_mb"] = kv.get("MemAvailable", 0) // 1024
    try:
        du = shutil.disk_usage("/")
        info["disk_total_gb"], info["disk_free_gb"] = round(du.total / 1e9, 1), round(du.free / 1e9, 1)
    except OSError:
        pass
    if t := read("/sys/class/thermal/thermal_zone0/temp"):
        try:
            info["cpu_temp_c"] = round(int(t) / 1000, 1)
        except ValueError:
            pass
    if mounts := read("/proc/mounts"):
        info["read_only"] = any(line.split()[1:3] == ["/", "overlay"] for line in mounts.splitlines() if len(line.split()) > 2)
    services = {}
    for svc in ("starlink-receiver", "starlink-agent", "starlink-incontrol", "starlink-update.path",
                "starlink-update-check.timer", "tailscaled"):
        try:
            state = subprocess.run(["systemctl", "is-active", svc], capture_output=True, text=True, timeout=5).stdout.strip()
            enabled = subprocess.run(["systemctl", "is-enabled", svc], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            break  # no systemd here
        if svc == "starlink-receiver" or state not in ("inactive", "unknown", "") or enabled == "enabled":
            services[svc] = state or "unknown"
    info["services"] = services
    return info


def make_handler(store: Store, tokens: set[str], dashboard: Dashboard | None = None, admin: Admin | None = None,
                 notifier: "starlink_notify.Notifier | None" = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"starlink-receiver/{RECEIVER_VERSION}"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def _token_ok(self) -> bool:
            h = self.headers.get("Authorization", "")
            given = h[7:] if h.startswith("Bearer ") else ""
            return bool(given) and any(hmac.compare_digest(given, t) for t in tokens)

        def _authed(self) -> bool:
            if self._token_ok():
                return True
            self._send(401, "unauthorized\n")
            return False

        def _person_ok(self) -> bool:
            if self._token_ok() or dashboard.check(self.headers.get("Authorization", ""), self.client_address[0]):
                return True
            self._send(401, "Sign in with the user name admin and the dashboard password.\n",
                       extra={"WWW-Authenticate": 'Basic realm="Starlink fleet", charset="UTF-8"'})
            return False

        def _send(self, code, body, ctype="text/plain; charset=utf-8", extra=None, gz=None):
            data = body if isinstance(body, bytes) else body.encode()
            if gz is None and len(data) > 4096 and "gzip" in self.headers.get("Accept-Encoding", ""):
                gz = gzip.compress(data, 5)
            use_gz = gz is not None and "gzip" in self.headers.get("Accept-Encoding", "")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
                self.send_header(k, v)
            if use_gz:
                self.send_header("Content-Encoding", "gzip")
                data = gz
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            url = urlsplit(self.path)
            path = url.path
            if path == "/healthz":
                return self._send(200, "ok\n")
            exports = {"terminals": store.terminals_csv, "hourly": store.hourly_csv,
                       "outages": store.outages_csv, "events": store.events_csv}
            if path.startswith("/v1/") and path.endswith(".csv"):
                fn = exports.get(path[4:-4])
                if not fn:
                    return self._send(404, "not found\n")
                if not self._authed():
                    return
                with store.lock:
                    body = fn()
                return self._send(200, body, "text/csv; charset=utf-8")
            if dashboard is None:
                if not self._authed():
                    return
                return self._send(404, "not found\n")
            if not self._person_ok():
                return
            if path == "/ui/data.json":
                latest = ((admin.status().get("latest") or {}).get("tag") if admin is not None else None)
                with store.lock:
                    body = json.dumps(store.dashboard(latest if isinstance(latest, str) else None), separators=(",", ":"))
                return self._send(200, body, "application/json")
            if path == "/ui/admin.json" and admin is not None:
                with store.lock:
                    agents = store.agent_rows()
                body = json.dumps({"update": admin.status(), "system": system_info(), "agents": agents,
                                   "notify": notifier.status() if notifier is not None else None}, separators=(",", ":"))
                return self._send(200, body, "application/json")
            if path == "/ui/series.json":
                q = parse_qs(url.query)
                tid = (q.get("terminal") or [""])[0]
                try:
                    hours = min(192.0, max(0.5, float((q.get("hours") or ["6"])[0])))
                except ValueError:
                    hours = 6.0
                with store.lock:
                    body = json.dumps({"terminal_id": tid, "hours": hours, "points": store.series(tid, hours)},
                                      separators=(",", ":"))
                return self._send(200, body, "application/json")
            if path.startswith("/ui/export/") and path.endswith(".csv"):
                fn = exports.get(path[len("/ui/export/"):-4])
                if not fn:
                    return self._send(404, "not found\n")
                with store.lock:
                    body = fn()
                name = path.rsplit("/", 1)[1]
                return self._send(200, body, "text/csv; charset=utf-8",
                                  extra={"Content-Disposition": f'attachment; filename="{name}"'})
            name = "index.html" if path == "/" else path.lstrip("/")
            f = dashboard.file(name) if "/" not in name else None
            if not f:
                return self._send(404, "not found\n")
            raw, gz = f
            ext = os.path.splitext(name)[1]
            return self._send(200, raw, WEB_TYPES.get(ext, "application/octet-stream"), gz=gz)

        def _read_json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                self._send(413, "body too large or empty\n")
                return None
            try:
                return json.loads(self.rfile.read(length))
            except ValueError as e:
                self._send(400, f"bad json: {e}\n")
                return None

        def _same_origin(self) -> bool:
            """Refuse cross-site form posts: JSON only, and the browser's Origin must be this server."""
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return False
            origin = self.headers.get("Origin")
            return origin is None or urlsplit(origin).netloc == self.headers.get("Host", "")

        def _post_location(self):
            if dashboard is None:
                return self._send(404, "not found\n")
            if not self._person_ok():
                return
            if not self._same_origin():
                return self._send(403, "forbidden\n")
            body = self._read_json()
            if body is None:
                return
            tid = body.get("terminal_id") if isinstance(body, dict) else None
            if not isinstance(tid, str) or not tid:
                return self._send(400, "terminal_id is required\n")
            if body.get("clear"):
                lat = lon = None
            else:
                lat, lon = body.get("lat"), body.get("lon")
                if not valid_position(lat, lon):
                    return self._send(400, "lat must be -90 to 90 and lon -180 to 180\n")
                lat, lon = round(float(lat), 6), round(float(lon), 6)
            if not store.set_pin(tid, lat, lon):
                return self._send(404, "no such terminal\n")
            log.info("location for %s %s", tid, "cleared" if lat is None else f"pinned at {lat}, {lon}")
            self._send(200, json.dumps({"ok": True}) + "\n", "application/json")

        def _post_custodian(self):
            if dashboard is None:
                return self._send(404, "not found\n")
            if not self._person_ok():
                return
            if not self._same_origin():
                return self._send(403, "forbidden\n")
            body = self._read_json()
            if body is None:
                return
            tid = body.get("terminal_id") if isinstance(body, dict) else None
            if not isinstance(tid, str) or not tid:
                return self._send(400, "terminal_id is required\n")
            cust = {}
            for k, limit in CUSTODIAN_FIELDS.items():
                v = body.get(k, "")
                if not isinstance(v, str):
                    return self._send(400, f"{k} must be text\n")
                v = v.strip() if k == "notes" else " ".join(v.split())
                if len(v) > limit:
                    return self._send(400, f"{k} is too long (at most {limit} characters)\n")
                cust[k] = v
            if cust["email"] and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", cust["email"]):
                return self._send(400, "that email address doesn't look right\n")
            if not store.set_custodian(tid, cust):
                return self._send(404, "no such terminal\n")
            log.info("custodian for %s %s", tid, "saved" if any(cust.values()) else "removed")
            self._send(200, json.dumps({"ok": True}) + "\n", "application/json")

        def _post_admin(self):
            if dashboard is None or admin is None:
                return self._send(404, "not found\n")
            if not self._person_ok():
                return
            if not self._same_origin():
                return self._send(403, "forbidden\n")
            body = self._read_json()
            if body is None:
                return
            if not isinstance(body, dict):
                return self._send(400, "expected an object\n")
            err = admin.request(body)
            if err:
                return self._send(409 if "busy" in err else 400, err + "\n")
            log.info("admin: %s requested from %s", body.get("action"), self.client_address[0])
            self._send(202, json.dumps({"queued": True}) + "\n", "application/json")

        def _post_push_update(self):
            if dashboard is None:
                return self._send(404, "not found\n")
            if not self._person_ok():
                return
            if not self._same_origin():
                return self._send(403, "forbidden\n")
            body = self._read_json()
            if body is None:
                return
            if not isinstance(body, dict):
                return self._send(400, "expected an object\n")
            ids = body.get("agents")
            if ids != "all" and not (isinstance(ids, list) and ids and all(isinstance(i, str) and i for i in ids)):
                return self._send(400, 'agents must be a list of agent ids, or "all"\n')
            if body.get("cancel"):
                if ids == "all":
                    return self._send(400, "cancel needs a list of agent ids\n")
                with store.lock:
                    n = store.cancel_update(ids)
                log.info("push-update cancelled for %s", ", ".join(ids))
                return self._send(200, json.dumps({"cancelled": n}) + "\n", "application/json")
            tag = (admin.status().get("latest") or {}).get("tag") if admin is not None else None
            if not isinstance(tag, str) or not re.fullmatch(r"v?\d+(\.\d+){0,3}[A-Za-z0-9.\-]*", tag):
                return self._send(409, "No release is known yet. Click Check for updates first.\n")
            with store.lock:
                asked = store.push_update(None if ids == "all" else ids, tag)
            log.info("push-update %s to %s from %s", ", ".join(asked) or "(none)", tag, self.client_address[0])
            self._send(200, json.dumps({"tag": tag, "asked": asked}) + "\n", "application/json")

        def _person_json(self):
            """Signed in, same origin, a JSON object: the body, or None (an answer was sent)."""
            if dashboard is None:
                self._send(404, "not found\n")
                return None
            if not self._person_ok():
                return None
            if not self._same_origin():
                self._send(403, "forbidden\n")
                return None
            body = self._read_json()
            if body is not None and not isinstance(body, dict):
                self._send(400, "expected an object\n")
                return None
            return body

        def _post_notify(self):
            if notifier is None:
                return self._send(404, "not found\n")
            body = self._person_json()
            if body is None:
                return
            action = body.get("action")
            if action == "settings":
                err = notifier.save_settings(body.get("settings"))
            elif action == "password":
                err = notifier.set_password(body.get("password", ""))
            elif action == "test":
                err = notifier.send_test()
                if err:
                    return self._send(502, f"The test email wasn't sent. {err}\n")
            else:
                err = "unknown action"
            if err:
                return self._send(400, err + "\n")
            log.info("notifications: %s from %s", action, self.client_address[0])
            self._send(200, json.dumps({"ok": True, "notify": notifier.status()}) + "\n", "application/json")

        def _post_terminal_settings(self):
            body = self._person_json()
            if body is None:
                return
            tid, dep = body.get("terminal_id"), body.get("deployment")
            cust, muted = body.get("notify_custodian"), body.get("notify_muted")
            if not isinstance(tid, str) or not tid:
                return self._send(400, "terminal_id is required\n")
            if dep not in DEPLOYMENTS or not isinstance(cust, bool) or not isinstance(muted, bool):
                return self._send(400, 'deployment must be "always" or "incident"; notify_custodian and notify_muted true or false\n')
            if not store.set_terminal_settings(tid, dep, cust, muted):
                return self._send(404, "no such terminal\n")
            self._send(200, json.dumps({"ok": True}) + "\n", "application/json")

        def do_POST(self):
            if self.path == "/ui/admin":
                return self._post_admin()
            if self.path == "/ui/notify":
                return self._post_notify()
            if self.path == "/ui/terminal-settings":
                return self._post_terminal_settings()
            if self.path == "/ui/push-update":
                return self._post_push_update()
            if self.path == "/ui/location":
                return self._post_location()
            if self.path == "/ui/custodian":
                return self._post_custodian()
            if self.path != "/v1/readings":
                return self._send(404, "not found\n")
            if not self._authed():
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                return self._send(413, "body too large or empty\n")
            try:
                payload = json.loads(self.rfile.read(length))
                agent, readings = payload.get("agent") or {}, payload.get("readings") or []
                if not isinstance(readings, list) or not isinstance(agent, dict):
                    raise ValueError("bad shape")
            except ValueError as e:
                return self._send(400, f"bad json: {e}\n")
            n = store.ingest(agent, readings)
            order = store.agent_checkin(agent)
            log.info("agent %s (%s): %d readings, %d new", agent.get("agent_id"), agent.get("site"), len(readings), n)
            reply = {"accepted": n, **({"update": order} if order else {})}
            self._send(200, json.dumps(reply) + "\n", "application/json")

    return Handler


def main():
    if sys.argv[1:2] == ["hash-password"]:
        pw = sys.stdin.readline().rstrip("\n")
        if len(pw) < 8:
            raise SystemExit("password must be at least 8 characters")
        print(hash_password(pw))
        return
    p = argparse.ArgumentParser(description="Starlink fleet receiver")
    p.add_argument("--db", default="fleet.db")
    p.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to listen on all interfaces")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--token-file", required=True, help="file with one agent token per line")
    p.add_argument("--dashboard-password-file", help="turn on the web dashboard; file made by 'hash-password'")
    p.add_argument("--web-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "web"))
    p.add_argument("--update-status", default="/var/lib/starlink-update/status.json",
                   help="the updater's status file, shown on the Admin page")
    p.add_argument("--verbose", "-v", action="store_true")
    a = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open(a.token_file) as f:
        tokens = {line.strip() for line in f if line.strip() and not line.startswith("#")}
    if not tokens:
        raise SystemExit("token file has no tokens")
    store = Store(a.db)
    dashboard = None
    if a.dashboard_password_file:
        if os.path.exists(a.dashboard_password_file):
            with open(a.dashboard_password_file) as f:
                dashboard = Dashboard(a.web_dir, f.read().strip())
            log.info("dashboard on: http://<this machine>:%d/  (user admin)", a.port)
        else:
            log.warning("dashboard off: %s not found", a.dashboard_password_file)

    state_dir = os.path.dirname(os.path.abspath(a.db))
    notifier = starlink_notify.Notifier(store, os.path.join(state_dir, "smtp-password"))

    def housekeeping():
        n = 0
        while True:
            time.sleep(30)
            try:
                store.mark_stale()
                n += 1
                if n % 120 == 0:
                    store.prune()
                if n % 4 == 0:   # emails: every 2 minutes
                    notifier.tick()
            except Exception:
                log.exception("housekeeping failed")

    threading.Thread(target=housekeeping, daemon=True).start()
    admin = Admin(os.path.join(state_dir, "update-request.json"), a.update_status)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store, tokens, dashboard, admin, notifier))
    log.info("listening on %s:%d, db=%s", a.host, a.port, a.db)
    srv.serve_forever()


if __name__ == "__main__":
    main()
