"""Real backend: runs Hermes once per task, in one-shot mode, as a subprocess.

Each task gets a run folder:  <runs_dir>/<task_id>/
    prompt.txt    the prompt, passed to Hermes as a file (no shell escaping)
    events.jsonl  stream-json mode: Hermes' stdout, one JSON event per line
    stderr.log    stream-json mode: Hermes' stderr
    run.log       plain mode: stdout and stderr together
    meta.json     target, pid, state, reason, exit code, start and end times

The command is a template from config, because Hermes' flags changed around
v0.21. Check `hermes chat --help` on your version. Placeholders, replaced in
each argument: {prompt_file}, {repo_path}, {task_id}. No shell is involved:
the list goes straight to the OS as argv. The bridge adds --format stream-json,
--max-turns and -p itself, from config.

Each running task has a supervisor thread that records the outcome and enforces
the time limit, whether or not anyone is polling.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from datetime import date
from pathlib import Path

from . import guards, stream_json
from .audit import NullAudit
from .backend import FINISHED, ResultInfo, TaskInfo, TaskRefused, TaskState
from .config import RunSettings, expand_path

# Full paths go only to this logger (the server's stderr / journal), never into
# tool results, which Claude sees.
logger = logging.getLogger("hermes_bridge")

# --in names the folder to Hermes itself. Hermes may run the turn in its gateway, where
# the working folder of the process the bridge starts may not carry over.
DEFAULT_COMMAND = ["hermes", "chat", "--oneshot", "-Q", "--in", "{repo_path}",
                   "--query-file", "{prompt_file}"]
LOG_TAIL_BYTES = 16_000
DEVLOG_HEADING = re.compile(r"^#+\s*(\d{4}-\d{2}-\d{2})\b.*$", re.MULTILINE)
PREVIEW_CHARS = 100
DETECT_TIMEOUT = 60  # Hermes can take several seconds just to print help
TERM_WAIT = 5  # after SIGTERM, before SIGKILL
RESTART_NOTE = "server restarted before the run finished"
# The --source values the Hermes gateway accepts (v1.0.0); any other fails at startup.
GATEWAY_SOURCES = ("acp", "cli", "gui", "oneshot", "tool", "tui")
# `hermes chat` runs each turn in the Hermes gateway. On Ctrl-C (SIGINT) the client doesn't
# stop the turn: it prints this on stderr, exits 130 and leaves the turn running. Only
# /stop in that Hermes session (session.interrupt) stops it.
DETACH_MARKER = "accepted work continues at the gateway"
STOP_SOURCE = {"cancelled": "cancel", "timed_out": "timeout", "server_shutdown": "shutdown"}
STOPPED_BY = {"cancelled": "cancel_task", "timed_out": "the time limit",
              "server_shutdown": "the bridge shutting down"}
DETACH_NOTE = ("Hermes detached instead of stopping: {by} ended the Hermes process the bridge "
               "started, but the turn runs in the Hermes gateway and may still be working and "
               "changing files. To stop it, send /stop to that Hermes session (session_id in "
               "task_result).")


def child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in guards.BANNED_ENV}


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stop_group(proc: subprocess.Popen, steps: list[tuple[str, float]]) -> None:
    """Signals Hermes and everything it started, getting firmer until it is gone.
    steps is [(signal name, seconds to wait)]; SIGKILL always comes last."""
    if os.name != "posix":  # development only
        proc.terminate()
        try:
            proc.wait(TERM_WAIT)
        except subprocess.TimeoutExpired:
            proc.kill()
        return
    for name, wait in [*steps, ("SIGKILL", TERM_WAIT)]:
        try:
            os.killpg(proc.pid, getattr(signal, name))  # pid == group id (new session)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + wait
        while True:
            proc.poll()  # reaps the leader, so it stops counting as alive
            if not _group_alive(proc.pid):
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)


class _Run:
    """A task whose process this server started and hasn't recorded as finished."""

    def __init__(self, proc: subprocess.Popen, path: Path):
        self.proc = proc
        self.path = path
        self.stop_reason: str | None = None
        self.stopper: threading.Thread | None = None
        self.done = threading.Event()


class HermesOneshotBackend:
    def __init__(self, repos: dict[str, str], runs_dir: str | Path,
                 command: list[str] | None = None, devlog_file: str = "DEVLOG.md", *,
                 workspaces: dict[str, str] | None = None, settings: RunSettings | None = None,
                 audit=None):
        self._audit = audit or NullAudit()
        rel = Path(devlog_file)
        if not devlog_file or rel.is_absolute() or ".." in rel.parts:
            raise ValueError("devlog_file must be a path inside the repo, like DEVLOG.md")
        self._settings = settings or RunSettings()
        self._command = list(command or DEFAULT_COMMAND)
        source = self._option("--source")
        if source is not None and source not in GATEWAY_SOURCES:
            logger.warning("--source %s: the Hermes gateway accepts only %s and rejects other "
                           "tags, so every task would fail; use --source tool",
                           source, ", ".join(GATEWAY_SOURCES))
        if not any("{repo_path}" in arg for arg in self._command):
            logger.warning('command has no {repo_path}: add "--in", "{repo_path}" so Hermes '
                           "works in the target folder even when its gateway runs the turn")
        guards.enforce(self._command, dict(os.environ), self._settings.profiles)
        if self._settings.max_turns and any(a.split("=")[0] == "--max-turns" for a in self._command):
            raise ValueError("set max_turns in [hermes] or --max-turns in command, not both")
        self._repos = {name: Path(expand_path(path)) for name, path in repos.items()}
        self._workspaces = {name: Path(expand_path(path)) for name, path in (workspaces or {}).items()}
        # Absolute, because Hermes runs with the repo as its working folder: a relative
        # {prompt_file} would point inside the repo and Hermes couldn't open it.
        self._runs = Path(expand_path(str(runs_dir))).resolve()
        self._runs.mkdir(parents=True, exist_ok=True)
        self._devlog_file = rel
        self._lock = threading.RLock()
        self._active: dict[str, _Run] = {}
        self._closing = False
        self._picked: tuple[str, bool] | None = None
        self._sweep()
        for name in self._repos:
            path, problem = self._locate_devlog(name)
            if path:
                logger.info("repo %s: devlog at %s", name, path)
            # A miss is already logged with the full path by _locate_devlog.
        for name, path in self._workspaces.items():
            if not path.is_dir():
                logger.warning("workspace %s: folder not found: %s", name, path)

    # --- startup -----------------------------------------------------------

    def _option(self, name: str) -> str | None:
        """The value given for a flag in the command, as `--flag value` or `--flag=value`."""
        for i, arg in enumerate(self._command):
            if arg == name and i + 1 < len(self._command):
                return self._command[i + 1]
            if arg.startswith(name + "="):
                return arg.partition("=")[2]
        return None

    @property
    def output_format(self) -> str:
        """Decided once, on first use (main() asks at startup)."""
        with self._lock:
            if self._picked is None:
                mode, add, how = self._pick_output_format()
                logger.info("output: %s (%s)", mode, how)
                self._picked = (mode, add)
            return self._picked[0]

    def _pick_output_format(self) -> tuple[str, bool, str]:
        """Returns (mode, whether to add --format, how it was decided)."""
        for i, arg in enumerate(self._command):
            if arg == "--format" or arg.startswith("--format="):
                value = arg.partition("=")[2] if "=" in arg else "".join(self._command[i + 1:i + 2])
                mode = "stream-json" if value == "stream-json" else "plain"
                return mode, False, "--format is already in command"
        wanted = self._settings.output_format
        if wanted != "auto":
            return wanted, wanted == "stream-json", "set in config"
        if "chat" not in self._command:
            return "plain", False, "command has no `chat`, so nothing to detect"
        probe = self._command[:self._command.index("chat") + 1] + ["--help"]
        try:
            done = subprocess.run(probe, capture_output=True, stdin=subprocess.DEVNULL, cwd=self._runs,
                                  env=child_env(), timeout=DETECT_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("couldn't run `chat --help` to detect stream-json: %s", exc)
            return "plain", False, "detection failed"
        if done.returncode == 0 and b"stream-json" in done.stdout + done.stderr:
            return "stream-json", True, "detected"
        return "plain", False, "`chat --help` doesn't mention stream-json"

    def _sweep(self) -> None:
        """Marks runs left as running by an earlier server, whose outcome is unknown."""
        for task_id, meta in list(self._metas()):
            if meta.get("state") == "running":
                meta.update(state="failed", reason="server_restarted", note=RESTART_NOTE,
                            ended_at=time.time())
                self._write_meta(self._runs / task_id, meta)
                self._audit.event("run_swept", task_id=task_id, target=meta.get("repo"),
                                  state="failed", reason="server_restarted")

    # --- tasks -------------------------------------------------------------

    def start_task(self, repo: str, prompt: str, profile: str | None = None) -> str:
        s = self._settings
        kind = "workspace" if repo in self._workspaces else "repo"
        target = self._workspaces[repo] if kind == "workspace" else self._repos[repo]
        profile = profile or s.default_profile or None
        if profile and profile not in s.profiles:
            allowed = ", ".join(s.profiles) or "(none configured)"
            raise TaskRefused(f"Profile {profile!r} is not on the allowlist. Allowed: {allowed}")
        if not target.is_dir():
            logger.warning("%s %s: folder not found: %s", kind, repo, target)
            raise TaskRefused(f"the folder configured for {repo} doesn't exist on the server "
                              "(the server log has the path it checked)")
        # The lock makes "check the limits, then start" one step.
        with self._lock:
            if self._closing:
                raise TaskRefused("the server is shutting down")
            self._reap_all()
            if len(self._active) >= s.max_concurrent_tasks:
                raise TaskRefused(
                    f"{len(self._active)} task(s) already running (limit {s.max_concurrent_tasks}): "
                    f"{', '.join(self._active)}. Wait for it, or stop it with cancel_task.")
            if self._started_today() >= s.daily_task_cap:
                raise TaskRefused(f"the daily limit of {s.daily_task_cap} tasks is used up; "
                                  "it resets at midnight on the server")
            return self._spawn(repo, kind, target, prompt, profile)

    def _spawn(self, name: str, kind: str, target: Path, prompt: str, profile: str | None) -> str:
        task_id = uuid.uuid4().hex
        run = self._runs / task_id
        run.mkdir()
        prompt_file = run / "prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")

        subs = {"{prompt_file}": str(prompt_file), "{repo_path}": str(target), "{task_id}": task_id}
        argv = [self._fill(arg, subs) for arg in self._command]
        mode = self.output_format
        if self._picked[1]:
            argv += ["--format", "stream-json"]
        if self._settings.max_turns:
            argv += ["--max-turns", str(self._settings.max_turns)]
        if profile:
            argv += ["-p", profile]
        streaming = mode == "stream-json"
        try:
            with open(run / ("events.jsonl" if streaming else "run.log"), "wb") as out, \
                    open(run / "stderr.log" if streaming else os.devnull, "wb") as err:
                proc = subprocess.Popen(argv, cwd=target, stdin=subprocess.DEVNULL, stdout=out,
                                        stderr=err if streaming else subprocess.STDOUT,
                                        env=child_env(), start_new_session=os.name == "posix")
        except OSError as exc:
            shutil.rmtree(run, ignore_errors=True)
            logger.warning("could not start Hermes: %s", exc)
            # str(exc) would name the path of the program that failed to start.
            raise TaskRefused(f"Hermes couldn't be run ({exc.strerror}); "
                              "the server log has the details") from exc
        self._write_meta(run, {"task_id": task_id, "repo": name, "kind": kind, "profile": profile,
                               "output_format": self.output_format, "argv": argv, "pid": proc.pid,
                               "state": "running", "reason": None, "exit_code": None,
                               "started_at": time.time()})
        self._audit.event("run_started", task_id=task_id, target=name, kind=kind, profile=profile,
                          argv=argv, pid=proc.pid, output_format=mode)
        active = self._active[task_id] = _Run(proc, run)
        threading.Thread(target=self._supervise, args=(task_id, active), daemon=True,
                         name=f"supervise-{task_id[:8]}").start()
        return task_id

    def _supervise(self, task_id: str, run: _Run) -> None:
        try:
            run.proc.wait(timeout=self._settings.task_timeout_minutes * 60)
        except subprocess.TimeoutExpired:
            logger.warning("task %s hit the time limit; stopping it", task_id)
            self._stop(run, "timed_out")
            run.proc.wait()
        with self._lock:
            self._reap(task_id)

    def _reap(self, task_id: str) -> None:
        """Records the outcome of a finished process. Call with the lock held."""
        run = self._active.get(task_id)
        if run is None or (code := run.proc.poll()) is None:
            return
        reason = run.stop_reason
        if reason is None and self._closing and code != 0:
            reason = "server_shutdown"  # systemd signals Hermes along with the server
        if reason in ("cancelled", "server_shutdown"):
            state = "cancelled"
        elif reason == "timed_out":
            state = "failed"
        else:
            state = "succeeded" if code == 0 else "failed"
        meta = self._read_meta(task_id) or {}
        meta.pop("note", None)
        if reason in STOPPED_BY and self._detached(run.path):
            meta.update(stopped_by=reason, note=DETACH_NOTE.format(by=STOPPED_BY[reason]))
            logger.warning("task %s: Hermes detached; the turn may still run in the gateway", task_id)
            reason = "detached"
        meta.update(state=state, reason=reason, exit_code=code, ended_at=time.time())
        self._write_meta(run.path, meta)
        self._audit.event("run_finished", task_id=task_id, target=meta.get("repo"), state=state,
                          reason=reason, exit_code=code, stopped_by=meta.get("stopped_by"),
                          duration_s=round(meta["ended_at"] - meta.get("started_at", meta["ended_at"]), 1))
        del self._active[task_id]
        run.done.set()

    def _detached(self, run: Path) -> bool:
        return any(DETACH_MARKER in line
                   for name in ("stderr.log", "run.log") if (run / name).exists()
                   for line in self._tail(run / name))

    def _reap_all(self) -> None:
        for task_id in list(self._active):
            self._reap(task_id)

    def _stop(self, run: _Run, reason: str, steps: list[tuple[str, float]] | None = None) -> threading.Thread:
        """Starts stopping a run (once) and returns the thread doing it."""
        with self._lock:
            if run.stopper is None:
                if run.proc.poll() is None:  # already over: keep its own outcome
                    run.stop_reason = reason
                self._audit.event("run_stop_requested", task_id=run.path.name,
                                  by=STOP_SOURCE.get(reason, reason), already_exited=run.proc.poll() is not None)
                # SIGINT first: Hermes treats it as Ctrl-C and still writes a result record.
                steps = steps or [("SIGINT", self._settings.cancel_grace_seconds), ("SIGTERM", TERM_WAIT)]
                run.stopper = threading.Thread(target=stop_group, args=(run.proc, steps), daemon=True)
                run.stopper.start()
            return run.stopper

    def cancel_task(self, task_id: str) -> tuple[TaskInfo, bool] | None:
        with self._lock:
            self._reap(task_id)
            run = self._active.get(task_id)
        if run is None:
            task = self.get_task(task_id)
            return None if task is None else (task, True)
        self._stop(run, "cancelled").join()
        run.done.wait(TERM_WAIT)
        task = self.get_task(task_id)
        return None if task is None else (task, False)

    def begin_shutdown(self) -> None:
        """Safe to call from a signal handler."""
        self._closing = True

    def shutdown(self) -> None:
        """Stops running tasks. They are in their own process group, so Ctrl+C on the
        server doesn't reach them by itself."""
        self.begin_shutdown()
        with self._lock:
            runs = list(self._active.values())
        stoppers = [self._stop(run, "server_shutdown", [("SIGTERM", TERM_WAIT)]) for run in runs]
        for thread in stoppers:
            thread.join()
        for run in runs:
            run.done.wait(TERM_WAIT)

    def get_task(self, task_id: str) -> TaskInfo | None:
        with self._lock:
            self._reap(task_id)
            meta = self._read_meta(task_id)
        if meta is None:
            return None
        task = self._info(task_id, meta)
        run = self._runs / task_id
        if meta.get("output_format") == "stream-json":
            summary = self._events(run, meta, self._settings.result_max_chars)
            task.log = list(summary.progress) or self._scrubbed_tail(run / "stderr.log", meta)
        else:
            task.log = self._scrubbed_tail(run / "run.log", meta)
        if meta.get("note"):
            task.log.append(meta["note"])
        return task

    def get_result(self, task_id: str) -> ResultInfo | None:
        with self._lock:
            self._reap(task_id)
            meta = self._read_meta(task_id)
        if meta is None:
            return None
        result = ResultInfo(task_id, meta["state"], meta.get("output_format", "plain"),
                            reason=meta.get("reason"), exit_code=meta.get("exit_code"))
        if meta.get("note"):
            result.notes.append(meta["note"])
        if result.output_format == "stream-json":
            self._stream_result(result, self._runs / task_id, meta)
        else:
            self._plain_result(result, self._runs / task_id, meta)
        if result.result_truncated:
            result.notes.append(f"output truncated: {result.result_chars} characters cut to "
                                f"about {self._settings.result_max_chars}")
        return result

    def _stream_result(self, result: ResultInfo, run: Path, meta: dict) -> None:
        limit = self._settings.result_max_chars
        summary = self._events(run, meta, limit)
        record = summary.result or {}
        scrub = lambda t: self._scrub(t, meta["repo"])
        if isinstance(record.get("text"), str):
            text = scrub(record["text"])
            result.result_chars = len(text)
            result.result_text, result.result_truncated = stream_json.clip(text, limit)
        else:
            result.result_text, result.result_truncated = summary.text.value(limit, scrub)
            result.result_chars = summary.text.total
            if result.state in FINISHED:
                result.notes.append("Hermes exited without a result event; the text is the "
                                    "streamed reply so far.")
        result.session_id = summary.session_id or stream_json.stderr_session_id(
            self._tail(run / "stderr.log"))
        if record.get("error"):
            result.error = stream_json.clip(scrub(str(record["error"])), 2000)[0]
        elif result.state == "failed":
            result.error = "\n".join(self._scrubbed_tail(run / "stderr.log", meta)[-10:])[-2000:] or None
        result.tool_total, result.tool_errors = summary.tool_total, summary.tool_errors
        result.tools_by_name = dict(summary.tools_by_name)
        result.recent_tools = list(summary.recent_tools)
        tokens = record.get("tokens")
        if isinstance(tokens, dict):
            result.tokens = {str(k): v for k, v in tokens.items()
                             if isinstance(v, int) and not isinstance(v, bool)} or None
        duration = record.get("duration_ms")
        if isinstance(duration, (int, float)):
            result.duration_ms = int(duration)
        if summary.bad_lines:
            result.notes.append(f"{summary.bad_lines} line(s) of output weren't JSON and were skipped.")
        if summary.long_lines:
            result.notes.append(f"{summary.long_lines} over-long line(s) of output were skipped.")

    def _plain_result(self, result: ResultInfo, run: Path, meta: dict) -> None:
        limit = self._settings.result_max_chars
        log = run / "run.log"
        if not log.exists():
            return
        window = 4 * limit + 4096
        size = log.stat().st_size
        text = self._scrub("\n".join(self._tail(log, window)), meta["repo"])
        whole = size <= window
        result.result_chars = len(text) if whole else size  # bytes, when too big to read whole
        result.result_truncated = not whole or len(text) > limit
        if result.result_truncated:
            text = f"[... earlier output cut ...]\n{text[-limit:]}"
        result.result_text = text
        result.session_id = stream_json.stderr_session_id(self._tail(log))
        result.notes.append("Plain output mode: the text is Hermes' raw output, and there is "
                            "no tool summary.")

    def list_tasks(self, limit: int, state: TaskState | None = None) -> list[TaskInfo]:
        with self._lock:
            self._reap_all()
        metas = sorted(self._metas(), key=lambda m: m[1].get("started_at", 0), reverse=True)
        tasks = []
        for task_id, meta in metas:
            if state not in (None, meta.get("state")):
                continue
            task = self._info(task_id, meta)
            try:
                with open(self._runs / task_id / "prompt.txt", encoding="utf-8", errors="replace") as f:
                    preview = " ".join(self._scrub(f.read(2000), meta["repo"]).split())
            except OSError:
                preview = ""
            task.prompt = preview if len(preview) <= PREVIEW_CHARS else preview[:PREVIEW_CHARS] + "..."
            tasks.append(task)
            if len(tasks) >= limit:
                break
        return tasks

    def limits(self) -> dict[str, int | None]:
        with self._lock:
            self._reap_all()
            return {"running": len(self._active), "max_concurrent": self._settings.max_concurrent_tasks,
                    "started_today": self._started_today(), "daily_cap": self._settings.daily_task_cap}

    def _started_today(self) -> int:
        today = date.today()
        return sum(date.fromtimestamp(meta.get("started_at", 0)) == today for _, meta in self._metas())

    # --- devlog ------------------------------------------------------------

    def devlog_problem(self, repo: str) -> str | None:
        return self._locate_devlog(repo)[1]

    def read_devlog(self, repo: str, since: date | None, until: date | None) -> list[tuple[date, str]]:
        """Reads the repo's devlog and splits it on dated headings like '## 2026-12-12'.
        Adjust once the real devlog format is confirmed."""
        path, _ = self._locate_devlog(repo)
        if path is None:
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
        heads = list(DEVLOG_HEADING.finditer(text))
        entries = []
        for i, m in enumerate(heads):
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            day = date.fromisoformat(m.group(1))
            if (since is None or day >= since) and (until is None or day <= until):
                entries.append((day, text[m.end():end].strip()))
        return sorted(entries)

    # --- helpers -----------------------------------------------------------

    def _locate_devlog(self, repo: str) -> tuple[Path | None, str | None]:
        """Finds the devlog: devlog_file exactly, else one file whose name matches it
        in any case, in the same folder. Returns (path, None) or (None, reason).
        The reason is shown to Claude, so it names only repo-relative things; the
        full path goes to the server log."""
        root = self._repos[repo]
        rel = self._devlog_file
        where = "the repo root" if rel.parent == Path(".") else f"{rel.parent.as_posix()}/ in the repo"
        looked = f"Looked for {rel.name} (any case) at {where}"

        def miss(reason: str, detail: str):
            logger.warning("repo %s: devlog %s (checked %s)", repo, detail, root / rel)
            return None, reason

        try:
            if not root.is_dir():
                return miss("The folder configured for this repo doesn't exist on the server, "
                            "or isn't a folder.", "repo folder not found")
            folder = root / rel.parent
            exact = root / rel
            if exact.is_file():
                found = exact
            else:
                if not folder.is_dir():
                    return miss(f"{looked} and found nothing.", "folder not found")
                matches = sorted(e.name for e in os.scandir(folder)
                                 if e.name.lower() == rel.name.lower() and e.is_file())
                if not matches:
                    return miss(f"{looked} and found nothing.", "not found")
                if len(matches) > 1:
                    return miss(f"{looked} and found several: {', '.join(matches)}. "
                                "Set devlog_file in the server config to the one to use.",
                                "ambiguous: " + ", ".join(matches))
                found = folder / matches[0]
            real, root_real = found.resolve(), root.resolve()
            if not real.is_relative_to(root_real):
                return miss("The devlog is a link that points outside the repo, so the server "
                            "won't read it.", f"link leaves the repo (points to {real})")
            if not os.access(real, os.R_OK):
                return miss("The devlog exists but the server can't read it (file permissions).",
                            "not readable")
            return real, None
        except PermissionError:
            return miss("The server can't read the repo folder (folder permissions).",
                        "repo folder not readable")

    def _scrub(self, line: str, name: str) -> str:
        """Swaps known local paths in Hermes' output for short tokens before Claude
        sees it: repo paths for <repo>, workspace paths for <workspace>, the runs
        folder for <runs>, the home folder for ~. Best effort: other paths Hermes
        prints pass through."""
        pairs = {}
        # The task's own target goes last, so it wins if two names share a folder.
        targets = [(p, "<repo>", n) for n, p in self._repos.items()]
        targets += [(p, "<workspace>", n) for n, p in self._workspaces.items()]
        for path, token, _ in sorted(targets, key=lambda t: t[2] == name):
            pairs[str(path.resolve())] = token
            pairs[str(path)] = token
        pairs[str(self._runs)] = "<runs>"
        home = os.path.expanduser("~")
        if home not in ("", "/", "~"):
            pairs.setdefault(home, "~")
        for old, new in sorted(pairs.items(), key=lambda p: -len(p[0])):
            if old and old not in (".", "/"):
                line = line.replace(old, new)
        return line

    def _events(self, run: Path, meta: dict, limit: int) -> stream_json.EventSummary:
        return stream_json.parse_events(
            run / "events.jsonl", max_chars=limit, scrub=lambda t: self._scrub(t, meta["repo"]),
            input_preview_chars=self._settings.tool_input_preview_chars)

    def _scrubbed_tail(self, path: Path, meta: dict) -> list[str]:
        return [self._scrub(line, meta["repo"]) for line in self._tail(path)]

    @staticmethod
    def _info(task_id: str, meta: dict) -> TaskInfo:
        return TaskInfo(task_id, meta["repo"], "", state=meta["state"], reason=meta.get("reason"),
                        kind=meta.get("kind", "repo"), profile=meta.get("profile"),
                        started_at=meta.get("started_at"), ended_at=meta.get("ended_at"),
                        exit_code=meta.get("exit_code"))

    def _read_meta(self, task_id: str) -> dict | None:
        try:
            meta = json.loads((self._runs / task_id / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return meta if isinstance(meta, dict) and "state" in meta and "repo" in meta else None

    def _metas(self):
        with os.scandir(self._runs) as entries:
            names = [e.name for e in entries if e.is_dir()]
        for name in names:
            if (meta := self._read_meta(name)) is not None:
                yield name, meta

    @staticmethod
    def _fill(arg: str, subs: dict[str, str]) -> str:
        for key, value in subs.items():
            arg = arg.replace(key, value)
        return arg

    @staticmethod
    def _write_meta(run: Path, meta: dict) -> None:
        tmp = run / "meta.json.tmp"
        tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        for attempt in range(50):
            try:
                return tmp.replace(run / "meta.json")
            except PermissionError:  # Windows, while something else has the file open
                if attempt == 49:
                    raise
                time.sleep(0.02)

    @staticmethod
    def _tail(log_path: Path, limit: int = LOG_TAIL_BYTES) -> list[str]:
        if not log_path.exists():
            return []
        with open(log_path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - limit))
            return f.read().decode("utf-8", errors="replace").splitlines()
