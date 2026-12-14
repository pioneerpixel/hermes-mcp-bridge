"""Real backend: runs Hermes once per task, in one-shot mode, as a subprocess.

Each task gets a run folder:  <runs_dir>/<task_id>/
    prompt.txt   the prompt, passed to Hermes as a file (no shell escaping)
    run.log      Hermes' stdout and stderr
    meta.json    repo, pid, state, exit code, start and end times

The command is a template from config, because Hermes' flags changed around
v0.21. Check `hermes chat --help` on your version. Placeholders, replaced in
each argument: {prompt_file}, {repo_path}, {task_id}. No shell is involved:
the list goes straight to the OS as argv.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import uuid
from datetime import date
from pathlib import Path

from .backend import TaskInfo
from .config import expand_path

# Full paths go only to this logger (the server's stderr / journal), never into
# tool results, which Claude sees.
logger = logging.getLogger("hermes_bridge")

DEFAULT_COMMAND = ["hermes", "chat", "--oneshot", "-Q", "--query-file", "{prompt_file}"]
LOG_TAIL_BYTES = 16_000
DEVLOG_HEADING = re.compile(r"^#+\s*(\d{4}-\d{2}-\d{2})\b.*$", re.MULTILINE)


class HermesOneshotBackend:
    def __init__(self, repos: dict[str, str], runs_dir: str | Path,
                 command: list[str] | None = None, devlog_file: str = "DEVLOG.md"):
        rel = Path(devlog_file)
        if not devlog_file or rel.is_absolute() or ".." in rel.parts:
            raise ValueError("devlog_file must be a path inside the repo, like DEVLOG.md")
        self._repos = {name: Path(expand_path(path)) for name, path in repos.items()}
        # Absolute, because Hermes runs with the repo as its working folder: a relative
        # {prompt_file} would point inside the repo and Hermes couldn't open it.
        self._runs = Path(expand_path(str(runs_dir))).resolve()
        self._runs.mkdir(parents=True, exist_ok=True)
        self._command = list(command or DEFAULT_COMMAND)
        self._devlog_file = rel
        self._procs: dict[str, subprocess.Popen] = {}
        for name in self._repos:
            path, problem = self._locate_devlog(name)
            if path:
                logger.info("repo %s: devlog at %s", name, path)
            # A miss is already logged with the full path by _locate_devlog.

    # --- HermesBackend methods -------------------------------------------

    def start_task(self, repo: str, prompt: str) -> str:
        repo_path = self._repos[repo]
        if not repo_path.is_dir():
            logger.warning("repo %s: folder not found: %s", repo, repo_path)
            raise ValueError(f"the folder configured for {repo} doesn't exist on the server "
                             "(the server log has the path it checked)")
        task_id = uuid.uuid4().hex
        run = self._runs / task_id
        run.mkdir()
        prompt_file = run / "prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")

        subs = {"{prompt_file}": str(prompt_file), "{repo_path}": str(repo_path), "{task_id}": task_id}
        argv = [self._fill(arg, subs) for arg in self._command]
        with open(run / "run.log", "wb") as log:
            proc = subprocess.Popen(argv, cwd=repo_path, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT)
        self._procs[task_id] = proc
        self._write_meta(run, {"task_id": task_id, "repo": repo, "argv": argv, "pid": proc.pid,
                               "state": "running", "exit_code": None, "started_at": time.time()})
        return task_id

    def get_task(self, task_id: str) -> TaskInfo | None:
        run = self._runs / task_id
        meta_path = run / "meta.json"
        if not meta_path.exists():
            return None
        meta = json.loads(meta_path.read_text())
        proc = self._procs.get(task_id)
        if meta["state"] == "running":
            if proc is None:
                # The server restarted while this ran, so its outcome wasn't captured.
                meta.update(state="failed", note="server restarted before the run finished")
                self._write_meta(run, meta)
            elif (code := proc.poll()) is not None:
                meta.update(state="succeeded" if code == 0 else "failed", exit_code=code,
                            ended_at=time.time())
                self._write_meta(run, meta)
                self._procs.pop(task_id, None)
        log = [self._scrub(line, meta["repo"]) for line in self._tail(run / "run.log")]
        if meta.get("note"):
            log.append(meta["note"])
        return TaskInfo(task_id, meta["repo"], "", state=meta["state"], log=log)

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

    def _scrub(self, line: str, repo: str) -> str:
        """Swaps known local paths in Hermes' output for short tokens before Claude
        sees it: the repo path for <repo>, the runs folder for <runs>, the home
        folder for ~. Best effort: other paths Hermes prints pass through."""
        repo_path = self._repos.get(repo)
        pairs = []
        if repo_path is not None:
            pairs += [(str(repo_path.resolve()), "<repo>"), (str(repo_path), "<repo>")]
        pairs += [(str(self._runs.resolve()), "<runs>"), (str(self._runs), "<runs>")]
        home = os.path.expanduser("~")
        if home not in ("", "/", "~"):
            pairs.append((home, "~"))
        for old, new in sorted(set(pairs), key=lambda p: -len(p[0])):
            if old and old not in (".", "/"):
                line = line.replace(old, new)
        return line

    @staticmethod
    def _fill(arg: str, subs: dict[str, str]) -> str:
        for key, value in subs.items():
            arg = arg.replace(key, value)
        return arg

    @staticmethod
    def _write_meta(run: Path, meta: dict) -> None:
        tmp = run / "meta.json.tmp"
        tmp.write_text(json.dumps(meta, indent=2))
        tmp.replace(run / "meta.json")

    @staticmethod
    def _tail(log_path: Path) -> list[str]:
        if not log_path.exists():
            return []
        with open(log_path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - LOG_TAIL_BYTES))
            return f.read().decode("utf-8", errors="replace").splitlines()
