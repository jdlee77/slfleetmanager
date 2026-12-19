"""End-to-end tests: agent code -> HTTP -> receiver -> dashboard CSVs.

Run:  python3 -m unittest discover -s tests -v
Uses a fake starlink_grpc module, so no dish or network is needed.
"""
import csv
import datetime as dt
import io
import json
import os
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "agent"), os.path.join(ROOT, "receiver")]


class FakeGrpcError(Exception):
    pass


class FakeDish:
    """Plays the part of starlink_grpc for one dish."""

    def __init__(self):
        self.reachable = True
        self.state = "CONNECTED"
        self.version = "2026.11.25.mr52640"
        self.uptime = 100000
        self.alerts = {}
        self.update_state = "IDLE"

    def module(self):
        m = types.ModuleType("starlink_grpc")
        m.GrpcError = FakeGrpcError

        class Ctx:
            def __init__(self, target=None):
                self.target = target

            def close(self):
                pass

        m.ChannelContext = Ctx
        dish = self

        def status_data(context=None):
            if not dish.reachable:
                raise FakeGrpcError("connection refused")
            dish.uptime += 60
            status = {"id": "ut-abc123", "hardware_version": "rev4_prod2", "software_version": dish.version,
                      "state": dish.state, "uptime": dish.uptime, "pop_ping_latency_ms": 31.5, "pop_ping_drop_rate": 0.0,
                      "downlink_throughput_bps": 150e6, "uplink_throughput_bps": 20e6, "fraction_obstructed": 0.004,
                      "currently_obstructed": False, "software_update_state": dish.update_state}
            return status, {}, dict(dish.alerts), {"software_update_progress": 0}

        m.status_data = status_data
        m.location_data = lambda context=None: {"latitude": 39.7392, "longitude": -104.9903, "altitude": 1600}
        return m


def rows(text):
    return list(csv.DictReader(io.StringIO(text)))


class PipelineTest(unittest.TestCase):
    def setUp(self):
        import starlink_receiver as rcv
        self.rcv = rcv
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), rcv.make_handler(self.store, {"secret-token"}))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

        self.dish = FakeDish()
        sys.modules["starlink_grpc"] = self.dish.module()
        import starlink_agent as agent
        self.agent = agent
        self.reader = agent.DishReader("Gen2", "192.168.100.1:9200")
        self.cfg = {"receiver_url": self.base + "/v1/readings", "token": "secret-token"}
        self.meta = {"agent_id": "pi-test", "site": "Home", "region": "Central", "interval_s": 60}
        self.outbox = agent.Outbox(1000, None)
        self.clock = dt.datetime.now(dt.timezone.utc).replace(microsecond=0) - dt.timedelta(minutes=30)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()
        sys.modules.pop("starlink_grpc", None)

    def cycle(self, send=True):
        r = self.reader.read()
        r["ts"] = self.clock.isoformat().replace("+00:00", "Z")
        r["interval_s"] = 60
        self.clock += dt.timedelta(minutes=1)
        self.outbox.add([r])
        return self.agent.flush(self.outbox, self.cfg, self.meta)[0] if send else 0

    def get(self, path, token="secret-token"):
        req = urllib.request.Request(self.base + path, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req) as resp:
            return resp.read().decode()

    def terminal(self):
        return rows(self.get("/v1/terminals.csv"))[0]

    def test_full_story(self):
        # Healthy readings
        for _ in range(3):
            self.assertEqual(self.cycle(), 1)
        t = self.terminal()
        self.assertEqual(t["status"], "Online")
        self.assertEqual(t["terminal_id"], "ut-abc123")
        self.assertEqual((t["site"], t["region"], t["name"]), ("Home", "Central", "Gen2"))
        self.assertEqual(t["latency_ms"], "32")
        self.assertEqual(t["downlink_mbps"], "150.0")
        self.assertEqual(t["update_state"], "Up to date")
        self.assertEqual((t["lat"], t["lon"]), ("39.7392", "-104.9903"))

        # Dish stops answering for 5 minutes
        self.dish.reachable = False
        for _ in range(5):
            self.cycle()
        t = self.terminal()
        self.assertEqual(t["status"], "Offline")
        self.assertEqual(t["latency_ms"], "")
        outs = rows(self.get("/v1/outages.csv"))
        self.assertEqual(len(outs), 1)
        self.assertEqual(outs[0]["ongoing"], "yes")
        self.assertEqual(outs[0]["cause"], "Dish not answering agent")

        # Back, after a firmware update and reboot, with an alert
        self.dish.reachable = True
        self.dish.version = "2026.12.09.mr53120"
        self.dish.uptime = 120
        self.dish.alerts = {"alert_thermal_throttle": True, "alert_motors_stuck": False}
        self.cycle()
        t = self.terminal()
        self.assertEqual(t["status"], "Degraded")  # alert active
        self.assertEqual(t["alerts"], "Thermal throttle")
        self.assertEqual(t["software_version"], "2026.12.09.mr53120")
        outs = rows(self.get("/v1/outages.csv"))
        self.assertEqual(outs[0]["ongoing"], "no")
        self.assertEqual(float(outs[0]["duration_min"]), 5.0)
        kinds = [e["kind"] for e in rows(self.get("/v1/events.csv"))]
        for k in ("First seen", "Went offline", "Back online", "Firmware updated", "Rebooted", "Alert raised"):
            self.assertIn(k, kinds)

        # Alert clears, dish reports a failed update
        self.dish.alerts = {}
        self.dish.update_state = "FAULTED"
        self.cycle()
        t = self.terminal()
        self.assertEqual(t["status"], "Online")
        self.assertEqual(t["update_state"], "Update failed")
        kinds = [e["kind"] for e in rows(self.get("/v1/events.csv"))]
        self.assertIn("Alert cleared", kinds)
        self.assertIn("Update failed", kinds)

        # Dish reports an outage cause instead of CONNECTED
        self.dish.state = "OBSTRUCTED"
        self.cycle()
        self.assertEqual(self.terminal()["status"], "Offline")
        self.assertEqual(rows(self.get("/v1/outages.csv"))[-1]["cause"], "Obstructed")

        # Hourly history has 24 columns' worth at most, and states are valid
        hourly = rows(self.get("/v1/hourly.csv"))
        self.assertTrue(1 <= len(hourly) <= 24)
        self.assertTrue(all(h["state"] in ("Online", "Degraded", "Offline") for h in hourly))

        # Uptime reflects 5 + ongoing minutes down
        up = float(self.terminal()["uptime_24h_pct"])
        self.assertLess(up, 100)
        self.assertGreater(up, 98)

    def test_queue_survives_receiver_outage(self):
        self.cfg["receiver_url"] = "http://127.0.0.1:9/v1/readings"  # nothing listens here
        for _ in range(4):
            self.assertEqual(self.cycle(), 0)
        self.assertEqual(len(self.outbox.q), 4)
        self.cfg["receiver_url"] = self.base + "/v1/readings"
        self.assertEqual(self.agent.flush(self.outbox, self.cfg, self.meta)[0], 4)
        self.assertEqual(len(self.outbox.q), 0)
        self.assertEqual(self.terminal()["status"], "Online")

    def test_duplicates_ignored_and_spool_roundtrip(self):
        self.cycle(send=False)
        item = self.outbox.q[0]
        self.outbox.add([dict(item)])  # same reading twice, as after a timeout retry
        self.agent.flush(self.outbox, self.cfg, self.meta)
        n = self.store.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
        self.assertEqual(n, 1)
        spool = os.path.join(self.tmp.name, "outbox.jsonl")
        ob = self.agent.Outbox(10, spool)
        ob.add([item, item])
        ob.save()
        self.assertEqual(len(self.agent.Outbox(10, spool).q), 2)

    def test_agent_silence_marks_offline(self):
        self.cycle()
        self.store.db.execute("UPDATE terminals SET last_reading_ts=?",
                              ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),))
        self.store.mark_stale()
        t = self.terminal()
        self.assertEqual(t["status"], "Offline")
        self.assertEqual(rows(self.get("/v1/outages.csv"))[0]["cause"], "Agent not reporting")

    def test_auth_and_bad_input(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/v1/terminals.csv", token="wrong")
        self.assertEqual(e.exception.code, 401)
        req = urllib.request.Request(self.base + "/v1/readings", data=b"not json", method="POST",
                                     headers={"Authorization": "Bearer secret-token"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 400)
        self.assertEqual(urllib.request.urlopen(self.base + "/healthz").read(), b"ok\n")

    def test_csv_columns_match_dashboard(self):
        self.cycle()
        dash_cols = "terminal_id,name,site,region,lat,lon,hardware,plan,status,latency_ms,downlink_mbps,uplink_mbps,obstruction_pct,uptime_24h_pct,data_used_gb,data_allowance_gb,software_version,update_state,hours_since_reboot,alerts,last_seen"
        # the prototype's columns come first and in order; v0.4 adds attention and custodian columns after them
        self.assertEqual(self.get("/v1/terminals.csv").splitlines()[0],
                         dash_cols + ",needs_attention,custodian_name,custodian_phone,custodian_email,custodian_notes,deployment")
        self.assertEqual(self.get("/v1/hourly.csv").splitlines()[0], "terminal_id,hour,state,latency_ms,downlink_mbps")
        self.assertEqual(self.get("/v1/outages.csv").splitlines()[0], "terminal_id,name,site,start,end,duration_min,cause,ongoing")
        self.assertEqual(self.get("/v1/events.csv").splitlines()[0], "time,terminal_id,name,site,kind,detail,severity")


if __name__ == "__main__":
    unittest.main()


class DashboardTest(unittest.TestCase):
    """The web dashboard: sign-in, data and file serving."""

    def setUp(self):
        import base64
        import starlink_receiver as rcv
        self.rcv = rcv
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        dash = rcv.Dashboard(os.path.join(ROOT, "receiver", "web"), rcv.hash_password("right-password", iterations=1000))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), rcv.make_handler(self.store, {"secret-token"}, dash))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.basic = lambda pw: "Basic " + base64.b64encode(f"admin:{pw}".encode()).decode()
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        readings = [{"ts": (now - dt.timedelta(minutes=m)).isoformat(), "terminal_id": "ut-1", "dish_name": "Gen2",
                     "reachable": True, "state": "CONNECTED", "latency_ms": 30, "downlink_bps": 5e6, "uplink_bps": 1e6,
                     "fraction_obstructed": 0.001, "software_version": "v1", "uptime_s": 1000 + 60 * (90 - m),
                     "interval_s": 60} for m in range(90, -1, -1)]
        self.store.ingest({"agent_id": "pi", "site": "Home", "region": "", "interval_s": 60}, readings)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def fetch(self, path, auth=None):
        req = urllib.request.Request(self.base + path, headers={"Authorization": auth} if auth else {})
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_sign_in_required(self):
        code, headers, _ = self.fetch("/")
        self.assertEqual(code, 401)
        self.assertIn("Basic", headers.get("WWW-Authenticate", ""))
        self.assertEqual(self.fetch("/ui/data.json", self.basic("wrong-password"))[0], 401)
        self.assertEqual(self.fetch("/", self.basic("right-password"))[0], 200)
        self.assertEqual(self.fetch("/ui/data.json", "Bearer secret-token")[0], 200)  # the agent token works too
        self.assertEqual(self.fetch("/healthz")[0], 200)

    def test_data_and_series(self):
        auth = self.basic("right-password")
        code, _, body = self.fetch("/ui/data.json", auth)
        d = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(d["terminals"][0]["status"], "Online")
        self.assertIsNone(d["terminals"][0]["plan"])  # blanks become null, not ""
        self.assertEqual(len([h for h in d["hourly"] if h["terminal_id"] == "ut-1"]) >= 2, True)
        code, _, body = self.fetch("/ui/series.json?terminal=ut-1&hours=1", auth)
        pts = json.loads(body)["points"]
        self.assertTrue(55 <= len(pts) <= 61)
        self.assertEqual(pts[-1]["latency_ms"], 30)
        code, headers, body = self.fetch("/ui/export/terminals.csv", auth)
        self.assertEqual(code, 200)
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertTrue(body.startswith(b"terminal_id,"))

    def test_files_and_headers(self):
        auth = self.basic("right-password")
        for name in ("/", "/app.js", "/app.css", "/world.json", "/icon.svg"):
            code, headers, _ = self.fetch(name, auth)
            self.assertEqual(code, 200, name)
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        for bad in ("/../starlink_receiver.py", "/%2e%2e/starlink_receiver.py", "/web/app.js", "/nope.html"):
            self.assertEqual(self.fetch(bad, auth)[0], 404, bad)

    def post(self, path, body, auth=None, headers=None):
        h = {"Content-Type": "application/json", **({"Authorization": auth} if auth else {}), **(headers or {})}
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST", headers=h)
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def terminal(self):
        return json.loads(self.fetch("/ui/data.json", self.basic("right-password"))[2])["terminals"][0]

    def test_location_pin(self):
        auth = self.basic("right-password")
        t = self.terminal()
        self.assertIsNone(t["lat"])
        self.assertIsNone(t["location_source"])
        # sign-in, same-origin and valid positions required
        self.assertEqual(self.post("/ui/location", {"terminal_id": "ut-1", "lat": 30.27, "lon": -97.74})[0], 401)
        self.assertEqual(self.post("/ui/location", {"terminal_id": "ut-1", "lat": 30.27, "lon": -97.74}, auth,
                                   {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.post("/ui/location", {"terminal_id": "ut-1", "lat": 30.27, "lon": -97.74}, auth,
                                   {"Content-Type": "text/plain"})[0], 403)
        for bad in ({"lat": 91, "lon": 0}, {"lat": "30", "lon": "-97"}, {"lat": True, "lon": 1}, {"lat": 0, "lon": 0}):
            self.assertEqual(self.post("/ui/location", {"terminal_id": "ut-1", **bad}, auth)[0], 400, bad)
        self.assertEqual(self.post("/ui/location", {"terminal_id": "nope", "lat": 30.27, "lon": -97.74}, auth)[0], 404)
        same = {"Origin": self.base}
        self.assertEqual(self.post("/ui/location", {"terminal_id": "ut-1", "lat": 30.2672, "lon": -97.7431}, auth, same)[0], 200)
        t = self.terminal()
        self.assertEqual((t["lat"], t["lon"], t["location_source"]), (30.2672, -97.7431, "map"))
        # a reported position doesn't move a pinned terminal, but is kept for when the pin goes
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        r = {"ts": (now + dt.timedelta(seconds=30)).isoformat(), "terminal_id": "ut-1", "dish_name": "Gen2", "reachable": True, "state": "CONNECTED",
             "latency_ms": 30, "lat": 31.5, "lon": -98.5, "loc_source": "gps"}
        self.store.ingest({"agent_id": "pi", "site": "Home", "interval_s": 60}, [r])
        t = self.terminal()
        self.assertEqual((t["lat"], t["reported_lat"], t["reported_source"]), (30.2672, 31.5, "gps"))
        self.assertEqual(self.post("/ui/location", {"terminal_id": "ut-1", "clear": True}, auth)[0], 200)
        t = self.terminal()
        self.assertEqual((t["lat"], t["lon"], t["location_source"]), (31.5, -98.5, "gps"))
        kinds = [e["kind"] for e in json.loads(self.fetch("/ui/data.json", auth)[2])["events"]]
        self.assertIn("Location pinned", kinds)
        self.assertIn("Location pin removed", kinds)

    def test_old_database_gets_new_columns(self):
        import sqlite3
        path = os.path.join(self.tmp.name, "old.db")
        db = sqlite3.connect(path)
        db.executescript(self.rcv.SCHEMA.replace(",\n  loc_source TEXT, loc_ts TEXT, pin_lat REAL, pin_lon REAL, pin_ts TEXT", ""))
        db.close()
        store = self.rcv.Store(path)
        cols = {r["name"] for r in store.db.execute("PRAGMA table_info(terminals)")}
        self.assertTrue({"loc_source", "pin_lat", "pin_lon"} <= cols)

    def test_password_hash(self):
        h = self.rcv.hash_password("abc12345")
        self.assertTrue(self.rcv.check_password("abc12345", h))
        self.assertFalse(self.rcv.check_password("abc12346", h))
        self.assertFalse(self.rcv.check_password("abc12345", "garbage"))

    def test_off_without_password_file(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.rcv.make_handler(self.store, {"secret-token"}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/"
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": "Bearer secret-token"}))
            self.assertEqual(e.exception.code, 404)
        finally:
            srv.shutdown()
            srv.server_close()
