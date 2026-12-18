"""Waiting for a task without polling: the helper, the HTTP endpoint, the tool and the script."""

import threading
import time
import unittest

import anyio

from hermes_bridge import waiting
from hermes_bridge.backend import TaskInfo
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


if __name__ == "__main__":
    unittest.main()
