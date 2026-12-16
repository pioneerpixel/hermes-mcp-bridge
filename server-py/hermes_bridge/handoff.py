"""The template for handing a job to Hermes, offered as an MCP prompt and
summarised in the server instructions."""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath

RESEARCH_RULES = """\
RESEARCH RULES:
- Write every factual line as:  claim | "verbatim quote" | URL
- Label anything that isn't backed that way:
    INFERRED    your own reasoning, no source says it
    UNREADABLE  you found the source but couldn't read it
    NOT FOUND   you searched and found nothing"""


def render(goal: str, acceptance_criteria: str, target: str, output_path: str = "",
           kind: str = "code") -> str:
    if kind not in ("code", "research"):
        raise ValueError('kind must be "code" or "research"')
    if output_path and (PurePosixPath(output_path).is_absolute() or PureWindowsPath(output_path).anchor
                        or output_path.startswith("~") or ".." in output_path.replace("\\", "/").split("/")):
        raise ValueError("output_path must be a relative path inside the target")
    output = (f"write it to {output_path} (relative to the target)" if output_path
              else "put it in your final reply")
    text = f"""\
GOAL: {goal}
CONTEXT: (what is already known; Hermes starts with none of the chat)
ACCEPTANCE CRITERIA:
{acceptance_criteria}
OUTPUT: {output}. Never use an absolute path.
  End the final reply with: STATUS: DONE | PARTIAL | BLOCKED, files changed, open issues.
LIMITS: stay inside {target}; no push, merge or force; no config or service changes.
  Nobody can answer questions mid-run, so decide, note the assumption and carry on."""
    return f"{text}\n{RESEARCH_RULES}" if kind == "research" else text


INSTRUCTIONS_GUIDE = (
    "Writing a task prompt (8000 characters at most): Hermes sees none of this chat, so give "
    "GOAL, CONTEXT, ACCEPTANCE CRITERIA (checkable), OUTPUT (a relative path or the final "
    "reply, ending with STATUS: DONE | PARTIAL | BLOCKED, files changed, open issues) and "
    "LIMITS (stay in the target; no push, merge or config changes; nobody can answer "
    "questions mid-run). For research, require every factual line as claim | \"verbatim "
    "quote\" | URL and label the rest INFERRED, UNREADABLE or NOT FOUND."
)
