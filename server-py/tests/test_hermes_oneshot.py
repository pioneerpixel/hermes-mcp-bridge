"""Tests the real one-shot backend with a stub script in place of Hermes.
Hermes itself is never run."""

import json
import os
import sys
import tempfile
import time
import unittest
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
        # The stub ran in the repo, and the log hides that path from Claude.
        self.assertIn("cwd=<repo>", status["last_log_lines"])
        self.assertNotIn(str(self.tmp), json.dumps(status))
        log = (self.tmp / "runs" / task_id / "run.log").read_text()
        self.assertIn("cwd=" + str(self.repo), log)
        self.assertIn("prompt=add a README", status["last_log_lines"])
        self.assertIn("oops on stderr", status["last_log_lines"])
        meta = json.loads((self.tmp / "runs" / task_id / "meta.json").read_text())
        self.assertEqual((meta["exit_code"], meta["state"]), (0, "succeeded"))
        self.assertIsInstance(meta["pid"], int)
        self.assertEqual((self.tmp / "runs" / task_id / "prompt.txt").read_text(), "add a README")

    async def test_relative_runs_dir_still_reaches_hermes(self):
        # "runs" (the example config's value) is relative to where the server starts,
        # but Hermes starts in the repo, so the prompt path it gets must be absolute.
        stub = self.tmp / "fake_hermes.py"
        server_dir = self.tmp / "server"
        server_dir.mkdir()
        old_cwd = os.getcwd()
        os.chdir(server_dir)
        try:
            backend = HermesOneshotBackend(repos={"repo-a": str(self.repo)}, runs_dir="runs",
                                           command=[sys.executable, str(stub), "{prompt_file}"])
        finally:
            os.chdir(old_cwd)
        server = build_server(Config(repos={"repo-a": str(self.repo)}), backend)
        async with Client(server) as client:
            r = await client.call_tool("start_task", {"repo": "repo-a", "prompt": "add a README"})
            task_id = r.structured_content["task_id"]
            status = await self.poll_until_done(client, task_id)
        self.assertEqual(status["state"], "succeeded")
        self.assertIn("prompt=add a README", status["last_log_lines"])
        self.assertTrue((server_dir / "runs" / task_id / "prompt.txt").exists())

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
        self.assertIn("doesn't exist", r.content[0].text)
        self.assertNotIn(str(self.tmp), r.content[0].text)

    def test_devlog_split_on_dated_headings(self):
        entries = self.backend.read_devlog("repo-a", date(2026, 12, 5), None)
        self.assertEqual(entries, [(date(2026, 12, 10), "added parser")])

    def test_devlog_problem_checks_the_file(self):
        self.assertIsNone(self.backend.devlog_problem("repo-a"))
        (self.repo / "DEVLOG.md").unlink()
        self.assertIn("Looked for DEVLOG.md (any case) at the repo root",
                      self.backend.devlog_problem("repo-a"))

    def test_devlog_found_in_any_case(self):
        (self.repo / "DEVLOG.md").rename(self.repo / "devlog.md")
        self.assertIsNone(self.backend.devlog_problem("repo-a"))
        self.assertEqual(len(self.backend.read_devlog("repo-a", None, None)), 2)

    def test_exact_name_wins_over_other_cases(self):
        (self.repo / "devlog.md").write_text("## 2026-01-01\nother file\n")
        if len({p.name for p in self.repo.iterdir()}) < 2:
            self.skipTest("file system ignores case")
        self.assertEqual(len(self.backend.read_devlog("repo-a", None, None)), 2)

    def test_several_case_matches_are_reported_not_guessed(self):
        (self.repo / "DEVLOG.md").rename(self.repo / "devlog.md")
        (self.repo / "Devlog.md").write_text("## 2026-01-01\nx\n")
        if len({p.name for p in self.repo.iterdir()}) < 2:
            self.skipTest("file system ignores case")
        problem = self.backend.devlog_problem("repo-a")
        self.assertIn("found several: Devlog.md, devlog.md", problem)
        self.assertEqual(self.backend.read_devlog("repo-a", None, None), [])

    def test_link_outside_the_repo_is_not_read(self):
        outside = self.tmp / "secret.md"
        outside.write_text("## 2026-01-01\nnot for Claude\n")
        (self.repo / "DEVLOG.md").unlink()
        (self.repo / "DEVLOG.md").symlink_to(outside)
        self.assertIn("points outside the repo", self.backend.devlog_problem("repo-a"))
        self.assertEqual(self.backend.read_devlog("repo-a", None, None), [])

    def test_link_inside_the_repo_is_read(self):
        (self.repo / "DEVLOG.md").rename(self.repo / "notes.md")
        (self.repo / "DEVLOG.md").symlink_to(self.repo / "notes.md")
        self.assertEqual(len(self.backend.read_devlog("repo-a", None, None)), 2)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can read anything")
    def test_unreadable_devlog_is_reported(self):
        (self.repo / "DEVLOG.md").chmod(0)
        self.addCleanup(lambda: (self.repo / "DEVLOG.md").chmod(0o644))
        self.assertIn("can't read it", self.backend.devlog_problem("repo-a"))

    def test_missing_repo_folder_is_reported(self):
        backend = HermesOneshotBackend(repos={"repo-b": str(self.tmp / "nope")}, runs_dir=self.tmp / "r2")
        self.assertIn("doesn't exist on the server", backend.devlog_problem("repo-b"))

    def test_devlog_file_must_stay_inside_the_repo(self):
        for bad in ("../DEVLOG.md", "/etc/passwd", ""):
            with self.assertRaises(ValueError):
                HermesOneshotBackend(repos={}, runs_dir=self.tmp / "r4", devlog_file=bad)

    def test_startup_warns_when_fake_backend_is_used(self):
        config = Config(repos={"repo-a": str(self.repo)})
        self.assertIn("fake", check_devlogs(config, make_backend(config))[0])
        self.assertEqual(check_devlogs(config, self.backend), [])

    async def test_fake_backend_says_it_reads_no_files(self):
        server = build_server(Config(repos={"repo-a": str(self.repo)}), make_backend(Config()))
        async with Client(server) as client:
            r = (await client.call_tool("read_devlog", {"repo": "repo-a"})).structured_content
        self.assertEqual(r["status"], "missing")
        self.assertIn("fake backend", r["message"])
        self.assertNotIn(str(self.tmp), r["message"])

    def test_tilde_in_repo_path_is_expanded(self):
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(self.tmp)
        self.addCleanup(lambda: os.environ.__setitem__("HOME", old) if old else os.environ.pop("HOME"))
        os.environ["HERMES_BRIDGE_TEST_DIR"] = str(self.tmp)
        self.addCleanup(lambda: os.environ.pop("HERMES_BRIDGE_TEST_DIR"))
        for path in ("~/repo-a", "$HERMES_BRIDGE_TEST_DIR/repo-a"):
            backend = HermesOneshotBackend(repos={"repo-a": path}, runs_dir=self.tmp / "r5")
            self.assertIsNone(backend.devlog_problem("repo-a"), path)
            self.assertEqual(len(backend.read_devlog("repo-a", None, None)), 2, path)

    async def test_missing_devlog_result_names_no_paths_but_logs_them(self):
        (self.repo / "DEVLOG.md").unlink()
        with self.assertLogs("hermes_bridge", "WARNING") as logs:
            async with Client(self.server) as client:
                r = await client.call_tool("read_devlog", {"repo": "repo-a"})
        result = r.structured_content
        self.assertEqual(result["status"], "missing")
        self.assertIn("Looked for DEVLOG.md (any case) at the repo root", result["message"])
        self.assertNotIn(str(self.tmp), json.dumps(result))
        self.assertTrue(any(str(self.repo) in line for line in logs.output))

    def test_make_backend_follows_config(self):
        self.assertEqual(type(make_backend(Config())).__name__, "FakeHermesBackend")
        cfg = Config(repos={}, backend="hermes-oneshot", hermes={"runs_dir": str(self.tmp / "r3")})
        self.assertIsInstance(make_backend(cfg), HermesOneshotBackend)


if __name__ == "__main__":
    unittest.main()
