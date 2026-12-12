"""Tests the real one-shot backend with a stub script in place of Hermes.
Hermes itself is never run."""

import json
import sys
import tempfile
import time
import unittest
import unittest.mock
from datetime import date
from pathlib import Path

from mcp import Client

from hermes_bridge.config import Config
from hermes_bridge.hermes_oneshot import HermesOneshotBackend
from hermes_bridge.server import build_server, check_devlogs, make_backend

# Stands in for `hermes chat`: prints where it ran and the prompt, fails if asked to.
STUB = """
import os, sys
prompt = open(sys.argv[1]).read()
print("cwd=" + os.getcwd())
print("prompt=" + prompt)
print("oops on stderr", file=sys.stderr)
sys.exit(3 if "FAIL" in prompt else 0)
"""


class OneshotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo-a"
        self.repo.mkdir()
        (self.repo / "DEVLOG.md").write_text(
            "# Devlog\n\n## 2026-12-01\nset up CI\n\n## 2026-12-10 parser\nadded parser\n")
        stub = self.tmp / "fake_hermes.py"
        stub.write_text(STUB)
        self.backend = HermesOneshotBackend(
            repos={"repo-a": str(self.repo)}, runs_dir=self.tmp / "runs",
            command=[sys.executable, str(stub), "{prompt_file}"])
        self.server = build_server(Config(repos={"repo-a": str(self.repo)}), self.backend)

    async def poll_until_done(self, client, task_id):
        for _ in range(100):
            r = await client.call_tool("task_status", {"task_id": task_id})
            if r.structured_content["state"] in ("succeeded", "failed"):
                return r.structured_content
            time.sleep(0.05)
        self.fail("stub never finished")

    async def test_success_records_log_pid_and_exit_code(self):
        async with Client(self.server) as client:
            r = await client.call_tool("start_task", {"repo": "repo-a", "prompt": "add a README"})
            task_id = r.structured_content["task_id"]
            status = await self.poll_until_done(client, task_id)
        self.assertEqual(status["state"], "succeeded")
        self.assertIn("cwd=" + str(self.repo), status["last_log_lines"])
        self.assertIn("prompt=add a README", status["last_log_lines"])
        self.assertIn("oops on stderr", status["last_log_lines"])
        meta = json.loads((self.tmp / "runs" / task_id / "meta.json").read_text())
        self.assertEqual((meta["exit_code"], meta["state"]), (0, "succeeded"))
        self.assertIsInstance(meta["pid"], int)
        self.assertEqual((self.tmp / "runs" / task_id / "prompt.txt").read_text(), "add a README")

    async def test_non_zero_exit_is_failed(self):
        async with Client(self.server) as client:
            r = await client.call_tool("start_task", {"repo": "repo-a", "prompt": "FAIL now"})
            status = await self.poll_until_done(client, r.structured_content["task_id"])
        self.assertEqual(status["state"], "failed")

    async def test_missing_repo_path_is_a_tool_error(self):
        backend = HermesOneshotBackend(repos={"repo-b": str(self.tmp / "nope")}, runs_dir=self.tmp / "r2")
        server = build_server(Config(repos={"repo-b": "x"}), backend)
        async with Client(server) as client:
            r = await client.call_tool("start_task", {"repo": "repo-b", "prompt": "hi"})
        self.assertTrue(r.is_error)
        self.assertIn("does not exist", r.content[0].text)

    def test_devlog_split_on_dated_headings(self):
        entries = self.backend.read_devlog("repo-a", date(2026, 12, 5), None)
        self.assertEqual(entries, [(date(2026, 12, 10), "added parser")])

    def test_devlog_exists_checks_the_file(self):
        self.assertTrue(self.backend.devlog_exists("repo-a"))
        (self.repo / "DEVLOG.md").unlink()
        self.assertFalse(self.backend.devlog_exists("repo-a"))

    def test_make_backend_follows_config(self):
        self.assertEqual(type(make_backend(Config())).__name__, "FakeHermesBackend")
        cfg = Config(repos={}, backend="hermes-oneshot", hermes={"runs_dir": str(self.tmp / "r3")})
        self.assertIsInstance(make_backend(cfg), HermesOneshotBackend)

    def test_repo_path_with_tilde_and_env_var_is_expanded(self):
        home = self.tmp / "home"
        (home / "code").mkdir(parents=True)
        self.repo.rename(home / "code" / "repo-a")
        with unittest.mock.patch.dict("os.environ", {"HOME": str(home), "CODE_DIR": str(home / "code")}):
            for path in ("~/code/repo-a", "$CODE_DIR/repo-a"):
                backend = HermesOneshotBackend(repos={"repo-a": path}, runs_dir=self.tmp / "r4")
                self.assertTrue(backend.devlog_exists("repo-a"), path)
                self.assertEqual(len(backend.read_devlog("repo-a", None, None)), 2, path)

    def test_devlog_name_differing_only_in_case_is_found(self):
        (self.repo / "DEVLOG.md").rename(self.repo / "devlog.md")
        self.assertTrue(self.backend.devlog_exists("repo-a"))
        self.assertEqual(self.backend.devlog_location("repo-a"), str(self.repo / "devlog.md"))
        self.assertEqual(len(self.backend.read_devlog("repo-a", None, None)), 2)

    async def test_missing_devlog_message_names_the_path_checked(self):
        (self.repo / "DEVLOG.md").unlink()
        async with Client(self.server) as client:
            r = (await client.call_tool("read_devlog", {"repo": "repo-a"})).structured_content
        self.assertEqual(r["status"], "missing")
        self.assertIn(str(self.repo / "DEVLOG.md"), r["message"])

    def test_startup_warns_when_fake_backend_or_devlog_missing(self):
        config = Config(repos={"repo-a": str(self.repo)})
        self.assertIn("fake", check_devlogs(config, make_backend(config))[0])
        self.assertEqual(check_devlogs(config, self.backend), [])
        (self.repo / "DEVLOG.md").unlink()
        self.assertIn(str(self.repo / "DEVLOG.md"), check_devlogs(config, self.backend)[0])


if __name__ == "__main__":
    unittest.main()
