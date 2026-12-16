"""Reads Hermes' `--format stream-json` output: one JSON object per line.

Field names follow the Hermes CLI reference and haven't been checked on a real
install, so the parser is forgiving: it skips lines it can't read, ignores event
types it doesn't know and copes with missing fields. It reads line by line and
keeps a bounded amount in memory.

Every string is passed through `scrub` before it is cut down, so a cut can't
leave half a local path behind.
"""

from __future__ import annotations

import json
import re
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

MAX_LINE_BYTES = 1_000_000
RECENT_TOOLS = 20
PROGRESS_LINES = 40
PROGRESS_LINE_CHARS = 300
STDERR_SESSION = re.compile(r"session_id:\s*([A-Za-z0-9._-]+)")


def clip(text: str, limit: int, total: int | None = None) -> tuple[str, bool]:
    """Cuts text to about `limit` characters, keeping the start and the end.
    `total` is the full length when `text` has already lost its middle."""
    total = len(text) if total is None else total
    if total <= limit and len(text) <= limit:
        return text, False
    head = limit * 3 // 4
    tail = limit - head
    cut = max(total - limit, 0)
    return f"{text[:head]}\n[... {cut} characters cut ...]\n{text[-tail:]}", True


class BoundedText:
    """Joins streamed pieces but keeps only the start and end once they get long."""

    def __init__(self, limit: int):
        self.cap = 2 * limit + 4096
        self.head = ""
        self.tail = ""
        self.total = 0

    def add(self, piece: str) -> None:
        self.total += len(piece)
        room = self.cap - len(self.head)
        if room > 0:
            self.head += piece[:room]
            piece = piece[room:]
        if piece:
            self.tail = (self.tail + piece)[-self.cap:]

    def value(self, limit: int, scrub: Callable[[str], str]) -> tuple[str, bool]:
        if self.total <= len(self.head) + len(self.tail):  # nothing dropped
            return clip(scrub(self.head + self.tail), limit)
        return clip(scrub(self.head) + scrub(self.tail), limit, self.total)


@dataclass
class EventSummary:
    text: BoundedText
    session_id: str | None = None
    result: dict | None = None
    tool_total: int = 0
    tool_errors: int = 0
    tools_by_name: Counter = field(default_factory=Counter)
    recent_tools: deque = field(default_factory=lambda: deque(maxlen=RECENT_TOOLS))
    progress: deque = field(default_factory=lambda: deque(maxlen=PROGRESS_LINES))
    bad_lines: int = 0
    long_lines: int = 0


def _lines(path: Path):
    """Yields (line, complete). An over-long line comes out as (None, True)."""
    with open(path, "rb") as f:
        while line := f.readline(MAX_LINE_BYTES + 1):
            if len(line) > MAX_LINE_BYTES and not line.endswith(b"\n"):
                while (rest := f.readline(MAX_LINE_BYTES)) and not rest.endswith(b"\n"):
                    pass
                yield None, True
                continue
            yield line.decode("utf-8", errors="replace").strip(), line.endswith(b"\n")


def _int(value) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _scrub_value(value, scrub):
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {scrub(str(k)): _scrub_value(v, scrub) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_value(v, scrub) for v in value]
    return value


def parse_events(path: Path, *, max_chars: int, scrub: Callable[[str], str],
                 input_preview_chars: int = 0) -> EventSummary:
    out = EventSummary(text=BoundedText(max_chars))
    pending_text = ""  # streamed deltas not yet turned into a progress line

    def progress(line: str) -> None:
        out.progress.append(line[:PROGRESS_LINE_CHARS])

    def flush_text(everything: bool) -> None:
        nonlocal pending_text
        *whole, pending_text = pending_text.split("\n")
        for line in whole:
            if line.strip():
                progress(scrub(line))
        if (everything or len(pending_text) > 4 * PROGRESS_LINE_CHARS) and pending_text.strip():
            progress(scrub(pending_text))
            pending_text = ""

    if not path.exists():
        return out
    for line, complete in _lines(path):
        if line is None:
            out.long_lines += 1
            continue
        if not line:
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError
        except (ValueError, RecursionError):
            if complete:  # an unfinished last line is just Hermes mid-write
                out.bad_lines += 1
            continue
        kind = event.get("type")
        if isinstance(event.get("session_id"), str) and event["session_id"]:
            out.session_id = event["session_id"]
        if kind == "text" and isinstance(event.get("text"), str):
            out.text.add(event["text"])
            pending_text += event["text"]
            flush_text(everything=False)
        elif kind == "tool_use":
            flush_text(everything=True)
            name = scrub(str(event.get("name") or "unknown"))[:80]
            out.tool_total += 1
            out.tools_by_name[name] += 1
            preview = None
            if input_preview_chars and event.get("input") is not None:
                preview = json.dumps(_scrub_value(event["input"], scrub))[:input_preview_chars]
            out.recent_tools.append({"name": name, "ok": None, "duration_ms": None,
                                     "input_preview": preview, "id": event.get("tool_call_id")})
            progress(f"→ tool {name}")
        elif kind == "tool_result":
            flush_text(everything=True)
            name = scrub(str(event.get("name") or "unknown"))[:80]
            failed = bool(event.get("is_error"))
            duration = _int(event.get("duration_ms"))
            # Pair by tool_call_id when Hermes sends one, else the oldest open call by name.
            call_id = event.get("tool_call_id")
            call = next((c for c in out.recent_tools if c["ok"] is None and c["name"] == name
                         and (call_id is None or c["id"] in (None, call_id))), None)
            if call is None:
                out.tool_total += 1
                out.tools_by_name[name] += 1
                call = {"name": name, "ok": None, "duration_ms": None, "input_preview": None, "id": call_id}
                out.recent_tools.append(call)
            call.update(ok=not failed, duration_ms=duration)
            out.tool_errors += failed
            seconds = f" {duration / 1000:.1f}s" if duration is not None else ""
            progress(f"← {name} {'error' if failed else 'ok'}{seconds}")
        elif kind == "result":
            out.result = event
    flush_text(everything=True)
    for call in out.recent_tools:
        del call["id"]
    return out


def stderr_session_id(lines: list[str]) -> str | None:
    for line in reversed(lines):
        if match := STDERR_SESSION.search(line):
            return match.group(1)
    return None
