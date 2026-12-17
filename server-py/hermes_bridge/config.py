"""Loads settings from a TOML file (stdlib tomllib, no extra dependency)."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config.toml"
# Workspace and profile names. A leading "-" is refused, so a name can't read as a flag.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
OUTPUT_FORMATS = ("auto", "stream-json", "plain")


def expand_path(value: str) -> str:
    """Expands ~ and $VARS, so "~/code/repo" works. Runs as the server's own user,
    so under systemd ~ is that service user's home, not yours."""
    return os.path.expandvars(os.path.expanduser(value))


@dataclass(frozen=True)
class RunSettings:
    """Limits and options for hermes-oneshot runs ([hermes] in config.toml)."""
    output_format: str = "auto"
    max_turns: int | None = None
    task_timeout_minutes: float = 60
    max_concurrent_tasks: int = 1
    daily_task_cap: int = 20
    cancel_grace_seconds: float = 10
    profiles: tuple[str, ...] = ()
    default_profile: str = ""
    result_max_chars: int = 20_000
    tool_input_preview_chars: int = 0


@dataclass(frozen=True)
class AuthSettings:
    """Optional shared bearer token. Both empty means auth is off."""
    bearer_token_env: str = ""
    bearer_token_file: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.bearer_token_env or self.bearer_token_file)


@dataclass(frozen=True)
class AuditSettings:
    """Optional append-only audit log. An empty file means it is off."""
    file: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.file)


@dataclass(frozen=True)
class Config:
    # Allowed repo name -> its path on the Hermes machine.
    repos: dict[str, str] = field(default_factory=dict)
    host: str = "127.0.0.1"
    port: int = 8000
    backend: str = "fake"  # "fake" or "hermes-oneshot"
    hermes: dict = field(default_factory=dict)  # options for hermes-oneshot
    # Seconds to wait for open connections on SIGINT/SIGTERM before dropping them.
    shutdown_timeout: float = 5.0
    # Allowed non-repo folders (for example a knowledge base). No devlog needed.
    workspaces: dict[str, str] = field(default_factory=dict)
    run: RunSettings = field(default_factory=RunSettings)
    auth: AuthSettings = field(default_factory=AuthSettings)
    audit: AuditSettings = field(default_factory=AuditSettings)

    @property
    def allowed_repos(self) -> frozenset[str]:
        return frozenset(self.repos)

    @property
    def allowed_targets(self) -> frozenset[str]:
        return frozenset(self.repos) | frozenset(self.workspaces)


def _number(section: dict, key: str, default, low, high, kind=int):
    value = section.get(key, default)
    if value is None:
        return None
    ok = (int,) if kind is int else (int, float)
    if isinstance(value, bool) or not isinstance(value, ok) or not low <= value <= high:
        word = "a whole number" if kind is int else "a number"
        raise ValueError(f"{key} must be {word} from {low} to {high}")
    return value


def _run_settings(h: dict) -> RunSettings:
    d = RunSettings()
    output_format = h.get("output_format", d.output_format)
    if output_format not in OUTPUT_FORMATS:
        raise ValueError("[hermes] output_format must be one of: " + ", ".join(OUTPUT_FORMATS))
    profiles = h.get("profiles", [])
    if not isinstance(profiles, list) or not all(
            isinstance(p, str) and NAME_RE.fullmatch(p) for p in profiles):
        raise ValueError("[hermes] profiles must be a list of profile names "
                         "(letters, digits, . _ -; not starting with -)")
    default_profile = h.get("default_profile", "")
    if default_profile and default_profile not in profiles:
        raise ValueError("[hermes] default_profile must be one of profiles")
    return RunSettings(
        output_format=output_format,
        max_turns=_number(h, "max_turns", None, 1, 500),
        task_timeout_minutes=_number(h, "task_timeout_minutes", d.task_timeout_minutes, 1, 1440, float),
        max_concurrent_tasks=_number(h, "max_concurrent_tasks", d.max_concurrent_tasks, 1, 8),
        daily_task_cap=_number(h, "daily_task_cap", d.daily_task_cap, 1, 1000),
        cancel_grace_seconds=_number(h, "cancel_grace_seconds", d.cancel_grace_seconds, 0, 60, float),
        profiles=tuple(profiles),
        default_profile=default_profile,
        result_max_chars=_number(h, "result_max_chars", d.result_max_chars, 1000, 200_000),
        tool_input_preview_chars=_number(h, "tool_input_preview_chars",
                                         d.tool_input_preview_chars, 0, 500),
    )


def _paths(data: dict, section: str) -> dict[str, str]:
    table = data.get(section, {})
    if not isinstance(table, dict) or not all(isinstance(v, str) for v in table.values()):
        raise ValueError(f"[{section}] must map names to path strings")
    return {name: expand_path(path) for name, path in table.items()}


def _audit_settings(data: dict, targets: dict[str, str], runs_dir: str) -> AuditSettings:
    section = data.get("audit", {})
    unknown = set(section) - {"file"}
    if unknown:  # a typo here would silently leave the log off
        raise ValueError("[audit] unknown keys: " + ", ".join(sorted(unknown)))
    value = section.get("file", "")
    if not isinstance(value, str):
        raise ValueError("[audit] file must be a path string")
    if not value:
        return AuditSettings()
    audit = Path(expand_path(value)).resolve()
    # Hermes can write inside its targets and its run folders, so the log must not live there.
    for where in [*targets.values(), runs_dir]:
        place = Path(expand_path(where)).resolve()
        if audit == place or place in audit.parents:
            raise ValueError("[audit] file must be outside every repo, workspace and the runs folder, "
                             "where Hermes could edit it")
    return AuditSettings(str(audit))


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path or os.environ.get("HERMES_BRIDGE_CONFIG") or DEFAULT_PATH)
    with path.open("rb") as f:
        data = tomllib.load(f)
    repos = _paths(data, "repos")
    workspaces = _paths(data, "workspaces")
    for name in workspaces:
        if not NAME_RE.fullmatch(name):
            raise ValueError(f"[workspaces] bad name {name!r}: use letters, digits, . _ -")
        if name in repos:
            raise ValueError(f"{name!r} is in both [repos] and [workspaces]; names must be unique")
    server = data.get("server", {})
    backend = data.get("backend", "fake")
    if backend not in ("fake", "hermes-oneshot"):
        raise ValueError('backend must be "fake" or "hermes-oneshot"')
    shutdown_timeout = float(server.get("shutdown_timeout", 5.0))
    if not 0 < shutdown_timeout <= 300:
        raise ValueError("[server] shutdown_timeout must be between 0 and 300 seconds")
    auth = data.get("auth", {})
    unknown = set(auth) - {"bearer_token_env", "bearer_token_file"}
    if unknown:  # a typo here would silently leave auth off
        raise ValueError("[auth] unknown keys: " + ", ".join(sorted(unknown)))
    hermes = dict(data.get("hermes", {}))
    if isinstance(hermes.get("runs_dir"), str):
        hermes["runs_dir"] = expand_path(hermes["runs_dir"])
    audit = _audit_settings(data, {**repos, **workspaces}, hermes.get("runs_dir", "runs"))
    return Config(
        backend=backend,
        hermes=hermes,
        repos=repos,
        workspaces=workspaces,
        run=_run_settings(hermes),
        auth=AuthSettings(str(auth.get("bearer_token_env", "")),
                          expand_path(str(auth.get("bearer_token_file", "")))),
        audit=audit,
        host=str(server.get("host", "127.0.0.1")),
        port=int(server.get("port", 8000)),
        shutdown_timeout=shutdown_timeout,
    )
