"""The optional append-only audit log: what it records, that it is off by default,
and that tampering shows."""

import asyncio
import json
import os
import signal
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from mcp import Client

from hermes_bridge import audit, auth
from hermes_bridge.audit import AuditLog, NullAudit, verify
from hermes_bridge.auth import BearerAuth
from hermes_bridge.config import Config, RunSettings, load_config
from hermes_bridge.hermes_oneshot import HermesOneshotBackend
from hermes_bridge.server import build_server

ROOT = Path(__file__).resolve().parent.parent
FAKE = str(ROOT / "tests" / "fake_hermes.py")
COMMAND = [sys.executable, FAKE, "chat", "--oneshot", "-Q", "--query-file", "{prompt_file}"]
POSIX = os.name == "posix"


def records(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


class LogTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.path = self.dir / "audit.jsonl"

    def test_chain_verifies_and_continues_after_a_restart(self):
        log = AuditLog(self.path)
        log.event("one", a=1)
        log.event("two", b="é")
        self.assertTrue(verify(self.path)[0])
        again = AuditLog(self.path)  # a restart
        again.event("three")
        ok, message = verify(self.path)
        self.assertTrue(ok, message)
        self.assertEqual([r["seq"] for r in records(self.path)], [1, 2, 3])
        self.assertEqual(records(self.path)[0]["prev"], "0" * 64)

    def test_timestamps_are_utc(self):
        AuditLog(self.path).event("x")
        self.assertTrue(records(self.path)[0]["ts"].endswith("+00:00"))

    def test_edit_removal_and_reorder_are_detected(self):
        log = AuditLog(self.path)
        for n in range(4):
            log.event("e", n=n)
        lines = self.path.read_text(encoding="utf-8").splitlines()

        def check(new_lines):
            self.path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            return verify(self.path)

        self.assertTrue(check(lines)[0])
        edited = lines[:1] + [lines[1].replace('"n":1', '"n":9')] + lines[2:]
        ok, message = check(edited)
        self.assertFalse(ok)
        self.assertIn("line 3", message)  # the line after the edited one no longer matches
        self.assertFalse(check(lines[:1] + lines[2:])[0])  # one removed
        self.assertFalse(check([lines[1], lines[0]] + lines[2:])[0])  # reordered
        self.assertFalse(check(lines + ["not json"])[0])

    def test_a_broken_last_line_stops_the_server_from_starting(self):
        AuditLog(self.path).event("x")
        with open(self.path, "ab") as f:
            f.write(b'{"ts":"half')  # a crash mid-write
        self.assertFalse(verify(self.path)[0])
        with self.assertRaises(ValueError):  # the chain can't continue from a broken line
            AuditLog(self.path)

    def test_missing_folder_is_refused(self):
        with self.assertRaises(ValueError):
            AuditLog(self.dir / "nope" / "audit.jsonl")

    def test_cli_verify(self):
        AuditLog(self.path).event("x")
        self.assertEqual(audit.main(["verify", str(self.path)]), 0)
        self.path.write_text("garbage\n")
        self.assertEqual(audit.main(["verify", str(self.path)]), 1)

    def test_null_audit_writes_nothing(self):
        NullAudit().event("x", a=1)
        self.assertEqual(list(self.dir.iterdir()), [])


class ConfigTests(unittest.TestCase):
    def write(self, text):
        d = Path(tempfile.mkdtemp()).resolve()
        (d / "repo-a").mkdir()
        path = d / "config.toml"
        path.write_text(f'[repos]\nrepo-a = "{(d / "repo-a").as_posix()}"\n{text}', encoding="utf-8")
        return d, path

    def test_off_by_default(self):
        _, path = self.write("")
        self.assertFalse(load_config(path).audit.enabled)

    def test_on_when_set_and_path_is_absolute(self):
        other = Path(tempfile.mkdtemp()).resolve()
        _, path = self.write(f'[audit]\nfile = "{other.as_posix()}/a.jsonl"\n')
        self.assertEqual(load_config(path).audit.file, str(other / "a.jsonl"))

    def test_inside_a_repo_or_the_runs_folder_is_refused(self):
        d, path = self.write("")
        for where in (d / "repo-a" / "audit.jsonl", d / "runs" / "audit.jsonl"):
            path.write_text(f'[repos]\nrepo-a = "{(d / "repo-a").as_posix()}"\n'
                            f'[hermes]\nruns_dir = "{(d / "runs").as_posix()}"\n'
                            f'[audit]\nfile = "{where.as_posix()}"\n', encoding="utf-8")
            with self.assertRaises(ValueError, msg=str(where)):
                load_config(path)

    def test_unknown_key_is_refused(self):
        _, path = self.write('[audit]\nfiel = "x"\n')
        with self.assertRaises(ValueError):
            load_config(path)


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.repo = self.tmp / "repo-a"
        self.repo.mkdir()
        (self.tmp / "audit").mkdir()
        self.path = self.tmp / "audit" / "audit.jsonl"
        self.backends = []

    def tearDown(self):
        for backend in self.backends:
            backend.shutdown()

    def make(self, **settings):
        run = replace(RunSettings(cancel_grace_seconds=5), **settings)
        log = AuditLog(self.path)
        backend = HermesOneshotBackend({"repo-a": str(self.repo)}, self.tmp / "runs", COMMAND,
                                       settings=run, audit=log)
        self.backends.append(backend)
        config = Config(repos={"repo-a": str(self.repo)}, run=run)
        return backend, build_server(config, backend, log)

    async def call(self, server, tool, **args):
        async with Client(server) as client:
            return await client.call_tool(tool, args)

    async def data(self, server, tool, **args):
        r = await self.call(server, tool, **args)
        self.assertFalse(r.is_error, r.content[0].text)
        return r.structured_content

    def wait_for(self, check, what, seconds=20):
        import time
        deadline = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), deadline, "timed out waiting for " + what)
            time.sleep(0.05)

    def events(self, name, **match):
        return [r for r in records(self.path) if r["event"] == name
                and all(r.get(k) == v for k, v in match.items())]

    async def finished(self, server, prompt):
        task_id = (await self.data(server, "start_task", repo="repo-a", prompt=prompt))["task_id"]
        self.wait_for(lambda: self.events("run_finished", task_id=task_id), "the run to finish")
        return task_id


class ToolCallTests(Base):
    async def test_off_by_default_creates_no_file(self):
        server = build_server(Config(repos={"repo-a": str(self.repo)}))
        await self.data(server, "list_tasks")
        self.assertFalse(self.path.exists())

    async def test_every_tool_call_is_recorded_with_arguments_and_status(self):
        _, server = self.make()
        task_id = await self.finished(server, "add a README")
        await self.data(server, "task_status", task_id=task_id)
        await self.data(server, "task_result", task_id=task_id)
        await self.data(server, "list_tasks", limit=3)
        await self.data(server, "cancel_task", task_id=task_id)
        started = self.events("tool_call", tool="start_task")[0]
        self.assertEqual(started["status"], "ok")
        self.assertEqual(started["arguments"], {"repo": "repo-a", "prompt": "add a README", "profile": None})
        self.assertEqual(started["task_id"], task_id)
        self.assertIsInstance(started["duration_ms"], int)
        self.assertIn("auth", started["caller"])
        for tool in ("task_status", "task_result", "cancel_task"):
            call = self.events("tool_call", tool=tool)[0]
            self.assertEqual((call["status"], call["task_id"], call["arguments"]),
                             ("ok", task_id, {"task_id": task_id}))
        self.assertEqual(self.events("tool_call", tool="list_tasks")[0]["arguments"], {"limit": 3, "state": None})
        self.assertTrue(verify(self.path)[0])

    async def test_refused_call_is_recorded_as_an_error(self):
        _, server = self.make()
        r = await self.call(server, "start_task", repo="someone/else", prompt="x")
        self.assertTrue(r.is_error)
        call = self.events("tool_call", tool="start_task")[0]
        self.assertEqual(call["status"], "error")
        self.assertIn("not on the allowlist", call["error"])
        self.assertEqual(call["arguments"]["repo"], "someone/else")
        self.assertEqual(self.events("run_started"), [])

    async def test_caller_has_no_credentials(self):
        _, server = self.make()
        await self.data(server, "list_tasks")
        caller = self.events("tool_call", tool="list_tasks")[0]["caller"]
        self.assertEqual(caller["auth"], "none")
        self.assertIn("client_host", caller)  # None here: the test client has no network address
        self.assertNotIn("authorization", json.dumps(caller).lower())


class RunLifecycleTests(Base):
    async def test_success_start_and_finish(self):
        _, server = self.make()
        task_id = await self.finished(server, "hello")
        started = self.events("run_started", task_id=task_id)[0]
        self.assertEqual((started["target"], started["kind"], started["output_format"]),
                         ("repo-a", "repo", "stream-json"))
        self.assertIn("--query-file", started["argv"])
        self.assertIsInstance(started["pid"], int)
        done = self.events("run_finished", task_id=task_id)[0]
        self.assertEqual((done["state"], done["reason"], done["exit_code"]), ("succeeded", None, 0))
        self.assertIn("duration_s", done)

    @unittest.skipUnless(POSIX, "SIGINT")
    async def test_cancel_records_request_and_outcome(self):
        _, server = self.make()
        task_id = (await self.data(server, "start_task", repo="repo-a", prompt="SLEEP"))["task_id"]
        self.wait_for(lambda: "tool_result" in (self.tmp / "runs" / task_id / "events.jsonl").read_text(),
                      "the task to get going")
        await self.data(server, "cancel_task", task_id=task_id)
        self.assertEqual(self.events("run_stop_requested", task_id=task_id)[0]["by"], "cancel")
        done = self.events("run_finished", task_id=task_id)[0]
        self.assertEqual((done["state"], done["reason"], done["exit_code"]), ("cancelled", "cancelled", 130))
        self.assertTrue(verify(self.path)[0])

    @unittest.skipUnless(POSIX, "SIGINT")
    async def test_detach_is_recorded(self):
        _, server = self.make()
        task_id = (await self.data(server, "start_task", repo="repo-a", prompt="DETACH"))["task_id"]
        self.wait_for(lambda: "tool_result" in (self.tmp / "runs" / task_id / "events.jsonl").read_text(),
                      "the task to get going")
        await self.data(server, "cancel_task", task_id=task_id)
        done = self.events("run_finished", task_id=task_id)[0]
        self.assertEqual((done["reason"], done["stopped_by"]), ("detached", "cancelled"))

    async def test_timeout_is_recorded(self):
        _, server = self.make(task_timeout_minutes=0.03)
        task_id = await self.finished(server, "SLEEP")
        self.assertEqual(self.events("run_stop_requested", task_id=task_id)[0]["by"], "timeout")
        self.assertEqual(self.events("run_finished", task_id=task_id)[0]["reason"], "timed_out")

    async def test_shutdown_is_recorded(self):
        backend, server = self.make()
        task_id = (await self.data(server, "start_task", repo="repo-a", prompt="SLEEP"))["task_id"]
        self.wait_for(lambda: "tool_result" in (self.tmp / "runs" / task_id / "events.jsonl").read_text(),
                      "the task to get going")
        backend.shutdown()
        self.assertEqual(self.events("run_stop_requested", task_id=task_id)[0]["by"], "shutdown")
        self.assertEqual(self.events("run_finished", task_id=task_id)[0]["state"], "cancelled")

    async def test_stale_run_found_at_startup_is_recorded(self):
        task_id = "b" * 32
        run = self.tmp / "runs" / task_id
        run.mkdir(parents=True)
        (run / "meta.json").write_text(json.dumps({"repo": "repo-a", "state": "running", "started_at": 1}))
        self.make()
        swept = self.events("run_swept", task_id=task_id)[0]
        self.assertEqual(swept["reason"], "server_restarted")


class AuthRejectionTests(unittest.TestCase):
    def test_rejection_is_recorded_without_the_header(self):
        path = Path(tempfile.mkdtemp()) / "audit.jsonl"
        log = AuditLog(path)

        async def inner(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})

        sent = []

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "client": ("192.0.2.1", 1),
                 "headers": [(b"authorization", b"Bearer very-secret-guess")]}
        asyncio.run(BearerAuth(inner, "t" * 40, log)(scope, None, send))
        self.assertEqual(sent[0]["status"], 401)
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("very-secret-guess", text)
        record = json.loads(text)
        self.assertEqual((record["event"], record["client_host"]), ("auth_rejected", "192.0.2.1"))
        self.assertEqual(record["left_out_since_last"], 0)

    def test_repeated_rejections_are_counted_not_each_written(self):
        path = Path(tempfile.mkdtemp()) / "audit.jsonl"
        log = AuditLog(path)

        async def inner(scope, receive, send):
            pass

        async def send(message):
            pass

        gate = BearerAuth(inner, "t" * 40, log)
        clock = [1000.0]

        def reject(host):
            scope = {"type": "http", "client": (host, 1), "headers": []}
            with mock.patch("hermes_bridge.auth.time.monotonic", return_value=clock[0]):
                asyncio.run(gate(scope, None, send))

        for _ in range(5):
            reject("192.0.2.1")      # first one written, four left out
        reject("192.0.2.2")          # another address gets its own line
        clock[0] += auth.AUDIT_REJECT_EVERY_SECONDS
        reject("192.0.2.1")          # next window: written with the count
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["client_host"], r["left_out_since_last"]) for r in records],
                         [("192.0.2.1", 0), ("192.0.2.2", 0), ("192.0.2.1", 4)])
        self.assertTrue(verify(path)[0])


class MissingNewlineTests(unittest.TestCase):
    def test_complete_last_line_without_newline_is_continued(self):
        path = Path(tempfile.mkdtemp()) / "audit.jsonl"
        AuditLog(path).event("one")
        path.write_bytes(path.read_bytes().rstrip(b"\n"))  # say, after a hand edit
        AuditLog(path).event("two")
        self.assertEqual(verify(path), (True, "ok: 2 records, chain intact, last seq 2"))


if __name__ == "__main__":
    unittest.main()
