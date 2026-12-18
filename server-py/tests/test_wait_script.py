"""scripts/wait-task.sh against a live test server: exit codes and the token."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hermes_bridge import waiting
from hermes_bridge.config import AuthSettings
from tests.test_waiting import LiveServer, TimedBackend

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "wait-task.sh"
DONE, PARTIAL, CANCELLED, SLOW = "a" * 32, "b" * 32, "c" * 32, "d" * 32
TOOLS = ("sh", "curl", "python3")


@unittest.skipIf(sys.platform == "win32" or not all(shutil.which(t) for t in TOOLS),
                 "needs a POSIX shell, curl and python3")
class WaitScriptTests(unittest.TestCase):
    def setUp(self):
        waiting.reset()
        self.addCleanup(waiting.reset)
        self.backend = TimedBackend()
        self.backend.add(DONE, state="succeeded")
        self.backend.add(PARTIAL, state="succeeded", reply="Gave up.\nSTATUS: PARTIAL")
        self.backend.add(CANCELLED, state="cancelled")

    def run_script(self, *args, env=None, timeout=60):
        environ = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_BRIDGE_")}
        environ.update(env or {})
        return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True,
                              env=environ, timeout=timeout)

    def test_exit_codes(self):
        server = LiveServer(self, self.backend)
        base = f"http://127.0.0.1:{server.port}"
        for task_id, code in ((DONE, 0), (PARTIAL, 3), (CANCELLED, 1)):
            done = self.run_script(task_id, base)
            self.assertEqual(done.returncode, code, (task_id, done.stdout, done.stderr))
            self.assertIn(f'"task_id":"{task_id}"', done.stdout.replace(" ", ""))

    def test_waits_for_a_task_that_finishes_later(self):
        self.backend.add(SLOW, finish_after=1.5)
        server = LiveServer(self, self.backend)
        done = self.run_script(SLOW, env={"HERMES_BRIDGE_URL": f"http://127.0.0.1:{server.port}"})
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_usage_and_http_errors_exit_2(self):
        server = LiveServer(self, self.backend)
        base = f"http://127.0.0.1:{server.port}"
        self.assertEqual(self.run_script().returncode, 2)
        self.assertEqual(self.run_script("not-hex", base).returncode, 2)
        unknown = self.run_script("f" * 32, base)
        self.assertEqual(unknown.returncode, 2)
        self.assertIn("404", unknown.stderr)

    def test_token_from_env_and_file_is_sent_and_never_printed(self):
        token = "s" * 40
        os.environ["HERMES_BRIDGE_SCRIPT_TEST_TOKEN"] = token
        self.addCleanup(os.environ.pop, "HERMES_BRIDGE_SCRIPT_TEST_TOKEN", None)
        server = LiveServer(self, self.backend, auth=AuthSettings(bearer_token_env="HERMES_BRIDGE_SCRIPT_TEST_TOKEN"))
        base = f"http://127.0.0.1:{server.port}"
        refused = self.run_script(DONE, base)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("401", refused.stderr)
        by_env = self.run_script(DONE, base, env={"HERMES_BRIDGE_TOKEN": token})
        path = Path(tempfile.mkdtemp()) / "token"
        path.write_text(token + "\n")
        by_file = self.run_script(DONE, base, env={"HERMES_BRIDGE_TOKEN_FILE": str(path)})
        for done in (by_env, by_file):
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn(token, done.stdout + done.stderr)

    def test_unreachable_bridge_retries_then_exits_2(self):
        done = self.run_script(DONE, "http://127.0.0.1:9", timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn("can't reach", done.stderr)


if __name__ == "__main__":
    unittest.main()
