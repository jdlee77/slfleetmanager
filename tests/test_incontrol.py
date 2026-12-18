"""Peplink InControl connector: a fake InControl 2 API -> connector -> receiver.

Run:  python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "incontrol"), os.path.join(ROOT, "receiver")]

import starlink_incontrol as ic  # noqa: E402

# A router with dish details, as Peplink's forum describes (field names are a guess,
# which is the point: the connector has to find them by name).
BR1 = {
    "id": 101, "sn": "1111-2222-3333", "name": "Truck 7 BR1", "group_name": "Ranch",
    "status": "online", "onlineStatus": "ONLINE", "product_name": "MAX BR1 Pro 5G",
    "latitude": 39.10, "longitude": -104.80,
    "interfaces": [
        {"id": 1, "type": "ethernet", "name": "Starlink", "status": "Connected"},
        {"id": 2, "type": "cellular", "name": "Cellular", "status": "Connected"},
    ],
    "starlink_status": {
        "device_info": {"id": "ut01000000-00000000-0abc1234", "hardware_version": "rev2_proto3",
                        "software_version": "2026.11.25.mr52640"},
        "state": "CONNECTED", "uptime": 86400,
        "pop_ping_latency_ms": 41.5, "pop_ping_drop_rate": 0.002,
        "downlink_throughput_bps": 2.5e7, "uplink_throughput_bps": 3e6,
        "obstruction_stats": {"fraction_obstructed": 2.5, "currently_obstructed": False},
        "alerts": {"alert_motors_stuck": False, "alert_thermal_throttle": True},
    },
}
# A router whose Starlink WAN is up, but with no dish details anywhere.
B20 = {
    "id": 202, "sn": "4444-5555-6666", "name": "Office B20X", "group_name": "HQ",
    "status": "online", "onlineStatus": "ONLINE",
    "interfaces": [{"id": 3, "type": "ethernet", "name": "WAN Starlink", "status": "Disconnected"}],
}
# No Starlink at all, and an offline router.
OTHER = {"id": 303, "sn": "7777", "name": "Kiosk", "group_name": "HQ", "onlineStatus": "ONLINE",
         "interfaces": [{"id": 1, "type": "cellular", "name": "LTE", "status": "Connected"}]}
OFFLINE = {**BR1, "id": 404, "sn": "9999", "name": "Parked", "onlineStatus": "OFFLINE"}


class FakeInControl:
    def __init__(self):
        self.tokens_issued = 0
        self.calls = []
        self.expire_next = False
        self.rate_limit_next = False
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                if self.path != "/api/oauth2/token" or form.get("client_secret") != ["s3cret"]:
                    return self._send(401, {"error": "invalid_client"})
                fake.tokens_issued += 1
                self._send(200, {"access_token": f"tok{fake.tokens_issued}", "expires_in": 172799,
                                 "token_type": "Bearer", "refresh_token": "ref"})

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                fake.calls.append(path)
                if self.headers.get("Authorization") != f"Bearer tok{fake.tokens_issued}" or fake.expire_next:
                    fake.expire_next = False
                    return self._send(401, {"error": "invalid_accessor"})
                if fake.rate_limit_next:
                    fake.rate_limit_next = False
                    return self._send(429, {"error": "rate_limit_exceeded"})
                data = {
                    "/rest/o": [{"id": "org1", "name": "Field Ops"}],
                    "/rest/o/org1/d": [BR1, B20, OTHER, OFFLINE],
                    "/rest/o/org1/d/202": {**B20, "starlink": {"status": "Searching"}},
                }.get(path)
                if data is None:
                    return self._send(200, {"resp_code": "INVALID_INPUT", "message": "not found"})
                self._send(200, {"resp_code": "SUCCESS", "data": data})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"


class MappingTest(unittest.TestCase):
    def test_full_dish_details(self):
        (r,) = ic.readings_for_device(BR1, "2026-12-18T00:00:00Z", 60)
        self.assertEqual(r["terminal_id"], "ut01000000-00000000-0abc1234")
        self.assertEqual(r["dish_name"], "Truck 7 BR1 Starlink")
        self.assertEqual(r["state"], "CONNECTED")
        self.assertEqual(r["software_version"], "2026.11.25.mr52640")
        self.assertEqual(r["latency_ms"], 41.5)
        self.assertEqual(r["drop_rate"], 0.002)
        self.assertEqual(r["downlink_bps"], 2.5e7)
        self.assertAlmostEqual(r["fraction_obstructed"], 0.025)   # 2.5 (%) -> fraction
        self.assertIs(r["currently_obstructed"], False)
        self.assertEqual(r["uptime_s"], 86400)
        self.assertEqual(r["alerts"], ["thermal_throttle"])
        self.assertEqual((r["lat"], r["lon"]), (39.10, -104.80))

    def test_link_only(self):
        (r,) = ic.readings_for_device(B20, "t", 60)
        self.assertEqual(r["terminal_id"], "peplink-4444-5555-6666-3")
        self.assertEqual(r["state"], "DISCONNECTED")
        self.assertTrue(r["link_only"])

    def test_skips_other_and_offline(self):
        self.assertEqual(ic.readings_for_device(OTHER, "t", 60), [])
        self.assertEqual(ic.readings_for_device(OFFLINE, "t", 60), [])

    def test_value_parsing(self):
        self.assertEqual(ic._state("Online"), "CONNECTED")
        self.assertEqual(ic._state("No sats"), "NO_SATS")
        self.assertEqual(ic._fraction("4%"), 0.04)
        self.assertEqual(ic._fraction(0.5), 0.5)
        self.assertEqual(ic._bps("25 Mbps"), 25e6)
        self.assertEqual(ic._alerts("a, b"), ["a", "b"])


class ConnectorTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeInControl()
        self.tmp = tempfile.TemporaryDirectory()
        self.client = ic.InControl(self.fake.base, "cid", "s3cret", os.path.join(self.tmp.name, "token.json"))
        self.cfg = {"interval_s": 60, "org_ids": [], "device_detail": "auto"}

    def tearDown(self):
        self.fake.srv.shutdown()
        self.tmp.cleanup()

    def test_poll(self):
        batches = ic.poll(self.client, self.cfg)
        by_site = {m["site"]: (m, rs) for m, rs in batches}
        self.assertEqual(set(by_site), {"Ranch", "HQ"})
        meta, (r,) = by_site["HQ"]
        self.assertEqual(meta["agent_id"], "incontrol:4444-5555-6666")
        self.assertEqual(meta["region"], "Field Ops")
        self.assertEqual(r["state"], "SEARCHING")          # found in the detail call
        self.assertIn("/rest/o/org1/d/202", self.fake.calls)
        self.assertNotIn("/rest/o/org1/d/101", self.fake.calls)  # list already had the dish
        # token saved privately and reused by a new client
        path = os.path.join(self.tmp.name, "token.json")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        ic.poll(ic.InControl(self.fake.base, "cid", "s3cret", path), self.cfg)
        self.assertEqual(self.fake.tokens_issued, 1)

    def test_expired_token_and_rate_limit(self):
        ic.poll(self.client, self.cfg)
        self.fake.expire_next = True
        ic.poll(self.client, self.cfg)
        self.assertEqual(self.fake.tokens_issued, 2)
        self.fake.rate_limit_next = True
        self.assertEqual(len(ic.poll(self.client, self.cfg)), 2)

    def test_bad_credentials(self):
        bad = ic.InControl(self.fake.base, "cid", "wrong")
        with self.assertRaises(ic.InControlError):
            bad.organizations()

    def test_to_receiver(self):
        import starlink_receiver as rcv
        store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), rcv.make_handler(store, {"rx-token"}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            cfg = {**self.cfg, "receiver_url": f"http://127.0.0.1:{srv.server_address[1]}/v1/readings",
                   "receiver_token": "rx-token"}
            for meta, readings in ic.poll(self.client, cfg):
                ic.send(cfg, meta, readings)
            rows = {t["terminal_id"]: t for t in store.terminal_rows()}
            t = rows["ut01000000-00000000-0abc1234"]
            self.assertEqual((t["site"], t["status"]), ("Ranch", "Degraded"))  # thermal_throttle alert
            self.assertIn("peplink-4444-5555-6666-3", rows)
        finally:
            srv.shutdown()

    def test_discover(self):
        out = os.path.join(self.tmp.name, "d.json")
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ic.discover(self.client, self.cfg, out)
        self.assertIn("    starlink_status:\n      alerts.alert_motors_stuck: bool", buf.getvalue())
        self.assertNotIn("41.5", buf.getvalue())          # shapes only, no values
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o600)
        self.assertEqual(len(json.load(open(out))["organizations"][0]["devices"]), 4)


if __name__ == "__main__":
    unittest.main()
