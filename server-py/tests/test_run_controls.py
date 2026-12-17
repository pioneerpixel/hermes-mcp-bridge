"""Results, limits, cancel, timeout and targets, with tests/fake_hermes.py as Hermes."""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from mcp import Client

from hermes_bridge.config import Config, RunSettings
from hermes_bridge.hermes_oneshot import HermesOneshotBackend
from hermes_bridge.server import build_server

ROOT = Path(__file__).resolve().parent.parent
FAKE = str(ROOT / "tests" / "fake_hermes.py")
COMMAND = [sys.executable, FAKE, "chat", "--oneshot", "-Q", "--query-file", "{prompt_file}"]
POSIX = os.name == "posix"


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.repo = self.tmp / "repo-a"
        self.kb = self.tmp / "kb"
        self.repo.mkdir()
        self.kb.mkdir()
        self.backends = []

    def tearDown(self):
        for backend in self.backends:
            backend.shutdown()

    def make(self, command=None, **settings):
        run = replace(RunSettings(cancel_grace_seconds=5), **settings)
        backend = HermesOneshotBackend({"repo-a": str(self.repo)}, self.tmp / "runs",
                                       command or COMMAND, workspaces={"kb": str(self.kb)},
                                       settings=run)
        self.backends.append(backend)
        config = Config(repos={"repo-a": str(self.repo)}, workspaces={"kb": str(self.kb)}, run=run)
        return backend, build_server(config, backend)

    async def call(self, server, tool, **args):
        async with Client(server) as client:
            return await client.call_tool(tool, args)

    async def data(self, server, tool, **args):
        r = await self.call(server, tool, **args)
        self.assertFalse(r.is_error, r.content[0].text)
        return r.structured_content

    async def start(self, server, prompt, repo="repo-a", **args):
        return (await self.data(server, "start_task", repo=repo, prompt=prompt, **args))["task_id"]

    def wait_for(self, check, what, seconds=20):
        deadline = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), deadline, "timed out waiting for " + what)
            time.sleep(0.05)

    async def finish(self, server, task_id):
        self.wait_for(lambda: self.meta(task_id)["state"] != "running", "the task to finish")
        return await self.data(server, "task_result", task_id=task_id)

    def meta(self, task_id):
        return json.loads((self.tmp / "runs" / task_id / "meta.json").read_text(encoding="utf-8"))

    def events(self, task_id):
        path = self.tmp / "runs" / task_id / "events.jsonl"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def stderr(self, task_id):
        return (self.tmp / "runs" / task_id / "stderr.log").read_text()

    def argv(self, task_id):
        line = next(x for x in self.stderr(task_id).splitlines() if x.startswith("argv="))
        return json.loads(line[5:])


class ResultTests(Base):
    async def test_result_has_answer_session_and_tools_without_paths(self):
        backend, server = self.make()
        self.assertEqual(backend.output_format, "stream-json")  # detected from `chat --help`
        task_id = await self.start(server, "add a README")
        r = await self.finish(server, task_id)
        status = await self.data(server, "task_status", task_id=task_id)
        self.assertEqual((r["state"], r["finished"], r["exit_code"], r["reason"]),
                         ("succeeded", True, 0, None))
        self.assertEqual(r["output_format"], "stream-json")
        self.assertEqual(r["session_id"], "sess-1234")
        self.assertEqual(r["result_text"].replace("\\", "/"), "Done. Changed <repo>/README.md")
        self.assertFalse(r["result_truncated"])
        self.assertEqual((r["tool_uses"]["total"], r["tool_uses"]["errors"]), (1, 0))
        self.assertEqual(r["tool_uses"]["by_name"], {"terminal": 1})
        self.assertEqual(r["tool_uses"]["recent"],
                         [{"name": "terminal", "ok": True, "duration_ms": 1200, "input_preview": None}])
        self.assertEqual(r["tokens"]["total"], 15)
        self.assertEqual(status["last_log_lines"],
                         ["Looking in <repo>", "→ tool terminal", "← terminal ok 1.2s"])
        self.assertNotIn(self.tmp.name, json.dumps([r, status]))
        self.assertIn('"type": "result"', self.events(task_id))

    async def test_failure_reports_error(self):
        _, server = self.make()
        r = await self.finish(server, await self.start(server, "FAIL"))
        self.assertEqual((r["state"], r["exit_code"]), ("failed", 1))
        self.assertEqual(r["error"], "tests failed in <repo>")

    async def test_no_result_event_falls_back_to_streamed_text_and_stderr(self):
        _, server = self.make()
        r = await self.finish(server, await self.start(server, "NORESULT BADJSON"))
        self.assertEqual(r["state"], "failed")
        self.assertIn("Looking in <repo>", r["result_text"])
        self.assertIn("boom: something broke in <repo>", r["error"])
        notes = " ".join(r["notes"])
        self.assertIn("without a result event", notes)
        self.assertIn("weren't JSON", notes)

    async def test_long_result_is_cut_and_says_so(self):
        _, server = self.make(result_max_chars=1000)
        r = await self.finish(server, await self.start(server, "BIG"))
        self.assertTrue(r["result_truncated"])
        self.assertEqual(r["result_chars"], 60_008)
        self.assertLess(len(r["result_text"]), 1100)
        self.assertTrue(r["result_text"].startswith("START"))
        self.assertTrue(r["result_text"].endswith("END"))
        self.assertIn("characters cut", r["result_text"])
        self.assertIn("output truncated", " ".join(r["notes"]))

    async def test_tool_input_preview_is_opt_in_and_scrubbed(self):
        _, server = self.make(tool_input_preview_chars=200)
        r = await self.finish(server, await self.start(server, "SECRET"))
        preview = r["tool_uses"]["recent"][0]["input_preview"]
        self.assertIn("<repo>/secret.sh", preview)
        self.assertNotIn(self.tmp.name, preview)

    async def test_old_hermes_falls_back_to_plain(self):
        os.environ["FAKE_HERMES_OLD"] = "1"
        self.addCleanup(lambda: os.environ.pop("FAKE_HERMES_OLD"))
        backend, server = self.make()
        self.assertEqual(backend.output_format, "plain")
        task_id = await self.start(server, "hello")
        r = await self.finish(server, task_id)
        self.assertEqual((r["state"], r["output_format"], r["session_id"]),
                         ("succeeded", "plain", "sess-1234"))
        self.assertIn("plain answer in <repo>", r["result_text"])
        self.assertNotIn("--format", (self.tmp / "runs" / task_id / "run.log").read_text())

    async def test_format_in_command_is_not_added_twice(self):
        _, server = self.make(COMMAND + ["--format", "stream-json"], output_format="plain")
        task_id = await self.start(server, "hi")
        r = await self.finish(server, task_id)
        self.assertEqual(r["output_format"], "stream-json")
        self.assertEqual(self.argv(task_id).count("--format"), 1)


class ControlTests(Base):
    async def running(self, server, prompt):
        task_id = await self.start(server, prompt)
        self.wait_for(lambda: "tool_result" in self.events(task_id), "the task to get going")
        return task_id

    async def test_cancel(self):
        _, server = self.make()
        task_id = await self.running(server, "SLEEP")
        c = await self.data(server, "cancel_task", task_id=task_id)
        self.assertEqual(c["state"], "cancelled")
        r = await self.data(server, "task_result", task_id=task_id)
        self.assertEqual((r["state"], r["reason"], r["finished"]), ("cancelled", "cancelled", True))
        if POSIX:  # SIGINT lets Hermes write its result record
            self.assertEqual((r["exit_code"], r["result_text"]), (130, "stopped early"))
        again = await self.data(server, "cancel_task", task_id=task_id)
        self.assertIn("already finished", again["message"])

    @unittest.skipUnless(POSIX, "SIGINT")
    async def test_cancel_that_only_detaches_says_so(self):
        _, server = self.make()
        task_id = await self.running(server, "DETACH")
        c = await self.data(server, "cancel_task", task_id=task_id)
        self.assertEqual(c["state"], "cancelled")
        self.assertIn("detached", c["message"])
        self.assertIn("/stop", c["message"])
        r = await self.data(server, "task_result", task_id=task_id)
        self.assertEqual((r["state"], r["reason"], r["exit_code"]), ("cancelled", "detached", 130))
        notes = " ".join(r["notes"])
        self.assertIn("cancel_task", notes)
        self.assertIn("may still be working", notes)
        status = await self.data(server, "task_status", task_id=task_id)
        self.assertEqual(status["reason"], "detached")
        self.assertIn("/stop", status["last_log_lines"][-1])
        self.assertEqual(self.meta(task_id)["stopped_by"], "cancelled")

    @unittest.skipUnless(POSIX, "SIGINT")
    async def test_timeout_that_only_detaches_says_so(self):
        _, server = self.make(task_timeout_minutes=0.03)  # 1.8 s
        r = await self.finish(server, await self.start(server, "DETACH"))
        self.assertEqual((r["state"], r["reason"]), ("failed", "detached"))
        self.assertIn("the time limit", " ".join(r["notes"]))

    @unittest.skipUnless(POSIX, "signals and process groups")
    async def test_cancel_escalates_when_sigint_is_ignored(self):
        _, server = self.make(cancel_grace_seconds=0.3)
        task_id = await self.running(server, "HANG")
        await self.data(server, "cancel_task", task_id=task_id)
        self.assertEqual((self.meta(task_id)["state"], self.meta(task_id)["exit_code"]),
                         ("cancelled", -signal.SIGTERM))

    @unittest.skipUnless(POSIX, "signals and process groups")
    async def test_cancel_stops_child_processes(self):
        _, server = self.make(cancel_grace_seconds=0.3)
        task_id = await self.running(server, "CHILD")
        self.wait_for(lambda: "child_pid=" in self.stderr(task_id), "the child")
        pid = int(self.stderr(task_id).split("child_pid=")[1].split()[0])
        await self.data(server, "cancel_task", task_id=task_id)

        def gone():
            try:
                with open(f"/proc/{pid}/stat") as f:
                    return f.read().rsplit(")", 1)[1].split()[0] == "Z"
            except FileNotFoundError:
                return True

        self.wait_for(gone, "the child to die", 5)

    async def test_timeout(self):
        _, server = self.make(task_timeout_minutes=0.03)  # 1.8 s
        r = await self.finish(server, await self.start(server, "SLEEP"))
        self.assertEqual((r["state"], r["reason"]), ("failed", "timed_out"))

    async def test_concurrency_limit_refuses_then_frees(self):
        _, server = self.make()
        first = await self.running(server, "SLEEP")
        refused = await self.call(server, "start_task", repo="repo-a", prompt="second")
        self.assertTrue(refused.is_error)
        self.assertIn(first, refused.content[0].text)
        await self.data(server, "cancel_task", task_id=first)
        await self.finish(server, await self.start(server, "third"))

    async def test_daily_cap_survives_a_restart(self):
        _, server = self.make(daily_task_cap=1)
        await self.finish(server, await self.start(server, "one"))
        _, restarted = self.make(daily_task_cap=1)
        r = await self.call(restarted, "start_task", repo="repo-a", prompt="two")
        self.assertTrue(r.is_error)
        self.assertIn("daily limit", r.content[0].text)

    async def test_left_over_running_task_is_marked_failed_at_startup(self):
        task_id = "a" * 32
        run = self.tmp / "runs" / task_id
        run.mkdir(parents=True)
        (run / "meta.json").write_text(json.dumps(
            {"repo": "repo-a", "state": "running", "started_at": time.time()}))
        _, server = self.make()
        status = await self.data(server, "task_status", task_id=task_id)
        self.assertEqual((status["state"], status["reason"]), ("failed", "server_restarted"))
        self.assertIn("server restarted before the run finished", status["last_log_lines"])

    async def test_list_tasks_newest_first_with_limits(self):
        _, server = self.make()
        first = await self.start(server, "first " + str(self.repo))
        await self.finish(server, first)
        second = await self.start(server, "second FAIL")
        await self.finish(server, second)
        listed = await self.data(server, "list_tasks")
        self.assertEqual([t["task_id"] for t in listed["tasks"]], [second, first])
        self.assertEqual(listed["tasks"][1]["prompt_preview"], "first <repo>")
        datetime.fromisoformat(listed["tasks"][0]["started_at"])
        self.assertEqual(listed["limits"], {"running": 0, "max_concurrent": 1,
                                            "started_today": 2, "daily_cap": 20})
        failed = await self.data(server, "list_tasks", state="failed", limit=1)
        self.assertEqual([t["task_id"] for t in failed["tasks"]], [second])

    async def test_shutdown_stops_running_tasks(self):
        backend, server = self.make()
        task_id = await self.running(server, "SLEEP")
        backend.shutdown()
        self.assertEqual((self.meta(task_id)["state"], self.meta(task_id)["reason"]),
                         ("cancelled", "server_shutdown"))
        r = await self.call(server, "start_task", repo="repo-a", prompt="late")
        self.assertIn("shutting down", r.content[0].text)


class TargetTests(Base):
    async def test_profile_and_max_turns_reach_hermes(self):
        _, server = self.make(profiles=("research", "coder"), default_profile="coder", max_turns=7)
        chosen = await self.start(server, "x", profile="research")
        await self.finish(server, chosen)
        default = await self.start(server, "y")
        await self.finish(server, default)
        argv = self.argv(chosen)
        self.assertEqual((argv[argv.index("-p") + 1], argv[argv.index("--max-turns") + 1]),
                         ("research", "7"))
        self.assertEqual(self.argv(default)[-1], "coder")

    async def test_in_gets_the_target_folder(self):
        _, server = self.make(COMMAND + ["--in", "{repo_path}"])
        task_id = await self.start(server, "x", repo="kb")
        await self.finish(server, task_id)
        argv = self.argv(task_id)
        self.assertEqual(Path(argv[argv.index("--in") + 1]), self.kb)

    async def test_unknown_profile_is_refused(self):
        for profiles in ((), ("coder",)):
            _, server = self.make(profiles=profiles)
            r = await self.call(server, "start_task", repo="repo-a", prompt="x", profile="--yolo")
            self.assertTrue(r.is_error)
            self.assertIn("allowlist", r.content[0].text)

    async def test_workspace_runs_and_has_no_devlog(self):
        _, server = self.make()
        task_id = await self.start(server, "research", repo="kb")
        r = await self.finish(server, task_id)
        self.assertEqual(r["result_text"].replace("\\", "/"), "Done. Changed <workspace>/README.md")
        self.assertEqual((await self.data(server, "list_tasks"))["tasks"][0]["kind"], "workspace")
        devlog = await self.call(server, "read_devlog", repo="kb")
        self.assertIn("workspaces have no devlog", devlog.content[0].text)
        other = await self.call(server, "start_task", repo=str(self.kb), prompt="x")
        self.assertIn("allowlist", other.content[0].text)

    async def test_missing_binary_is_a_tool_error_without_paths(self):
        _, server = self.make([str(self.tmp / "no-hermes"), "{prompt_file}"])
        r = await self.call(server, "start_task", repo="repo-a", prompt="x")
        self.assertTrue(r.is_error)
        self.assertNotIn(self.tmp.name, r.content[0].text)


@unittest.skipUnless(POSIX, "uses SIGTERM")
class ServerProcessTests(Base):
    async def test_sigterm_on_the_real_server_stops_the_running_task(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        config = self.tmp / "config.toml"
        config.write_text(
            f'backend = "hermes-oneshot"\n[repos]\nrepo-a = "{self.repo}"\n'
            f'[hermes]\nruns_dir = "{self.tmp / "runs"}"\ncommand = {json.dumps(COMMAND)}\n'
            f'[server]\nport = {port}\n')
        proc = subprocess.Popen([sys.executable, "-m", "hermes_bridge.server"], cwd=ROOT,
                                env={**os.environ, "HERMES_BRIDGE_CONFIG": str(config)},
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))

        def listening():
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                return True
            except OSError:
                return False

        self.wait_for(listening, "the server")
        task_id = await self.start(f"http://127.0.0.1:{port}/mcp", "SLEEP")
        self.wait_for(lambda: "tool_result" in self.events(task_id), "the task")
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=20)
        self.assertEqual((self.meta(task_id)["state"], self.meta(task_id)["reason"]),
                         ("cancelled", "server_shutdown"))


if __name__ == "__main__":
    unittest.main()
