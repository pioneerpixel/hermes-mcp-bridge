"""The MCP server: three tools Claude can call to drive Hermes.

Claude only ever calls in. Hermes never calls Claude.

Run:  python3 -m hermes_bridge.server
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated

from pydantic import BaseModel, Field

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .backend import FakeHermesBackend, HermesBackend, TaskState
from .config import Config, load_config

MAX_PROMPT_CHARS = 8000
MAX_LOG_LINES = 20
DEFAULT_DEVLOG_ENTRIES = 20
MAX_DEVLOG_ENTRIES = 100
TASK_ID_RE = re.compile(r"^[0-9a-f]{32}$")

INSTRUCTIONS = (
    "Drives the user's own Hermes Agent. Use start_task to hand Hermes a coding job in an "
    "allowed repo, then poll task_status until the state is succeeded or failed. Use "
    "read_devlog to see what Hermes has recorded about a repo."
)


# Structured results. Claude sees these as JSON (structuredContent) and the SDK
# also publishes their JSON Schema as each tool's outputSchema.
class StartTaskResult(BaseModel):
    task_id: str = Field(description="Id to pass to task_status.")


class TaskStatusResult(BaseModel):
    task_id: str
    state: TaskState = Field(description="queued, running, succeeded or failed.")
    last_log_lines: list[str] = Field(description=f"Up to {MAX_LOG_LINES} most recent log lines, oldest first.")


def build_server(config: Config, backend: HermesBackend | None = None) -> MCPServer:
    """Build the server. Tests pass their own backend; main() uses the fake for now."""
    backend = backend or FakeHermesBackend()
    mcp = MCPServer(name="hermes-bridge", version="0.1.0", instructions=INSTRUCTIONS)

    def check_repo(repo: str) -> str:
        repo = repo.strip()
        if repo not in config.allowed_repos:
            allowed = ", ".join(sorted(config.allowed_repos)) or "(none configured)"
            raise ToolError(f"Repo {repo!r} is not on the allowlist. Allowed: {allowed}")
        return repo

    @mcp.tool(
        title="Start a Hermes task",
        description=(
            "Hand Hermes a coding task in one allowed repo. Returns a task_id at once; the work "
            "runs in the background, so poll task_status with that id. Describe the goal and any "
            "constraints in the prompt; Hermes works on its own until done."
        ),
    )
    def start_task(
        repo: Annotated[str, Field(description="Repo name from the server's allowlist, e.g. repo-a.")],
        prompt: Annotated[str, Field(description="What Hermes should do, in plain language.",
                                     min_length=1, max_length=MAX_PROMPT_CHARS)],
    ) -> StartTaskResult:
        repo = check_repo(repo)
        if not prompt.strip():
            raise ToolError("prompt is empty")
        try:
            return StartTaskResult(task_id=backend.start_task(repo, prompt.strip()))
        except (OSError, ValueError) as exc:  # e.g. repo path missing, hermes not installed
            raise ToolError(f"Could not start the task: {exc}") from exc

    @mcp.tool(
        title="Check a Hermes task",
        description=(
            "Get the state of a task started with start_task, plus its latest log lines. "
            "States: queued, running, succeeded, failed. Poll until succeeded or failed."
        ),
    )
    def task_status(
        task_id: Annotated[str, Field(description="The task_id that start_task returned.")],
    ) -> TaskStatusResult:
        task_id = task_id.strip().lower()
        if not TASK_ID_RE.fullmatch(task_id):
            raise ToolError("task_id should be 32 hex characters, as returned by start_task")
        task = backend.get_task(task_id)
        if task is None:
            raise ToolError(f"No task with id {task_id}")
        return TaskStatusResult(task_id=task.task_id, state=task.state,
                                last_log_lines=task.log[-MAX_LOG_LINES:])

    @mcp.tool(
        title="Read a repo's Hermes devlog",
        description=(
            "Read the devlog Hermes keeps for one allowed repo. With no dates, returns the most "
            f"recent `limit` dated entries (default {DEFAULT_DEVLOG_ENTRIES}, max {MAX_DEVLOG_ENTRIES}), "
            "oldest first. With since and/or until (inclusive, YYYY-MM-DD), returns every entry "
            "in that range and ignores limit."
        ),
    )
    def read_devlog(
        repo: Annotated[str, Field(description="Repo name from the server's allowlist, e.g. repo-a.")],
        since: Annotated[date | None, Field(description="First day to include, YYYY-MM-DD.")] = None,
        until: Annotated[date | None, Field(description="Last day to include, YYYY-MM-DD.")] = None,
        limit: Annotated[int, Field(description="With no dates: how many of the most recent entries "
                                                "to return.", ge=1, le=MAX_DEVLOG_ENTRIES)] = DEFAULT_DEVLOG_ENTRIES,
    ) -> str:
        repo = check_repo(repo)
        if since and until and since > until:
            raise ToolError("since is after until")
        if since is None and until is None:
            entries = backend.read_devlog(repo, None, None)[-limit:]  # oldest first, so keep the tail
            if not entries:
                return f"No devlog entries for {repo} yet."
        else:
            entries = backend.read_devlog(repo, since, until)
            if not entries:
                return f"No devlog entries for {repo} in that range."
        return "\n\n".join(f"## {d.isoformat()}\n{text}" for d, text in entries)

    return mcp


def make_backend(config: Config) -> HermesBackend:
    """Picks the backend named in config. This is the one place it gets chosen;
    build_server() just takes whatever it's given."""
    if config.backend == "hermes-oneshot":
        from .hermes_oneshot import HermesOneshotBackend
        h = config.hermes
        return HermesOneshotBackend(repos=config.repos, runs_dir=h.get("runs_dir", "runs"),
                                    command=h.get("command"), devlog_file=h.get("devlog_file", "DEVLOG.md"))
    return FakeHermesBackend()


def main() -> None:
    config = load_config()
    server = build_server(config, make_backend(config))
    # Streamable HTTP: one endpoint (/mcp) that takes JSON-RPC over POST.
    server.run("streamable-http", host=config.host, port=config.port)


if __name__ == "__main__":
    main()
