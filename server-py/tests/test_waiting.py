"""Waiting for a task without polling: the helper, the HTTP endpoint, the tool and the script."""

import json
import os
import tempfile
import signal
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anyio

from hermes_bridge import waiting
from hermes_bridge.audit import AuditLog
from hermes_bridge.backend import TaskInfo
from hermes_bridge.config import AuthSettings, Config
from hermes_bridge.server import build_server, make_http_server
from hermes_bridge.waiting import wait_for_task

TASK = "0123456789abcdef0123456789abcdef"


class TimedBackend:
    """Tasks that finish by the clock: `finish_after` seconds after they were added."""

    def __init__(self):
        self.tasks: dict[str, tuple[TaskInfo, float | None, str]] = {}

    def add(self, task_id=TASK, finish_after=None, end_state="succeeded", state="running"):
        self.tasks[task_id] = (TaskInfo(task_id, "repo-a", "p", state=state),
                               None if finish_after is None else time.monotonic() + finish_after,
                               end_state)
        return task_id

    def get_task(self, task_id):
        if task_id not in self.tasks:
            return None
        task, at, end_state = self.tasks[task_id]
        if at is not None and time.monotonic() >= at and task.state not in ("succeeded", "failed", "cancelled"):
            task.state = end_state
            task.reason = "cancelled" if end_state == "cancelled" else None
        return task

    def cancel_task(self, task_id):
        task, _, _ = self.tasks[task_id]
        already = task.state in ("succeeded", "failed", "cancelled")
        if not already:
            task.state, task.reason = "cancelled", "cancelled"
        return task, already


def run_wait(backend, task_id, timeout_s, poll_s=0.2):
    return anyio.run(wait_for_task, backend, task_id, timeout_s, poll_s)


class HelperTests(unittest.TestCase):
    def setUp(self):
        waiting.reset()
        self.addCleanup(waiting.reset)

    def test_returns_early_when_the_task_finishes(self):  # (a)
        backend = TimedBackend()
        backend.add(finish_after=1.0)
        begin = time.monotonic()
        task, finished, waited = run_wait(backend, TASK, 30)
        self.assertTrue(finished)
        self.assertEqual(task.state, "succeeded")
        self.assertLess(time.monotonic() - begin, 3)
        self.assertGreaterEqual(waited, 0.9)

    def test_timeout_returns_unfinished(self):  # (b)
        backend = TimedBackend()
        backend.add()
        begin = time.monotonic()
        task, finished, waited = run_wait(backend, TASK, 1.5)
        elapsed = time.monotonic() - begin
        self.assertFalse(finished)
        self.assertEqual(task.state, "running")
        self.assertGreaterEqual(elapsed, 1.4)
        self.assertLess(elapsed, 2.5)
        self.assertAlmostEqual(waited, 1.5, delta=0.3)

    def test_already_final_task_returns_at_once(self):  # (c)
        backend = TimedBackend()
        backend.add(state="failed")
        begin = time.monotonic()
        task, finished, waited = run_wait(backend, TASK, 30)
        self.assertTrue(finished)
        self.assertEqual(task.state, "failed")
        self.assertLess(time.monotonic() - begin, 0.5)

    def test_unknown_task_is_none(self):
        task, finished, _ = run_wait(TimedBackend(), TASK, 30)
        self.assertIsNone(task)
        self.assertFalse(finished)

    def test_shutdown_releases_a_wait(self):  # (h), helper level
        backend = TimedBackend()
        backend.add()
        threading.Timer(0.5, waiting.begin_shutdown).start()
        begin = time.monotonic()
        task, finished, _ = run_wait(backend, TASK, 60, poll_s=30)
        self.assertFalse(finished)
        self.assertEqual(task.state, "running")
        self.assertLess(time.monotonic() - begin, 2)

    def test_slots_are_limited(self):
        slots = [waiting.wait_slot() for _ in range(waiting.MAX_OPEN_WAITS)]
        for s in slots:
            s.__enter__()
        try:
            with self.assertRaises(waiting.TooManyWaits):
                with waiting.wait_slot():
                    pass
        finally:
            for s in slots:
                s.__exit__(None, None, None)
        self.assertEqual(waiting.open_waits(), 0)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class LiveServer:
    """The real HTTP app (make_http_server) under uvicorn, in a thread of this process."""

    def __init__(self, test, backend, auth=None, audit=None):
        self.port = free_port()
        config = Config(repos={"repo-a": "/tmp/repo-a"}, port=self.port, shutdown_timeout=5,
                        **({"auth": auth} if auth else {}))
        self.http = make_http_server(build_server(config, backend, audit), config, audit)
        self.http.config.log_level = "warning"
        self.thread = threading.Thread(target=self.http.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.http.started:
            test.assertLess(time.monotonic(), deadline, "server did not start")
            time.sleep(0.05)
        test.addCleanup(self.stop)

    def stop(self):
        self.http.should_exit = True
        self.thread.join(10)

    def url(self, task_id=TASK, timeout=None):
        query = "" if timeout is None else f"?timeout={timeout}"
        return f"http://127.0.0.1:{self.port}/tasks/{task_id}/wait{query}"

    def get(self, task_id=TASK, timeout=None, method="GET", headers=None):
        request = urllib.request.Request(self.url(task_id, timeout), method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                return reply.status, json.loads(reply.read()), reply.headers.get("content-type")
        except urllib.error.HTTPError as err:
            body = err.read()
            return err.code, json.loads(body) if body else None, err.headers.get("content-type")


class HttpTests(unittest.TestCase):
    def setUp(self):
        waiting.reset()
        self.addCleanup(waiting.reset)
        self.backend = TimedBackend()

    def test_wait_answers_when_the_task_finishes(self):
        self.backend.add(finish_after=1.0)
        server = LiveServer(self, self.backend)
        begin = time.monotonic()
        code, body, kind = server.get(timeout=30)
        self.assertEqual(code, 200)
        self.assertEqual(kind, "application/json")
        self.assertEqual((body["task_id"], body["state"], body["finished"], body["reason"]),
                         (TASK, "succeeded", True, None))
        self.assertLess(time.monotonic() - begin, 3)
        self.assertGreater(body["waited_seconds"], 0.5)

    def test_timeout_answers_unfinished(self):
        self.backend.add()
        code, body, _ = LiveServer(self, self.backend).get(timeout=1)
        self.assertEqual((code, body["state"], body["finished"]), (200, "running", False))

    def test_bad_requests(self):  # (d)
        self.backend.add()
        server = LiveServer(self, self.backend)
        for task_id, timeout in (("not-a-task", 5), (TASK, 0), (TASK, 901), (TASK, "soon")):
            code, body, kind = server.get(task_id, timeout)
            self.assertEqual(code, 400, (task_id, timeout))
            self.assertIn("error", body)
            self.assertEqual(kind, "application/json")
        self.assertEqual(server.get("f" * 32, 5)[0], 404)
        code, body, _ = server.get(timeout=5, method="POST")
        self.assertEqual((code, body), (405, {"error": "use GET"}))

    def test_token_is_required_when_auth_is_on(self):  # (e)
        self.backend.add(state="succeeded")
        token = "w" * 40
        os.environ["HERMES_BRIDGE_WAIT_TEST_TOKEN"] = token
        self.addCleanup(lambda: os.environ.pop("HERMES_BRIDGE_WAIT_TEST_TOKEN"))
        server = LiveServer(self, self.backend, auth=AuthSettings(bearer_token_env="HERMES_BRIDGE_WAIT_TEST_TOKEN"))
        self.assertEqual(server.get(timeout=5)[0], 401)
        self.assertEqual(server.get(timeout=5, headers={"Authorization": "Bearer nope"})[0], 401)
        code, body, _ = server.get(timeout=5, headers={"Authorization": f"Bearer {token}"})
        self.assertEqual((code, body["state"]), (200, "succeeded"))

    def test_ninth_concurrent_wait_is_refused(self):  # (f)
        for n in range(waiting.MAX_OPEN_WAITS):
            self.backend.add(f"{n:032x}")
        self.backend.add()
        server = LiveServer(self, self.backend)
        with ThreadPoolExecutor(waiting.MAX_OPEN_WAITS) as pool:
            held = [pool.submit(server.get, f"{n:032x}", 4) for n in range(waiting.MAX_OPEN_WAITS)]
            deadline = time.monotonic() + 5
            while waiting.open_waits() < waiting.MAX_OPEN_WAITS:
                self.assertLess(time.monotonic(), deadline, "the waits did not open")
                time.sleep(0.05)
            code, body, _ = server.get(timeout=4)
            self.assertEqual(code, 429)
            self.assertIn("error", body)
            self.assertEqual([f.result()[0] for f in held], [200] * waiting.MAX_OPEN_WAITS)
        self.assertEqual(server.get(timeout=1)[0], 200)  # places free again

    def test_shutdown_releases_an_open_wait(self):  # (h)
        self.backend.add()
        server = LiveServer(self, self.backend)
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(server.get, TASK, 60)
            deadline = time.monotonic() + 5
            while waiting.open_waits() < 1:
                self.assertLess(time.monotonic(), deadline, "the wait did not open")
                time.sleep(0.05)
            begin = time.monotonic()
            server.http.handle_exit(signal.SIGINT, None)  # what Ctrl+C or SIGTERM calls
            code, body, _ = pending.result(timeout=10)
            self.assertLess(time.monotonic() - begin, 2)
        self.assertEqual((code, body["state"], body["finished"]), (200, "running", False))

    def test_each_request_is_audited_without_headers(self):
        self.backend.add(state="succeeded")
        path = Path(tempfile.mkdtemp()) / "audit.jsonl"
        server = LiveServer(self, self.backend, audit=AuditLog(path))
        server.get(timeout=5, headers={"Authorization": "Bearer not-checked-here"})
        server.get("bad", 5)
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        waits = [r for r in records if r["event"] == "http_wait"]
        self.assertEqual([(r["status"], r.get("state"), r.get("finished")) for r in waits],
                         [(200, "succeeded", True), (400, None, None)])
        self.assertEqual(waits[0]["client_host"], "127.0.0.1")
        self.assertIn("waited_seconds", waits[0])
        self.assertNotIn("not-checked-here", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
