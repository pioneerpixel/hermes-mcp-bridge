"""Refuses to run Hermes with approvals switched off.

This is a denylist over the configured command and the server's environment. It
can't see inside a wrapper script or Hermes' own config.yaml, so it is a backstop,
not proof that approvals are on.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger("hermes_bridge")

# Flags argparse would also accept shortened (--yol, --accept-h).
BANNED_FLAGS = ("--yolo", "--accept-hooks")
BANNED = ("yolo", "accept-hooks", "accept_hooks", "auto-approve", "auto_approve", "approve-all", "approve_all",
          "skip-approval", "no-approval", "dangerously")
APPROVALS_OFF = re.compile(
    r"(approvals[\w.\-]*|single_query_mode|cron_mode|unattended_mode)"
    r"[\s=:]+[\"']?(off|approve)\b", re.IGNORECASE)
# Env vars Hermes reads to skip approvals. Never passed to the child, either.
BANNED_ENV = ("HERMES_YOLO_MODE", "HERMES_ACCEPT_HOOKS")


def _scripted_oneshot(command: list[str]) -> bool:
    """`hermes -z PROMPT` (long form: `hermes --oneshot PROMPT`) turns approvals off
    by itself. `hermes chat --oneshot` is a different flag and is fine."""
    chat = command.index("chat") if "chat" in command else len(command)
    for i, arg in enumerate(command[1:], start=1):
        if arg == "-z" or (arg.startswith("-z") and not arg.startswith("--")):
            return True
        name = arg.split("=")[0]
        hermes = "hermes" in command[0].lower()
        if len(name) > 4 and "--oneshot".startswith(name) and (i < chat and (hermes or chat < len(command))):
            return True
    return False


def problems(command: list[str], environ: dict[str, str], profiles: tuple[str, ...] = ()) -> list[str]:
    found = []
    for arg in command:
        hit = next((word for word in BANNED if word in arg.lower()), None)
        if hit:
            found.append(f"the command contains {hit!r}, which turns approvals off")
    for arg in command:
        name = arg.split("=")[0].lower()
        if len(name) > 2 and any(flag != name and flag.startswith(name) for flag in BANNED_FLAGS):
            found.append(f"{arg!r} is short for a flag that turns approvals off")
    if _scripted_oneshot(command):
        found.append("the command uses `hermes -z`, which turns approvals off; use "
                     "`hermes chat --oneshot --query-file`")
    if match := APPROVALS_OFF.search(" ".join(command)):
        found.append(f"the command turns approvals off ({match.group(0)!r})")
    for name in BANNED_ENV:
        if environ.get(name, "").strip().lower() not in ("", "0", "false", "no", "off"):
            found.append(f"{name} is set in the server's environment")
    if profiles and any(a in ("-p", "--profile") or a.startswith("--profile=")
                        or (a.startswith("-p") and not a.startswith("--") and len(a) > 2)
                        for a in command[1:]):
        found.append("the command sets a profile while [hermes] profiles is configured; "
                     "remove -p from the command")
    return found


def enforce(command: list[str], environ: dict[str, str], profiles: tuple[str, ...] = ()) -> None:
    found = problems(command, environ, profiles)
    for problem in found:
        logger.error("refusing to start: %s", problem)
    if found:
        raise ValueError("refusing to start: " + "; ".join(found))
