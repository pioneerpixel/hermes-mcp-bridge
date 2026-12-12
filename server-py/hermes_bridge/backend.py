"""The seam between the MCP server and Hermes.

The server only talks to `HermesBackend`. Today that is `FakeHermesBackend`,
which keeps everything in memory. Later a real backend (HTTP call, CLI, queue,
whatever Hermes exposes) implements the same three methods, and nothing in
server.py has to change.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, Protocol

TaskState = Literal["queued", "running", "succeeded", "failed"]


@dataclass
class TaskInfo:
    task_id: str
    repo: str
    prompt: str
    state: TaskState = "queued"
    log: list[str] = field(default_factory=list)


class HermesBackend(Protocol):
    def start_task(self, repo: str, prompt: str) -> str:
        """Queue a task for Hermes and return its id straight away."""
        ...

    def get_task(self, task_id: str) -> TaskInfo | None:
        """Return the task, or None if the id is unknown."""
        ...

    def read_devlog(self, repo: str, since: date | None, until: date | None) -> list[tuple[date, str]]:
        """Return (day, entry) pairs for the repo, oldest first."""
        ...

    def devlog_exists(self, repo: str) -> bool:
        """True if the repo has a devlog at all, even an empty one."""
        ...

    def devlog_location(self, repo: str) -> str:
        """Where this backend looks for the repo's devlog, for messages."""
        ...


class FakeHermesBackend:
    """In-memory stand-in. Each status poll moves a task one step forward:
    queued -> running -> succeeded. A prompt containing "FAIL" ends in failed,
    so tests can exercise that path."""

    def __init__(self, devlog: dict[str, list[tuple[date, str]]] | None = None):
        self._tasks: dict[str, TaskInfo] = {}
        self._devlog = devlog or {}

    def start_task(self, repo: str, prompt: str) -> str:
        task_id = uuid.uuid4().hex
        self._tasks[task_id] = TaskInfo(task_id, repo, prompt, log=[f"queued for {repo}"])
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
                task.state = "failed"
                task.log.append("tests failed (fake)")
            else:
                task.state = "succeeded"
                task.log.append("done, devlog updated (fake)")
        return task

    def devlog_exists(self, repo: str) -> bool:
        return repo in self._devlog

    def devlog_location(self, repo: str) -> str:
        return "the fake backend's in-memory devlog (no files are read; set backend = \"hermes-oneshot\")"

    def read_devlog(self, repo: str, since: date | None, until: date | None) -> list[tuple[date, str]]:
        entries = sorted(self._devlog.get(repo, []))
        return [(d, text) for d, text in entries
                if (since is None or d >= since) and (until is None or d <= until)]
