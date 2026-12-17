"""Optional shared bearer token, checked before a request reaches the MCP app.

This is a plain HTTP check for a private network. It is not MCP's OAuth 2.1
authorization, so the SDK's own `auth=` stays free for that later.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from pathlib import Path

from .config import AuthSettings

logger = logging.getLogger("hermes_bridge")

LOG_EVERY_SECONDS = 10
# The audit records the first rejection from each address, then at most one line per address
# per this many seconds, each carrying how many were left out in between. A client that keeps
# retrying with a bad token can't fill the disk, and no rejection goes uncounted.
AUDIT_REJECT_EVERY_SECONDS = 10
AUDIT_MAX_HOSTS = 1024


def _bridge_root() -> Path:
    server_py = Path(__file__).resolve().parent.parent
    return server_py.parent if (server_py.parent / ".git").exists() else server_py


def load_token(auth: AuthSettings) -> str:
    """Reads the token. Auth that is configured but unusable stops the server."""
    if auth.bearer_token_env and auth.bearer_token_file:
        raise ValueError("[auth] set bearer_token_env or bearer_token_file, not both")
    if auth.bearer_token_env:
        token = os.environ.get(auth.bearer_token_env, "").strip()
        if not token:
            raise ValueError(f"[auth] bearer_token_env: {auth.bearer_token_env} is unset or empty")
    else:
        path = Path(auth.bearer_token_file)
        if path.resolve().is_relative_to(_bridge_root()):
            raise ValueError("[auth] bearer_token_file must be outside the repo")
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ValueError(f"[auth] can't read bearer_token_file: {exc}") from exc
        if not token:
            raise ValueError("[auth] bearer_token_file is empty")
        if os.name == "posix" and path.stat().st_mode & 0o077:
            logger.warning("the token file is readable by other users; chmod 600 it")
    if len(token) < 16:
        logger.warning("the bearer token is short; use at least 32 random characters")
    return token


class BearerAuth:
    """ASGI middleware: HTTP requests need `Authorization: Bearer <token>`."""

    def __init__(self, app, token: str, audit=None):
        self.app = app
        self._audit = audit
        self._expected = hashlib.sha256(token.encode()).digest()
        self._last_log = -LOG_EVERY_SECONDS
        self._rejects: dict = {}  # client address -> [time of last audit line, rejections left out since]

    def _allowed(self, scope) -> bool:
        values = [v for k, v in scope.get("headers", []) if k.lower() == b"authorization"]
        if len(values) != 1:
            return False
        scheme, _, token = values[0].partition(b" ")
        # Hashing first makes both sides the same length, so timing says nothing.
        same = hmac.compare_digest(hashlib.sha256(token.strip()).digest(), self._expected)
        return same and scheme.lower() == b"bearer"

    def _audit_rejection(self, now: float, host, kind: str) -> None:
        seen = self._rejects.get(host)
        if seen is not None and now - seen[0] < AUDIT_REJECT_EVERY_SECONDS:
            seen[1] += 1
            return
        if seen is None and len(self._rejects) >= AUDIT_MAX_HOSTS:
            self._rejects.clear()  # bounded memory; the next line per address is written in full
        left_out = seen[1] if seen else 0
        self._rejects[host] = [now, 0]
        self._audit.event("auth_rejected", client_host=host, scope=kind, left_out_since_last=left_out)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" or (scope["type"] == "http" and self._allowed(scope)):
            return await self.app(scope, receive, send)
        now = time.monotonic()
        if self._audit is not None:  # never the header or token
            self._audit_rejection(now, (scope.get("client") or [None])[0], scope["type"])
        if now - self._last_log >= LOG_EVERY_SECONDS:
            self._last_log = now
            logger.warning("rejected a request with a missing or wrong token from %s",
                           (scope.get("client") or ["unknown"])[0])
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})
        body = json.dumps({"error": "unauthorized"}).encode()
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"www-authenticate", b'Bearer realm="hermes-bridge"')]})
        await send({"type": "http.response.body", "body": body})
