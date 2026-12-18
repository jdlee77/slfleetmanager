"""Agent location sources: a fake gpsd, fixed positions, and which one wins.

Run:  python3 -m unittest discover -s tests -v
"""
import json
import os
import socket
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "agent"), os.path.join(ROOT, "incontrol")]

import starlink_agent as agent  # noqa: E402


class FakeGpsd:
    """Answers ?WATCH with gpsd's usual VERSION/DEVICES/WATCH lines, then the given reports."""

    def __init__(self, reports):
        self.reports = reports
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.address = "127.0.0.1:%d" % self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.recv(1024)
                lines = [{"class": "VERSION", "release": "3.25"}, {"class": "DEVICES", "devices": []},
                         {"class": "WATCH", "enable": True}, {"class": "SKY"}] + self.reports
                conn.sendall(b"".join(json.dumps(m).encode() + b"\n" for m in lines))

    def close(self):
        self.sock.close()


class GpsdTest(unittest.TestCase):
    def test_fix(self):
        g = FakeGpsd([{"class": "TPV", "mode": 1}, {"class": "TPV", "mode": 3, "lat": 31.05, "lon": -100.21, "altMSL": 600}])
        try:
            fix = agent.Gpsd(g.address).position()
            self.assertEqual(fix, {"lat": 31.05, "lon": -100.21, "alt": 600, "loc_source": "gps"})
        finally:
            g.close()

    def test_no_fix_keeps_last_for_a_while(self):
        g = FakeGpsd([{"class": "TPV", "mode": 3, "lat": 31.05, "lon": -100.21}])
        reader = agent.Gpsd(g.address)
        try:
            self.assertIsNotNone(reader.position())
            g.reports = [{"class": "TPV", "mode": 1}]       # lost the sky
            self.assertEqual(reader.position()["lat"], 31.05)
            reader.fix_at -= agent.Gpsd.FIX_MAX_AGE_S + 1    # ...for longer than 10 minutes
            self.assertIsNone(reader.position())
        finally:
            g.close()

    def test_gpsd_not_running(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertIsNone(agent.Gpsd(f"127.0.0.1:{port}").position())


class PrecedenceTest(unittest.TestCase):
    def test_order(self):
        fixed = agent.fixed_position({"lat": 39.7, "lon": -105.0})
        gps = {"lat": 31.0, "lon": -100.0, "loc_source": "gps"}
        dish = {"lat": 30.0, "lon": -97.0, "loc_source": "dish"}
        self.assertEqual(agent.add_location(dict(dish), gps, fixed)["loc_source"], "dish")
        self.assertEqual(agent.add_location({}, gps, fixed)["loc_source"], "gps")
        self.assertEqual(agent.add_location({}, None, fixed), {"lat": 39.7, "lon": -105.0, "loc_source": "fixed"})
        self.assertEqual(agent.add_location({}, None, None), {})

    def test_fixed_validation(self):
        self.assertIsNone(agent.fixed_position({}))
        self.assertIsNone(agent.fixed_position({"lat": 95, "lon": 0}))
        self.assertIsNone(agent.fixed_position({"lat": "39", "lon": "-105"}))

    def test_incontrol_marks_router_position(self):
        import starlink_incontrol as ic
        dev = {"id": 1, "sn": "S1", "name": "R", "onlineStatus": "ONLINE", "latitude": 39.1, "longitude": -104.8,
               "interfaces": [{"id": 1, "name": "Starlink", "status": "Connected"}]}
        (r,) = ic.readings_for_device(dev, "t", 60)
        self.assertEqual((r["lat"], r["loc_source"]), (39.1, "router"))


if __name__ == "__main__":
    unittest.main()
