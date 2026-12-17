"""An append-only audit log of what the bridge is asked to do and what it does.

One JSON object per line, UTC timestamps. Each line carries `seq` (1, 2, 3, ...) and
`prev`, the SHA-256 of the previous line's text, so a line that was edited, removed or
reordered breaks the chain and `verify` says where. Off unless [audit] file is set.

This is tamper-evident, not tamper-proof: anything running as the same user could
rewrite the whole file and recompute the chain. Copy the file elsewhere and hash it
on the same day if the record matters.

    python3 -m hermes_bridge.audit verify FILE
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("hermes_bridge")

GENESIS = "0" * 64


def _digest(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()


class NullAudit:
    """Used when [audit] is not set. Records nothing."""
    enabled = False

    def event(self, name: str, **fields) -> None:
        pass


class AuditLog:
    enabled = True

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.parent.is_dir():
            raise ValueError("[audit] file: the folder doesn't exist; create it first")
        self._lock = threading.Lock()
        self._seq, self._prev = self._resume()
        try:
            self._file = open(self.path, "ab")
        except OSError as exc:
            raise ValueError(f"[audit] can't open the file for appending: {exc.strerror}") from exc
        # _resume() already refused a last line that isn't a whole record, so this only adds a
        # missing newline after a complete one (say, after a hand edit), so the next record
        # starts on its own line.
        if self._file.tell() and not self._ends_with_newline():
            self._file.write(b"\n")
            self._file.flush()

    def _resume(self) -> tuple[int, str]:
        """Continues the chain from the file's last line, if there is one."""
        if not self.path.exists() or self.path.stat().st_size == 0:
            return 0, GENESIS
        last = b""
        with open(self.path, "rb") as f:
            for raw in f:
                if raw.strip():
                    last = raw.rstrip(b"\r\n")
        try:
            return int(json.loads(last)["seq"]), _digest(last)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError("[audit] the file's last line isn't a valid audit record; "
                             "run `python3 -m hermes_bridge.audit verify FILE`, and move the "
                             "file aside if you want to start a new one") from exc

    def _ends_with_newline(self) -> bool:
        with open(self.path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            return f.read(1) == b"\n"

    def event(self, name: str, **fields) -> None:
        """Appends one record and flushes it to disk. Never raises: a failing log
        must not stop the bridge, but it says so in the server log."""
        try:
            with self._lock:
                record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                          "seq": self._seq + 1, "prev": self._prev, "event": name, **fields}
                line = json.dumps(record, ensure_ascii=False, separators=(",", ":"),
                                  default=str).encode("utf-8")
                self._file.write(line + b"\n")
                self._file.flush()
                os.fsync(self._file.fileno())
                self._seq, self._prev = record["seq"], _digest(line)
        except Exception as exc:  # noqa: BLE001
            logger.error("audit log write failed (%s): %s", name, exc)


def open_audit(path: str) -> "AuditLog | NullAudit":
    return AuditLog(path) if path else NullAudit()


def git_commit() -> str | None:
    """The bridge's own commit, if it runs from a git checkout."""
    import subprocess
    try:
        done = subprocess.run(["git", "-C", str(Path(__file__).resolve().parent), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=3, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None if done.returncode == 0 else None


def verify(path: str | Path) -> tuple[bool, str]:
    """Checks the chain. Returns (ok, one line saying what was found)."""
    seq, prev, lines = 0, GENESIS, 0
    with open(path, "rb") as f:
        for number, raw in enumerate(f, 1):
            line = raw.rstrip(b"\r\n")
            if not line.strip():
                return False, f"line {number}: blank line"
            try:
                record = json.loads(line)
                got_seq, got_prev = record["seq"], record["prev"]
            except (ValueError, KeyError, TypeError):
                return False, f"line {number}: not a valid audit record"
            if got_seq != seq + 1:
                return False, f"line {number}: seq is {got_seq}, expected {seq + 1} (a line was removed, added or reordered)"
            if got_prev != prev:
                return False, f"line {number}: prev doesn't match the line before (an earlier line was changed)"
            seq, prev, lines = got_seq, _digest(line), lines + 1
    return True, f"ok: {lines} records, chain intact, last seq {seq}"


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "verify":
        print("usage: python3 -m hermes_bridge.audit verify FILE", file=sys.stderr)
        return 2
    try:
        ok, message = verify(argv[1])
    except OSError as exc:
        print(f"can't read the file: {exc.strerror}", file=sys.stderr)
        return 2
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
