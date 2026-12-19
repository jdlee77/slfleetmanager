"""v0.4: the "needs attention" list, firmware tracking, last-seen details and custodians."""
import base64
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "receiver"))
import starlink_receiver as rcv  # noqa: E402

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
NEW_FW, OLD_FW = "2026.12.09.mr53120", "2026.10.01.mr51000"


def reading(tid, minutes_ago, fw=NEW_FW, reachable=True, **kw):
    r = {"ts": (NOW - dt.timedelta(minutes=minutes_ago)).isoformat(), "terminal_id": tid, "dish_name": tid,
         "reachable": reachable, "state": "CONNECTED" if reachable else None, "latency_ms": 30,
         "downlink_bps": 50e6, "uplink_bps": 5e6, "fraction_obstructed": 0.001, "software_version": fw,
         "uptime_s": 100000, "interval_s": 60, "lat": 39.7, "lon": -104.9}
    r.update(kw)
    return r


AGENT = {"agent_id": "pi", "site": "Home", "region": "Central", "interval_s": 60, "version": rcv.RECEIVER_VERSION}


class AttentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self, latest=None):
        return {r["terminal_id"]: r for r in self.store.terminal_rows(latest)}

    def keys(self, row):
        return [a["key"] for a in row["attention"]]

    def test_healthy_terminal_needs_nothing(self):
        self.store.ingest(AGENT, [reading("ok", 2), reading("ok", 1)])
        r = self.rows()["ok"]
        self.assertEqual(r["attention"], [])
        self.assertEqual(r["attention_score"], 0)
        self.assertEqual(r["needs_attention"], "")

    def test_offline_and_behind_on_firmware_ranks_first(self):
        self.store.ingest(AGENT, [reading("new", 1)])
        # last answered 3 days ago on old firmware, then the agent stopped reporting
        self.store.ingest(AGENT, [reading("old", 3 * 1440, fw=OLD_FW)])
        self.store.mark_stale()
        rows = self.rows()
        old = rows["old"]
        self.assertEqual(self.keys(old)[:2], ["offline", "firmware_behind"])
        self.assertIn("Offline 3 days", old["needs_attention"])
        self.assertIn("Firmware 69 days out of date", old["needs_attention"])
        self.assertEqual(old["attention"][1]["level"], "critical")               # 60 days or more
        self.assertIn("No custodian on file", old["needs_attention"])
        self.assertGreater(old["attention_score"], rows["new"]["attention_score"])
        self.assertEqual(self.store.fleet_reference()["firmware_newest"], NEW_FW)
        # what it looked like when last seen is kept, even though it's offline now
        self.assertEqual((old["status"], old["latency_ms"], old["seen_latency_ms"]), ("Offline", "", 30))
        self.assertEqual(old["seen_downlink_mbps"], 50.0)
        self.assertEqual(old["software_version"], OLD_FW)

    def test_unreachable_dish_keeps_last_seen_details(self):
        self.store.ingest(AGENT, [reading("d", 10), reading("d", 1, reachable=False, latency_ms=None)])
        r = self.rows()["d"]
        self.assertEqual(r["status"], "Offline")
        self.assertEqual((r["seen_latency_ms"], r["seen_obstruction_pct"]), (30, 0.1))

    def test_firmware_dates_and_stale_firmware(self):
        self.store.ingest(AGENT, [reading("s", 40 * 1440, fw=OLD_FW)])
        self.store.ingest(AGENT, [reading("s", 1, fw=OLD_FW)])
        r = self.rows()["s"]
        # first seen 40 days ago already on this firmware: "over 40 days"
        self.assertTrue(r["firmware_since_floor"])
        self.assertIn("No firmware update in over 40 days", r["needs_attention"])
        self.store.ingest(AGENT, [reading("s", 0, fw=NEW_FW)])
        r = self.rows()["s"]
        self.assertFalse(r["firmware_since_floor"])
        self.assertNotIn("firmware_stale", self.keys(r))
        self.assertEqual(r["firmware_since"][:16], NOW.isoformat()[:16])

    def test_hash_named_firmware_is_not_compared(self):
        self.store.ingest(AGENT, [reading("a", 1), reading("b", 1, fw="ee5d6b9c-0e1e.uterm.release")])
        self.assertNotIn("firmware_behind", self.keys(self.rows()["b"]))

    def test_update_states_and_pi_software(self):
        old_agent = dict(AGENT, agent_id="field", version="0.2.0")
        self.store.ingest(old_agent, [reading("f", 1, software_update_state="FAULTED")])
        self.store.ingest(AGENT, [reading("r", 1, software_update_state="REBOOT_REQUIRED")])
        rows = self.rows("v9.9.9")
        self.assertEqual(self.keys(rows["f"])[0], "update_failed")
        self.assertIn("Pi software 0.2.0, latest 9.9.9", rows["f"]["needs_attention"])
        self.assertIn("reboot", self.keys(rows["r"]))
        self.assertIn("software_behind", self.keys(rows["r"]))  # this receiver is older than v9.9.9 too
        self.assertNotIn("software_behind", self.keys(self.rows()["r"]))
        ic = dict(AGENT, agent_id="incontrol:1", version="incontrol-0.1")
        self.store.ingest(ic, [reading("p", 1)])
        self.assertNotIn("software_behind", self.keys(self.rows("v9.9.9")["p"]))

    def test_no_location_and_custodian(self):
        self.store.ingest(AGENT, [reading("n", 1, lat=None, lon=None)])
        r = self.rows()["n"]
        self.assertEqual(self.keys(r), ["no_location", "no_custodian"])
        self.assertTrue(self.store.set_custodian("n", {"name": "Pat Lee", "phone": "555-0100", "email": "", "notes": ""}))
        r = self.rows()["n"]
        self.assertEqual(self.keys(r), ["no_location"])
        self.assertEqual((r["custodian_name"], r["custodian_phone"]), ("Pat Lee", "555-0100"))
        self.assertTrue(r["custodian_time"])
        self.assertFalse(self.store.set_custodian("missing", {"name": "x"}))
        self.store.set_custodian("n", {k: "" for k in rcv.CUSTODIAN_FIELDS})
        r = self.rows()["n"]
        self.assertEqual((r["custodian_name"], r["custodian_time"]), ("", ""))
        kinds = [e["kind"] for e in self.store.event_rows()]
        self.assertIn("Custodian updated", kinds)
        self.assertIn("Custodian removed", kinds)

    def test_csv_has_attention_and_custodian(self):
        self.store.ingest(AGENT, [reading("c", 1, lat=None, lon=None)])
        self.store.set_custodian("c", {"name": "Sam", "phone": "", "email": "sam@example.org", "notes": "Gate code at HQ"})
        lines = self.store.terminals_csv().splitlines()
        self.assertTrue(lines[0].endswith("needs_attention,custodian_name,custodian_phone,custodian_email,custodian_notes,deployment"))
        self.assertTrue(lines[1].endswith("No map position,Sam,,sam@example.org,Gate code at HQ,always"))

    def test_database_from_before_v04(self):
        import sqlite3
        path = os.path.join(self.tmp.name, "old.db")
        db = sqlite3.connect(path)
        db.executescript(rcv.SCHEMA)
        db.execute("INSERT INTO terminals (terminal_id, name, status, software_version, last_seen_ts) VALUES "
                   "('t1','T1','Online',?,?), ('t2','T2','Online',?,?)",
                   (OLD_FW, rcv.iso(NOW), NEW_FW, rcv.iso(NOW)))
        db.execute("INSERT INTO readings (terminal_id, ts, status) VALUES ('t1', ?, 'Online')",
                   (rcv.iso(NOW - dt.timedelta(days=5)),))
        db.execute("INSERT INTO events VALUES (?, 't2', 'Firmware updated', 'x', 'info')",
                   (rcv.iso(NOW - dt.timedelta(days=2)),))
        db.commit()
        db.close()
        store = rcv.Store(path)
        rows = {r["terminal_id"]: r for r in store.terminal_rows()}
        self.assertEqual(rows["t1"]["firmware_since"], rcv.iso(NOW - dt.timedelta(days=5)))
        self.assertTrue(rows["t1"]["firmware_since_floor"])
        self.assertEqual(rows["t2"]["firmware_since"], rcv.iso(NOW - dt.timedelta(days=2)))
        self.assertFalse(rows["t2"]["firmware_since_floor"])

    def test_version_helpers(self):
        self.assertLess(rcv.vkey("0.3.1"), rcv.vkey("v0.4.0"))
        self.assertEqual(rcv.firmware_date(NEW_FW), dt.date(2026, 12, 9))
        self.assertIsNone(rcv.firmware_date("ee5d6b9c.uterm.release"))
        self.assertEqual(rcv.span_text(90), "1 min")
        self.assertEqual(rcv.span_text(5 * 3600), "5 h")
        self.assertEqual(rcv.span_text(3 * 86400 + 60), "3 days")


class CustodianEndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        self.store.ingest(AGENT, [reading("ut-1", 1)])
        dash = rcv.Dashboard(os.path.join(ROOT, "receiver", "web"), rcv.hash_password("right-password", iterations=1000))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), rcv.make_handler(self.store, {"secret-token"}, dash))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.auth = "Basic " + base64.b64encode(b"admin:right-password").decode()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def post(self, body, auth=True, headers=None):
        h = {"Content-Type": "application/json", **({"Authorization": self.auth} if auth else {}), **(headers or {})}
        req = urllib.request.Request(self.base + "/ui/custodian", data=json.dumps(body).encode(), method="POST", headers=h)
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code

    def data(self):
        req = urllib.request.Request(self.base + "/ui/data.json", headers={"Authorization": self.auth})
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())

    def test_save_and_validate(self):
        good = {"terminal_id": "ut-1", "name": "  Pat   Lee ", "phone": "555-0100", "email": "pat@example.org",
                "notes": "Key with the front desk.\nCall first."}
        self.assertEqual(self.post(good, auth=False), 401)
        self.assertEqual(self.post(good, headers={"Origin": "http://evil.example"}), 403)
        self.assertEqual(self.post(dict(good, email="not-an-email")), 400)
        self.assertEqual(self.post(dict(good, name="x" * 101)), 400)
        self.assertEqual(self.post(dict(good, phone=5550100)), 400)
        self.assertEqual(self.post(dict(good, terminal_id="nope")), 404)
        self.assertEqual(self.post(good, headers={"Origin": self.base}), 200)
        d = self.data()
        t = d["terminals"][0]
        self.assertEqual(t["custodian_name"], "Pat Lee")
        self.assertEqual(t["custodian_notes"], "Key with the front desk.\nCall first.")
        self.assertEqual(d["fleet"]["firmware_newest"], NEW_FW)
        self.assertEqual(d["fleet"]["software_latest"], rcv.RECEIVER_VERSION)


if __name__ == "__main__":
    unittest.main()
