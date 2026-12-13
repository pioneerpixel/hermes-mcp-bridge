"""The MCP server: three tools Claude can call to drive Hermes.

Claude only ever calls in. Hermes never calls Claude.

Run:  python3 -m hermes_bridge.server
"""

# No `from __future__ import annotations` here: the tools' type hints use repo_help,
# a local built from the allowlist, and the SDK can only read it if hints aren't strings.

import logging
import re
import sys
from datetime import date
from typing import Annotated, Literal

import uvicorn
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


class DevlogResult(BaseModel):
    status: Literal["ok", "missing", "empty", "none_in_range"] = Field(
        description="ok: entries returned. missing: no readable devlog file (message says why). empty: the file "
                    "has no dated entries. none_in_range: entries exist, but none in the dates asked.")
    message: str = Field(description="One line saying what happened and whether retrying can help.")
    entry_count: int = Field(description="How many entries are in text.")
    first_date: date | None = Field(description="Oldest dated entry in the whole devlog, if any.")
    last_date: date | None = Field(description="Newest dated entry in the whole devlog, if any.")
    text: str = Field(description="The entries as '## YYYY-MM-DD' sections, oldest first. Empty unless status is ok.")


def build_server(config: Config, backend: HermesBackend | None = None) -> MCPServer:
    """Build the server. Tests pass their own backend; main() uses the fake for now."""
    backend = backend or FakeHermesBackend()
    mcp = MCPServer(name="hermes-bridge", version="0.1.0", instructions=INSTRUCTIONS)
    repo_help = ("Repo name. Allowed: " + ", ".join(sorted(config.allowed_repos)) + "."
                 if config.allowed_repos else "Repo name from the server's allowlist.")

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
        repo: Annotated[str, Field(description=repo_help)],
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
            "in that range and ignores limit. Check `status`: if it is missing or empty, the repo "
            "has nothing to read and other dates won't help. If it is none_in_range, first_date "
            "and last_date show what range does have entries. To get the latest entries, call "
            "with no dates."
        ),
    )
    def read_devlog(
        repo: Annotated[str, Field(description=repo_help)],
        since: Annotated[date | None, Field(description="First day to include, YYYY-MM-DD.")] = None,
        until: Annotated[date | None, Field(description="Last day to include, YYYY-MM-DD.")] = None,
        limit: Annotated[int, Field(description="With no dates: how many of the most recent entries "
                                                "to return.", ge=1, le=MAX_DEVLOG_ENTRIES)] = DEFAULT_DEVLOG_ENTRIES,
    ) -> DevlogResult:
        repo = check_repo(repo)
        if since and until and since > until:
            raise ToolError("since is after until")

        def result(status, message, entries=(), everything=()):
            return DevlogResult(
                status=status, message=message, entry_count=len(entries),
                first_date=everything[0][0] if everything else None,
                last_date=everything[-1][0] if everything else None,
                text="\n\n".join(f"## {d.isoformat()}\n{t}" for d, t in entries))

        problem = backend.devlog_problem(repo)
        if problem:
            return result("missing", f"No devlog found for {repo}. {problem} "
                                     "Retrying with other dates won't help.")
        everything = backend.read_devlog(repo, None, None)  # oldest first
        if not everything:
            return result("empty", f"{repo}'s devlog has no dated entries yet. "
                                   "Retrying with other dates won't help.")
        if since is None and until is None:
            entries = everything[-limit:]
        else:
            entries = backend.read_devlog(repo, since, until)
            if not entries:
                return result("none_in_range",
                              f"{repo}'s devlog has entries from {everything[0][0]} to {everything[-1][0]}, "
                              "but none in the dates asked. Call with no dates for the latest entries.",
                              everything=everything)
        noun = "entry" if len(entries) == 1 else "entries"
        return result("ok", f"{len(entries)} {noun} from {repo}'s devlog.", entries, everything)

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


def make_http_server(server: MCPServer, config: Config) -> uvicorn.Server:
    """Wraps the MCP app in uvicorn with a bounded graceful shutdown.

    MCPServer.run("streamable-http") takes no shutdown option, and plain uvicorn
    waits for every open connection to close before it exits. A client that keeps
    a stream open (Claude Code, MCP Inspector) or a slow request would make Ctrl+C
    or systemctl stop hang. With timeout_graceful_shutdown, uvicorn stops accepting
    connections, waits up to config.shutdown_timeout seconds, then cancels what is
    left and runs the app's own shutdown (which closes the MCP sessions).
    """
    # Streamable HTTP: one endpoint (/mcp) that takes JSON-RPC over POST.
    app = server.streamable_http_app(host=config.host)
    return uvicorn.Server(
        uvicorn.Config(
            app,
            host=config.host,
            port=config.port,
            log_level=server.settings.log_level.lower(),
            timeout_graceful_shutdown=config.shutdown_timeout,
        )
    )


def setup_logging() -> None:
    """Sends the bridge's own messages (which may name full paths) to stderr only.
    Under systemd that is the journal. Tool results never carry them."""
    logger = logging.getLogger("hermes_bridge")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s:     hermes_bridge: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False


def check_devlogs(config: Config, backend: HermesBackend) -> list[str]:
    """Startup warnings, so a devlog the server can't see shows in its own log, not
    only as status "missing" in a client. The one-shot backend logs each repo's
    devlog (found or not, with the full path) itself when it starts."""
    if isinstance(backend, FakeHermesBackend) and config.repos:
        return ['backend = "fake": read_devlog reads no files and reports every repo as '
                'missing. Set backend = "hermes-oneshot" in config.toml to read devlogs.']
    return []


def main() -> None:
    setup_logging()
    config = load_config()
    backend = make_backend(config)
    for warning in check_devlogs(config, backend):
        logging.getLogger("hermes_bridge").warning(warning)
    server = build_server(config, backend)
    make_http_server(server, config).run()


if __name__ == "__main__":
    main()
