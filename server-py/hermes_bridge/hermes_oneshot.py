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
import os
import re
import subprocess
import time
import uuid
from datetime import date
from pathlib import Path

from .backend import TaskInfo

DEFAULT_COMMAND = ["hermes", "chat", "--oneshot", "-Q", "--query-file", "{prompt_file}"]
LOG_TAIL_BYTES = 16_000
DEVLOG_HEADING = re.compile(r"^#+\s*(\d{4}-\d{2}-\d{2})\b.*$", re.MULTILINE)


def expand_path(path: str | Path) -> Path:
    """Expands ~ and $VARS. Path() does neither, so '~/code/repo' would otherwise be
    looked up as a folder literally named '~' under the server's working directory."""
    return Path(os.path.expandvars(os.path.expanduser(str(path).strip())))


class HermesOneshotBackend:
    def __init__(self, repos: dict[str, str], runs_dir: str | Path,
                 command: list[str] | None = None, devlog_file: str = "DEVLOG.md"):
        self._repos = {name: str(expand_path(path)) for name, path in repos.items()}
        self._runs = Path(runs_dir)
        self._runs.mkdir(parents=True, exist_ok=True)
        self._command = list(command or DEFAULT_COMMAND)
        self._devlog_file = str(devlog_file).strip()
        self._procs: dict[str, subprocess.Popen] = {}

    # --- HermesBackend methods -------------------------------------------

    def start_task(self, repo: str, prompt: str) -> str:
        repo_path = Path(self._repos[repo])
        if not repo_path.is_dir():
            raise ValueError(f"path for {repo} does not exist on this machine: {repo_path}")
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
        log = self._tail(run / "run.log")
        if meta.get("note"):
            log.append(meta["note"])
        return TaskInfo(task_id, meta["repo"], "", state=meta["state"], log=log)

    def devlog_exists(self, repo: str) -> bool:
        return self._devlog_path(repo).is_file()

    def devlog_location(self, repo: str) -> str:
        return str(self._devlog_path(repo))

    def read_devlog(self, repo: str, since: date | None, until: date | None) -> list[tuple[date, str]]:
        """Reads <repo>/<devlog_file> and splits it on dated headings like '## 2026-12-12'.
        Adjust once the real devlog format is confirmed."""
        path = self._devlog_path(repo)
        if not path.is_file():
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

    def _devlog_path(self, repo: str) -> Path:
        """<repo path>/<devlog_file>, with ~ and $VARS expanded. An absolute devlog_file is
        used as is. If the exact name isn't there, a file whose name differs only in case
        (devlog.md vs DEVLOG.md) is used instead, since Linux paths are case-sensitive."""
        path = Path(self._repos[repo]) / expand_path(self._devlog_file)
        if path.is_file():
            return path
        try:
            matches = sorted(p for p in path.parent.iterdir()
                             if p.name.lower() == path.name.lower() and p.is_file())
        except OSError:
            matches = []
        return matches[0] if matches else path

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
