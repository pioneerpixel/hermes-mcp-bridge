"""Loads settings from a TOML file (stdlib tomllib, no extra dependency)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config.toml"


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

    @property
    def allowed_repos(self) -> frozenset[str]:
        return frozenset(self.repos)


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path or os.environ.get("HERMES_BRIDGE_CONFIG") or DEFAULT_PATH)
    with path.open("rb") as f:
        data = tomllib.load(f)
    repos = data.get("repos", {})
    if not isinstance(repos, dict) or not all(isinstance(v, str) for v in repos.values()):
        raise ValueError("[repos] must map repo names to path strings")
    server = data.get("server", {})
    backend = data.get("backend", "fake")
    if backend not in ("fake", "hermes-oneshot"):
        raise ValueError('backend must be "fake" or "hermes-oneshot"')
    shutdown_timeout = float(server.get("shutdown_timeout", 5.0))
    if not 0 < shutdown_timeout <= 300:
        raise ValueError("[server] shutdown_timeout must be between 0 and 300 seconds")
    return Config(
        backend=backend,
        hermes=dict(data.get("hermes", {})),
        repos=dict(repos),
        host=str(server.get("host", "127.0.0.1")),
        port=int(server.get("port", 8000)),
        shutdown_timeout=shutdown_timeout,
    )
