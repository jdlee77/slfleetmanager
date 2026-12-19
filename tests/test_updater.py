"""Software updates: a fake GitHub -> the updater (dry mode) -> status -> the Admin endpoints.

Run:  python3 -m unittest discover -s tests -v
The updater runs with STARLINK_UPDATE_DRY=1: it downloads, verifies and unpacks
for real, but doesn't run installers or systemctl.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "receiver"))
UPDATER = os.path.join(ROOT, "updater", "starlink-update")
TOKEN = "github_pat_" + "A" * 40
with open(os.path.join(ROOT, "VERSION")) as _f:
    TAG = "v" + _f.read().strip()


class FakeGitHub:
    """Private repo o/r with one release. Asset downloads redirect to another host, like GitHub's."""

    def __init__(self, bundle_dir):
        self.bundle_dir = bundle_dir
        self.blob_auth = []
        self.bad_sum = False
        fake = self

        class Blob(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                fake.blob_auth.append(self.headers.get("Authorization"))
                name = self.path.rsplit("/", 1)[1]
                with open(os.path.join(fake.bundle_dir, name), "rb") as f:
                    data = f.read()
                if name.endswith(".sha256") and fake.bad_sum:
                    data = b"0" * 64 + data[64:]
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class Api(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self._json(404, {"message": "Not Found"})  # what GitHub says for a private repo
                base = f"http://127.0.0.1:{fake.api.server_address[1]}"
                name = f"starlink-fleet-{TAG}.tar.gz"
                if self.path == "/repos/o/r/releases/latest":
                    return self._json(200, {"tag_name": TAG, "name": f"Starlink fleet {TAG}", "body": "Map pins and updates",
                                            "published_at": "2026-12-18T00:00:00Z", "html_url": "https://example/r",
                                            "assets": [{"name": name, "url": f"{base}/repos/o/r/releases/assets/1", "size": 1},
                                                       {"name": name + ".sha256", "url": f"{base}/repos/o/r/releases/assets/2"}]})
                if self.path.startswith("/repos/o/r/releases/assets/"):
                    which = name if self.path.endswith("/1") else name + ".sha256"
                    self.send_response(302)  # to a different host: the token must not follow
                    self.send_header("Location", f"http://localhost:{fake.blob.server_address[1]}/b/{which}")
                    self.end_headers()
                    return
                if self.path == "/repos/o/r":
                    return self._json(200, {"full_name": "o/r"})
                self._json(404, {"message": "Not Found"})

        self.blob = ThreadingHTTPServer(("127.0.0.1", 0), Blob)
        self.api = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        for s in (self.blob, self.api):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.api.server_address[1]}"

    def close(self):
        for s in (self.blob, self.api):
            s.shutdown()
            s.server_close()


class UpdaterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dist = tempfile.TemporaryDirectory()
        subprocess.run([os.path.join(ROOT, "build-bundle.sh")], check=True, capture_output=True,
                       env={**os.environ, "OUT": cls.dist.name})

    @classmethod
    def tearDownClass(cls):
        cls.dist.cleanup()

    def setUp(self):
        self.gh = FakeGitHub(self.dist.name)
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.paths = {k: os.path.join(d, k) for k in ("conf", "state", "setup", "rx")}
        for p in self.paths.values():
            os.makedirs(p)
        with open(os.path.join(self.paths["conf"], "config.toml"), "w") as f:
            f.write('repo = "o/r"\nauto_install = false\n')
        with open(os.path.join(self.paths["setup"], "VERSION"), "w") as f:
            f.write("0.2.0\n")
        self.request = os.path.join(self.paths["rx"], "update-request.json")
        self.env = {**os.environ, "STARLINK_UPDATE_DRY": "1", "STARLINK_UPDATE_API": self.gh.url,
                    "STARLINK_UPDATE_CONF": self.paths["conf"], "STARLINK_UPDATE_STATE": self.paths["state"],
                    "STARLINK_SETUP_DIR": self.paths["setup"], "STARLINK_UPDATE_REQUEST": self.request,
                    "NO_PROXY": "*", "no_proxy": "*"}

    def tearDown(self):
        self.gh.close()
        self.tmp.cleanup()

    def updater(self, *args, env=None):
        return subprocess.run([sys.executable, UPDATER, *args], capture_output=True, text=True, env={**self.env, **(env or {})})

    def status(self):
        with open(os.path.join(self.paths["state"], "status.json")) as f:
            return json.load(f)

    def save_token(self):
        p = subprocess.run([sys.executable, UPDATER, "set-token"], input=TOKEN + "\n", capture_output=True, text=True, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(os.stat(os.path.join(self.paths["conf"], "token")).st_mode & 0o777, 0o600)

    def test_private_repo_needs_token(self):
        p = self.updater("check")
        self.assertEqual(p.returncode, 1)
        st = self.status()
        self.assertEqual(st["state"], "error")
        self.assertIn("access token", st["message"])
        self.assertFalse(st["token_set"])
        self.assertNotIn(TOKEN, json.dumps(st))

    def test_check_and_install(self):
        self.save_token()
        self.assertEqual(self.updater("check").returncode, 0)
        st = self.status()
        self.assertTrue(st["update_available"])
        self.assertEqual((st["installed"], st["latest"]["tag"], st["latest"]["notes"]), ("v0.2.0", TAG, "Map pins and updates"))
        p = self.updater("install", TAG)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        st = self.status()
        self.assertEqual((st["state"], st["installed"], st["update_available"]), ("idle", TAG, False))
        self.assertTrue(st["last_result"]["ok"])
        self.assertTrue(any("Checksum matches" in line for line in st["log"]))
        self.assertTrue(self.gh.blob_auth and all(a is None for a in self.gh.blob_auth))  # token not sent to the download host
        self.assertNotIn(TOKEN, json.dumps(st))
        self.assertIn("up to date", self.updater("check").stdout)

    def test_bad_checksum_changes_nothing(self):
        self.save_token()
        self.gh.bad_sum = True
        p = self.updater("install")
        self.assertEqual(p.returncode, 1)
        st = self.status()
        self.assertIn("SHA-256", st["message"])
        self.assertEqual(st["installed"], "v0.2.0")

    def test_unhealthy_update_rolls_back(self):
        self.save_token()
        p = self.updater("install", env={"STARLINK_UPDATE_FAIL_HEALTH": "1"})
        self.assertEqual(p.returncode, 1)
        st = self.status()
        self.assertEqual(st["state"], "error")
        self.assertIn("previous version was restored", st["message"])
        self.assertFalse(st["last_result"]["ok"])

    def test_requests_from_the_dashboard(self):
        import starlink_receiver as rcv
        admin = rcv.Admin(self.request, os.path.join(self.paths["state"], "status.json"))
        self.assertEqual(admin.status()["state"], "missing")
        self.assertIn("token", admin.request({"action": "token", "token": "not a token!"}))
        self.assertIsNone(admin.request({"action": "token", "token": TOKEN}))
        self.assertEqual(os.stat(self.request).st_mode & 0o777, 0o600)
        self.assertIn("busy", admin.request({"action": "check"}))   # one request at a time
        self.assertEqual(self.updater("request").returncode, 0)      # what starlink-update.path starts
        self.assertFalse(os.path.exists(self.request))
        st = admin.status()
        self.assertTrue(st["token_set"])
        self.assertTrue(st["update_available"])                        # saving a token checks at once
        self.assertIsNone(admin.request({"action": "settings", "auto_install": True}))
        self.updater("request")
        with open(os.path.join(self.paths["conf"], "config.toml")) as f:
            self.assertIn("auto_install = true", f.read())
        self.assertIsNone(admin.request({"action": "install", "tag": TAG}))
        self.updater("request")
        self.assertEqual(admin.status()["installed"], TAG)
        self.assertIn("unknown", admin.request({"action": "rm -rf"}))
        self.assertIn("tag", admin.request({"action": "install", "tag": "$(reboot)"}))

    def test_requests_from_the_agent(self):
        """The central dashboard pushed an update: the agent's request file can only ask for an install."""
        self.save_token()
        agent_req = os.path.join(self.paths["rx"], "agent-request.json")
        env = {"STARLINK_UPDATE_AGENT_REQUEST": agent_req}

        def leave(obj):
            with open(agent_req, "w") as f:
                json.dump(obj, f)

        leave({"action": "token", "token": "github_pat_" + "B" * 40})
        self.updater("request", env=env)
        self.assertFalse(os.path.exists(agent_req))
        with open(os.path.join(self.paths["conf"], "token")) as f:
            self.assertEqual(f.read().strip(), TOKEN)                  # settings can't come from the agent
        self.assertIn("wasn't a valid install request", self.status()["log"][-1])
        os.symlink(os.path.join(self.paths["conf"], "config.toml"), agent_req)
        self.updater("request", env=env)
        self.assertFalse(os.path.lexists(agent_req))                   # links aren't followed, just removed
        self.assertTrue(os.path.exists(os.path.join(self.paths["conf"], "config.toml")))
        leave({"action": "install", "tag": "v0.1.0"})
        self.updater("request", env=env)
        self.assertIn("already has v0.2.0", self.status()["message"])
        leave({"action": "install", "tag": TAG, "id": "0123456789abcdef"})
        p = self.updater("request", env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.status()["installed"], self.status()["last_result"]["ok"]), (TAG, True))

    def test_push_from_the_dashboard_to_a_field_pi(self):
        """Dashboard -> receiver reply -> agent -> request file -> updater installs."""
        import starlink_receiver as rcv
        sys.path.insert(0, os.path.join(ROOT, "agent"))
        import starlink_agent as agent
        self.save_token()
        self.updater("check")
        store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), rcv.make_handler(store, {"agent-token"}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        agent_req = os.path.join(self.paths["rx"], "agent-request.json")
        cfg = {"receiver_url": f"http://127.0.0.1:{srv.server_address[1]}/v1/readings", "token": "agent-token"}
        status_path = os.path.join(self.paths["state"], "status.json")
        orders = agent.UpdateOrders(agent_req)

        def cycle(version):
            box = agent.Outbox(100, None)
            box.add([{"ts": rcv.iso(rcv.now_utc()), "terminal_id": "ut-1", "reachable": True, "state": "CONNECTED"}])
            meta = {"agent_id": "pi-field", "site": "Field", "version": version, "remote_update": True,
                    "updater": agent.updater_status(status_path)}
            sent, order = agent.flush(box, cfg, meta)
            self.assertEqual(sent, 1)
            return orders.handle(order)

        self.assertFalse(cycle("0.2.0"))
        self.assertEqual(store.push_update(None, TAG), ["pi-field"])
        self.assertTrue(cycle("0.2.0"))
        self.assertFalse(cycle("0.2.0"))                                 # handed over once
        p = self.updater("request", env={"STARLINK_UPDATE_AGENT_REQUEST": agent_req})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.status()["installed"], TAG)
        cycle(TAG[1:])                                                   # the agent restarts on the new version
        self.assertEqual([a["push"] for a in store.agent_rows()], [None])


class AdminEndpointTest(unittest.TestCase):
    def setUp(self):
        import starlink_receiver as rcv
        self.tmp = tempfile.TemporaryDirectory()
        self.store = rcv.Store(os.path.join(self.tmp.name, "fleet.db"))
        self.store.ingest({"agent_id": "pi-ranch", "site": "Ranch", "version": "0.2.0", "interval_s": 60},
                          [{"ts": "2026-12-18T00:00:00Z", "terminal_id": "ut-1", "dish_name": "Gen2", "reachable": True,
                            "state": "CONNECTED", "latency_ms": 30}])
        with open(os.path.join(self.tmp.name, "status.json"), "w") as f:
            json.dump({"state": "idle", "installed": "v0.2.0", "token_set": True, "log": []}, f)
        self.admin = rcv.Admin(os.path.join(self.tmp.name, "update-request.json"), os.path.join(self.tmp.name, "status.json"))
        dash = rcv.Dashboard(os.path.join(ROOT, "receiver", "web"), rcv.hash_password("right-password", iterations=1000))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), rcv.make_handler(self.store, {"agent-token"}, dash, self.admin))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.auth = "Basic " + base64.b64encode(b"admin:right-password").decode()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None, auth=True, headers=None):
        h = {**({"Authorization": self.auth} if auth else {}), **(headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=data, headers=h, method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_admin_json(self):
        self.assertEqual(self.call("/ui/admin.json", auth=False)[0], 401)
        code, body = self.call("/ui/admin.json")
        d = json.loads(body)
        self.assertEqual(code, 200)
        self.assertEqual(d["update"]["installed"], "v0.2.0")
        self.assertIn("hostname", d["system"])
        self.assertEqual((d["agents"][0]["agent_id"], d["agents"][0]["version"]), ("pi-ranch", "0.2.0"))

    def test_admin_post(self):
        self.assertEqual(self.call("/ui/admin", {"action": "check"}, auth=False)[0], 401)
        self.assertEqual(self.call("/ui/admin", {"action": "check"}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("/ui/admin", {"action": "check"}, headers={"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.call("/ui/admin", {"action": "nope"})[0], 400)
        self.assertEqual(self.call("/ui/admin", {"action": "check"}, headers={"Origin": self.base})[0], 202)
        self.assertEqual(self.call("/ui/admin", {"action": "check"})[0], 409)   # still waiting for the updater
        with open(self.admin.request_path) as f:
            self.assertEqual(json.load(f)["action"], "check")


class VersionTest(unittest.TestCase):
    def test_versions_match(self):
        sys.path[:0] = [os.path.join(ROOT, "agent"), os.path.join(ROOT, "incontrol")]
        import starlink_agent
        import starlink_incontrol
        import starlink_receiver
        v = TAG[1:]
        self.assertEqual((starlink_agent.AGENT_VERSION, starlink_incontrol.VERSION, starlink_receiver.RECEIVER_VERSION), (v, v, v))


if __name__ == "__main__":
    unittest.main()
