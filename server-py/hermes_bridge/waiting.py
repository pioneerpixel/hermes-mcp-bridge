"""Waiting for a task to finish without the client polling in a loop.

Used by the `wait_task` tool and the `GET /tasks/<task_id>/wait` endpoint. The server
checks the task itself every `poll_s` seconds (the backend call is cheap and runs in a
worker thread) and answers as soon as the task is final, or when the timeout passes.

At shutdown, `begin_shutdown()` releases every open wait at once with the task's current
state, so a waiting client gets an answer and the graceful-shutdown limit holds.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable

import anyio

from .backend import FINISHED, HermesBackend, TaskInfo

MAX_OPEN_WAITS = 8

# anyio.Event belongs to the event loop it was made in, so each wait makes its own and
# registers it here with its loop. begin_shutdown() may run in a signal handler or another
# thread, so it sets the plain flag and wakes each wait through its loop.
_stopping = threading.Event()
_lock = threading.Lock()
_wakers: dict[int, tuple[asyncio.AbstractEventLoop, anyio.Event]] = {}
_open = 0


class TooManyWaits(Exception):
    """More than MAX_OPEN_WAITS waits are open at once."""


def begin_shutdown() -> None:
    """Releases every open wait now, and makes new ones return at once."""
    _stopping.set()
    with _lock:
        wakers = list(_wakers.values())
    for loop, event in wakers:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:  # that loop is already closed: nothing left to wake
            pass


def reset() -> None:
    """For tests: forget an earlier shutdown."""
    _stopping.clear()


def open_waits() -> int:
    return _open


class wait_slot:
    """Holds one of the MAX_OPEN_WAITS places for the length of a wait."""

    def __enter__(self):
        global _open
        with _lock:
            if _open >= MAX_OPEN_WAITS:
                raise TooManyWaits(f"more than {MAX_OPEN_WAITS} waits are open; try again later")
            _open += 1
        return self

    def __exit__(self, *exc):
        global _open
        with _lock:
            _open -= 1
        return False


async def wait_for_task(backend: HermesBackend, task_id: str, timeout_s: float,
                        poll_s: float = 1.0,
                        on_poll: Callable[[TaskInfo, float], Awaitable[None]] | None = None,
                        ) -> tuple[TaskInfo | None, bool, float]:
    """Waits until the task is final or `timeout_s` passes.

    Returns (task, finished, waited_s). task is None for an unknown id. It returns at once
    if the task is already final, and early, with finished False, at server shutdown.
    `on_poll(task, waited_s)` runs after each check that finds the task still going; the
    tool uses it to send MCP progress notifications, which keep some clients' idle timers
    from expiring.
    """
    started = time.monotonic()
    wake = anyio.Event()
    key = id(wake)
    with _lock:
        _wakers[key] = (asyncio.get_running_loop(), wake)
    try:
        while True:
            task = await anyio.to_thread.run_sync(backend.get_task, task_id)
            waited = time.monotonic() - started
            if task is None:
                return None, False, waited
            if task.state in FINISHED:
                return task, True, waited
            left = timeout_s - waited
            if left <= 0 or _stopping.is_set():
                return task, False, waited
            if on_poll is not None:
                await on_poll(task, waited)
            with anyio.move_on_after(min(poll_s, left)):
                await wake.wait()  # set only by begin_shutdown()
    finally:
        with _lock:
            _wakers.pop(key, None)
