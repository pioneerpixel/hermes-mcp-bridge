"""The seam between the MCP server and Hermes.

The server only talks to `HermesBackend`. `FakeHermesBackend` keeps everything in
memory; `HermesOneshotBackend` (hermes_oneshot.py) runs the real thing.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, Protocol

TaskState = Literal["queued", "running", "succeeded", "failed", "cancelled"]
FINISHED = ("succeeded", "failed", "cancelled")


class TaskRefused(ValueError):
    """start_task said no. The message is safe to show Claude."""


@dataclass
class TaskInfo:
    task_id: str
    repo: str  # the target: a repo or a workspace name
    prompt: str
    state: TaskState = "queued"
    log: list[str] = field(default_factory=list)
    reason: str | None = None  # cancelled, timed_out, server_restarted, server_shutdown, detached
    kind: str = "repo"  # "repo" or "workspace"
    profile: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    exit_code: int | None = None


@dataclass
class ResultInfo:
    task_id: str
    state: TaskState
    output_format: str  # "stream-json" or "plain"
    reason: str | None = None
    exit_code: int | None = None
    session_id: str | None = None
    result_text: str = ""
    result_truncated: bool = False
    result_chars: int = 0
    error: str | None = None
    tool_total: int = 0
    tool_errors: int = 0
    tools_by_name: dict[str, int] = field(default_factory=dict)
    recent_tools: list[dict] = field(default_factory=list)
    tokens: dict[str, int] | None = None
    duration_ms: int | None = None
    notes: list[str] = field(default_factory=list)


class HermesBackend(Protocol):
    def start_task(self, repo: str, prompt: str, profile: str | None = None) -> str:
        """Start a task for Hermes and return its id straight away. Raises TaskRefused."""
        ...

    def get_task(self, task_id: str) -> TaskInfo | None:
        """Return the task, or None if the id is unknown."""
        ...

    def get_result(self, task_id: str) -> ResultInfo | None:
        """Return the task's result so far, or None if the id is unknown."""
        ...

    def cancel_task(self, task_id: str) -> tuple[TaskInfo, bool] | None:
        """Stop a task. Returns (task, already_finished), or None if the id is unknown."""
        ...

    def list_tasks(self, limit: int, state: TaskState | None = None) -> list[TaskInfo]:
        """Recent tasks, newest first, with a short prompt preview in `prompt`."""
        ...

    def limits(self) -> dict[str, int | None]:
        """running, max_concurrent, started_today, daily_cap."""
        ...

    def shutdown(self) -> None:
        """Stop anything still running."""
        ...

    def read_devlog(self, repo: str, since: date | None, until: date | None) -> list[tuple[date, str]]:
        """Return (day, entry) pairs for the repo, oldest first."""
        ...

    def devlog_problem(self, repo: str) -> str | None:
        """None if the repo has a devlog (even an empty one). Otherwise one sentence
        saying why not, safe to show Claude: repo-relative names only, never an
        absolute path, user name or home folder."""
        ...


class FakeHermesBackend:
    """In-memory stand-in. Each status poll moves a task one step forward:
    queued -> running -> succeeded. A prompt containing "FAIL" ends in failed,
    so tests can exercise that path."""

    def __init__(self, devlog: dict[str, list[tuple[date, str]]] | None = None):
        self._tasks: dict[str, TaskInfo] = {}
        self._devlog = devlog or {}

    def start_task(self, repo: str, prompt: str, profile: str | None = None) -> str:
        task_id = uuid.uuid4().hex
        self._tasks[task_id] = TaskInfo(task_id, repo, prompt, log=[f"queued for {repo}"],
                                        profile=profile, started_at=time.time())
        return task_id

    def get_task(self, task_id: str) -> TaskInfo | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        if task.state == "queued":
            task.state = "running"
            task.log.append("hermes picked up the task")
        elif task.state == "running":
            if "FAIL" in task.prompt:
                task.state, task.exit_code = "failed", 1
                task.log.append("tests failed (fake)")
            else:
                task.state, task.exit_code = "succeeded", 0
                task.log.append("done, devlog updated (fake)")
            task.ended_at = time.time()
        return task

    def get_result(self, task_id: str) -> ResultInfo | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        text = f"(fake backend) {task.state}" if task.state in FINISHED else ""
        return ResultInfo(task_id, task.state, "plain", reason=task.reason,
                          exit_code=task.exit_code, result_text=text, result_chars=len(text),
                          notes=["The fake backend runs nothing."])

    def cancel_task(self, task_id: str) -> tuple[TaskInfo, bool] | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        if task.state in FINISHED:
            return task, True
        task.state, task.reason, task.ended_at = "cancelled", "cancelled", time.time()
        task.log.append("cancelled (fake)")
        return task, False

    def list_tasks(self, limit: int, state: TaskState | None = None) -> list[TaskInfo]:
        tasks = [t for t in reversed(self._tasks.values()) if state in (None, t.state)]
        return tasks[:limit]

    def limits(self) -> dict[str, int | None]:
        running = sum(t.state not in FINISHED for t in self._tasks.values())
        return {"running": running, "max_concurrent": None,
                "started_today": len(self._tasks), "daily_cap": None}

    def shutdown(self) -> None:
        pass

    def devlog_problem(self, repo: str) -> str | None:
        if repo in self._devlog:
            return None
        return ('The server is using the fake backend, which reads no files. Set '
                'backend = "hermes-oneshot" in its config to read the real devlog.')

    def read_devlog(self, repo: str, since: date | None, until: date | None) -> list[tuple[date, str]]:
        entries = sorted(self._devlog.get(repo, []))
        return [(d, text) for d, text in entries
                if (since is None or d >= since) and (until is None or d <= until)]
