"""The wizard's confirm screen must reach the question for every combination of answers.

The wizard runs under `set -euo pipefail`, so a `$( [[ ... ]] && echo ...)` that comes out
false inside an assignment ends the whole script without a message.
"""
import itertools
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConfirmScreen(unittest.TestCase):
    def run_confirm(self, **answers):
        with tempfile.TemporaryDirectory() as tmp:
            lib = os.path.join(tmp, "wizard-lib.sh")
            with open(os.path.join(ROOT, "wizard.sh")) as f:
                src = f.read()
            self.assertTrue(src.rstrip().endswith('main "$@"'))
            with open(lib, "w") as f:
                f.write(src.rstrip()[: -len('main "$@"')])
            env = dict(os.environ, NO_TUI="1", DRY_RUN="1", LOG_DRY=os.path.join(tmp, "log"))
            sets = "".join(f'{k}="{v}"; ' for k, v in answers.items())
            script = (f'source "{lib}"; {sets}'
                      'ui_yesno() { printf "%b\\n" "$2"; return 0; }; q_confirm; echo CONFIRMED')
            return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)

    def test_every_combination_reaches_the_question(self):
        for mode, gps, listen, dashboard, auto in itertools.product(
                ["all", "agent", "receiver"], ["yes", "no"], ["lan", "local"], ["yes", "no"], ["yes", "no"]):
            with self.subTest(mode=mode, gps=gps, listen=listen, dashboard=dashboard, auto=auto):
                r = self.run_confirm(MODE=mode, GPS=gps, LISTEN=listen, DASHBOARD=dashboard, AUTO_UPDATE=auto,
                                     USE_TAILSCALE="no", READONLY="no", LOCATION="", RECEIVER_URL="http://r:8080")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("CONFIRMED", r.stdout)
                self.assertIn("Install now?", r.stdout)


if __name__ == "__main__":
    unittest.main()
