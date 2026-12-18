"""What a finished task says about itself, as opposed to how its process ended.

Task prompts sent through the bridge end with a required line,
`STATUS: DONE | PARTIAL | BLOCKED`. `state` only says whether the process exited cleanly:
a run that gave up (say, stopped by a loop guard) can still exit 0 and show "succeeded".
`outcome` is the last STATUS line of the final reply, or "missing" if there is none.
"""

from __future__ import annotations

import re
from typing import Literal

Outcome = Literal["done", "partial", "blocked", "missing"]

STATUS_LINE = re.compile(r"^\s*STATUS:\s*(DONE|PARTIAL|BLOCKED)\b", re.IGNORECASE | re.MULTILINE)
MISSING_NOTE = "finished without a STATUS line; check the result before trusting it"


def parse_outcome(text: str | None) -> Outcome:
    """The last line matching `STATUS: DONE|PARTIAL|BLOCKED` (any case), else "missing"."""
    found = STATUS_LINE.findall(text or "")
    return found[-1].lower() if found else "missing"


def outcome_note(state: str, outcome: str | None) -> str | None:
    """A warning when the process succeeded but the reply has no STATUS line."""
    return MISSING_NOTE if state == "succeeded" and outcome == "missing" else None
