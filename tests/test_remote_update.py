"""Remote updates: the central dashboard asks a field Pi to update, through the agent's replies.

Run:  python3 -m unittest discover -s tests -v
"""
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
sys.path[:0] = [os.path.join(ROOT, "receiver"), os.path.join(ROOT, "agent")]
import starlink_agent as agent  # noqa: E402
import starlink_receiver as rcv  # noqa: E402


def reading(tid="ut-1"):
    return {"ts": rcv.iso(rcv.now_utc()), "terminal_id": tid, "dish_name": "Gen2", "reachable": True,
            "state": "CONNECTED", "latency_ms": 30}


def later(seconds=5):
    return rcv.iso(rcv.now_utc() + dt.timedelta(seconds=seconds))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        self.pi = {"agent_id": "pi-ranch", "site": "Ranch", "version": "0.5.0", "interval_s": 60, "remote_update": True,
                   "updater": {"state": "idle", "message": "This Pi is up to date.", "installed": "v0.5.0", "updated_at": later(-60)}}
        self.store.ingest(self.pi, [reading("ut-1")])
        self.store.ingest({"agent_id": "pi-old", "site": "Hill", "version": "0.4.0"}, [reading("ut-2")])
        self.store.ingest({"agent_id": "incontrol:123", "site": "Truck", "version": "incontrol-0.5.0"}, [reading("ut-3")])
        self.store.ingest({"agent_id": "pi-new", "site": "Base", "version": "0.6.0"}, [reading("ut-4")])

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self):
        return {a["agent_id"]: a for a in self.store.agent_rows()}

    def events(self, kind):
        return [r["detail"] for r in self.store.db.execute("SELECT detail FROM events WHERE kind=?", (kind,))]

    def test_push_all_skips_connectors_and_newer_pis(self):
        self.assertEqual(sorted(self.store.push_update(None, "v0.6.0")), ["pi-old", "pi-ranch"])
        rows = self.rows()
        self.assertEqual(rows["incontrol:123"]["kind"], "connector")
        self.assertIsNone(rows["pi-new"]["push"])
        self.assertEqual(rows["pi-old"]["push"]["state"], "waiting")      # v0.4 agents ignore the reply
        self.assertIn("too old", rows["pi-old"]["push"]["text"])
        self.assertEqual(self.store.push_update(["pi-new"], "v0.6.0"), [])
        self.assertEqual(len(self.events("Pi update requested")), 2)

    def test_order_until_the_new_version_reports(self):
        self.assertIsNone(self.store.agent_checkin(self.pi))
        self.store.push_update(["pi-ranch"], "0.6.0")
        order = self.store.agent_checkin(self.pi)
        self.assertEqual(order["tag"], "v0.6.0")
        self.assertRegex(order["id"], r"^[0-9a-f]{16}$")
        self.assertEqual(self.store.agent_checkin(self.pi), order)          # repeated until done; the agent dedupes
        self.assertEqual(self.rows()["pi-ranch"]["push"]["state"], "sent")
        self.store.agent_checkin({**self.pi, "updater": {"state": "installing", "target": "v0.6.0", "updated_at": later()}})
        self.assertEqual(self.rows()["pi-ranch"]["push"]["state"], "installing")
        self.assertIsNone(self.store.agent_checkin({**self.pi, "version": "0.6.0"}))
        self.assertIsNone(self.rows()["pi-ranch"]["push"])
        self.assertEqual(self.events("Pi software updated"), ["pi-ranch now runs 0.6.0"])

    def test_failure_is_shown_once_and_can_be_retried_or_cancelled(self):
        self.store.push_update(["pi-ranch"], "v0.6.0")
        old_error = {"state": "error", "message": "old problem", "updated_at": later(-3600)}
        self.store.agent_checkin({**self.pi, "updater": old_error})
        self.assertEqual(self.rows()["pi-ranch"]["push"]["state"], "sent")   # an error from before the order doesn't count
        failed = {"state": "error", "message": "Update to v0.6.0 failed and the previous version was restored.",
                  "updated_at": later(), "last_result": {"tag": "v0.6.0", "ok": False, "at": later()}}
        self.store.agent_checkin({**self.pi, "updater": failed})
        self.store.agent_checkin({**self.pi, "updater": failed})
        row = self.rows()["pi-ranch"]
        self.assertEqual(row["push"]["state"], "error")
        self.assertIn("previous version was restored", row["push"]["text"])
        self.assertEqual(len(self.events("Pi update failed")), 1)
        first = self.store.agent_checkin(self.pi)["id"]
        self.store.push_update(["pi-ranch"], "v0.6.0")                     # Try again: a new order id
        self.assertNotEqual(self.store.agent_checkin(self.pi)["id"], first)
        self.assertEqual(self.store.cancel_update(["pi-ranch"]), 1)
        self.assertIsNone(self.store.agent_checkin(self.pi))

    def test_no_updater_on_the_pi(self):
        self.store.push_update(["pi-ranch"], "v0.6.0")
        self.store.agent_checkin({**self.pi, "updater": None})
        self.assertIn("no updater", self.rows()["pi-ranch"]["push"]["text"])


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        self.status = os.path.join(self.tmp.name, "status.json")
        self.write_status(None)
        admin = rcv.Admin(os.path.join(self.tmp.name, "update-request.json"), self.status)
        dash = rcv.Dashboard(os.path.join(ROOT, "receiver", "web"), rcv.hash_password("right-password", iterations=1000))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), rcv.make_handler(self.store, {"agent-token"}, dash, admin))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.auth = "Basic " + base64.b64encode(b"admin:right-password").decode()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def write_status(self, latest):
        with open(self.status, "w") as f:
            json.dump({"state": "idle", "installed": "v0.5.0", **({"latest": {"tag": latest}} if latest else {})}, f)

    def call(self, path, body, auth=None, headers=None):
        h = {"Content-Type": "application/json", "Authorization": auth or self.auth, **(headers or {})}
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def send(self, version="0.5.0"):
        meta = {"agent_id": "pi-ranch", "site": "Ranch", "version": version, "remote_update": True,
                "updater": {"state": "idle", "installed": "v" + version}}
        return self.call("/v1/readings", {"agent": meta, "readings": [reading()]}, auth="Bearer agent-token")

    def test_push_through_the_agent_reply(self):
        code, reply = self.send()
        self.assertEqual((code, reply), (200, {"accepted": 1}))
        self.assertEqual(self.call("/ui/push-update", {"agents": "all"}, auth="Basic bm9wZTpub3Bl")[0], 401)
        self.assertEqual(self.call("/ui/push-update", {"agents": "all"}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("/ui/push-update", {"agents": "everyone"})[0], 400)
        self.assertEqual(self.call("/ui/push-update", {"agents": [1]})[0], 400)
        code, msg = self.call("/ui/push-update", {"agents": "all"})
        self.assertEqual(code, 409)                                          # no release known yet
        self.assertIn("Check for updates", msg)
        self.write_status("v0.6.0")
        code, d = self.call("/ui/push-update", {"agents": ["pi-ranch"]})
        self.assertEqual((code, d["tag"], d["asked"]), (200, "v0.6.0", ["pi-ranch"]))
        code, reply = self.send()
        self.assertEqual(reply["update"]["tag"], "v0.6.0")
        self.assertEqual(self.call("/ui/push-update", {"agents": "all", "cancel": True})[0], 400)
        self.assertEqual(self.call("/ui/push-update", {"agents": ["pi-ranch"], "cancel": True})[1], {"cancelled": 1})
        self.assertNotIn("update", self.send()[1])


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.req = os.path.join(self.tmp.name, "update-request.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_order_handed_over_once(self):
        orders = agent.UpdateOrders(self.req)
        self.assertFalse(orders.handle(None))
        self.assertFalse(orders.handle({"id": "abc", "tag": "v0.6.0"}))            # id too short
        self.assertFalse(orders.handle({"id": "0123456789abcdef", "tag": "$(reboot)"}))
        self.assertFalse(os.path.exists(self.req))
        self.assertTrue(orders.handle({"id": "0123456789abcdef", "tag": "v0.6.0"}))
        with open(self.req) as f:
            self.assertEqual({k: v for k, v in json.load(f).items() if k != "at"},
                             {"action": "install", "tag": "v0.6.0", "id": "0123456789abcdef"})
        os.remove(self.req)                                                        # the updater took it
        self.assertFalse(orders.handle({"id": "0123456789abcdef", "tag": "v0.6.0"}))
        self.assertFalse(agent.UpdateOrders(self.req).handle({"id": "0123456789abcdef", "tag": "v0.6.0"}))  # after a restart
        self.assertTrue(orders.handle({"id": "fedcba9876543210", "tag": "v0.6.0"}))  # Try again

    def test_updater_status(self):
        path = os.path.join(self.tmp.name, "status.json")
        self.assertIsNone(agent.updater_status(path))
        with open(path, "w") as f:
            json.dump({"state": "idle", "message": "x" * 1000, "installed": "v0.5.0", "token_set": True,
                       "log": ["lots"], "latest": {"notes": "long"}, "last_result": {"tag": "v0.5.0", "ok": True, "at": "z", "extra": 1}}, f)
        st = agent.updater_status(path)
        self.assertEqual(len(st["message"]), 300)
        self.assertNotIn("log", st)
        self.assertEqual(st["last_result"], {"tag": "v0.5.0", "ok": True, "at": "z"})


if __name__ == "__main__":
    unittest.main()
