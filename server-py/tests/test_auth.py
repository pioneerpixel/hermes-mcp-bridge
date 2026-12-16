"""The optional bearer token, checked straight against the ASGI app."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from hermes_bridge.auth import BearerAuth, load_token
from hermes_bridge.config import AuthSettings, Config
from hermes_bridge.server import build_server, make_http_server

TOKEN = "t" * 40
ROOT = Path(__file__).resolve().parent.parent


async def inner(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})


def status(app, *headers):
    sent = []

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "client": ("192.0.2.1", 1),
             "headers": [(b"authorization", h.encode()) for h in headers]}
    asyncio.run(app(scope, None, send))
    return sent[0]


class AuthTests(unittest.TestCase):
    def test_token_is_required(self):
        app = BearerAuth(inner, TOKEN)
        self.assertEqual(status(app, f"Bearer {TOKEN}")["status"], 200)
        self.assertEqual(status(app, f"bearer {TOKEN}")["status"], 200)
        for headers in ((), ("Bearer nope",), (TOKEN,), (f"Basic {TOKEN}",),
                        (f"Bearer {TOKEN}", f"Bearer {TOKEN}")):
            reply = status(app, *headers)
            self.assertEqual(reply["status"], 401, headers)
            self.assertIn((b"www-authenticate", b'Bearer realm="hermes-bridge"'), reply["headers"])

    def test_rejections_are_logged_without_the_header(self):
        app = BearerAuth(inner, TOKEN)
        with self.assertLogs("hermes_bridge", "WARNING") as logs:
            status(app, "Bearer very-secret-guess")
        self.assertNotIn("very-secret-guess", "".join(logs.output))

    def test_off_by_default_and_on_when_configured(self):
        config = Config(repos={})
        self.assertNotIsInstance(make_http_server(build_server(config), config).config.app, BearerAuth)
        os.environ["HERMES_BRIDGE_TEST_TOKEN"] = TOKEN
        self.addCleanup(lambda: os.environ.pop("HERMES_BRIDGE_TEST_TOKEN"))
        config = Config(repos={}, auth=AuthSettings(bearer_token_env="HERMES_BRIDGE_TEST_TOKEN"))
        self.assertIsInstance(make_http_server(build_server(config), config).config.app, BearerAuth)

    def test_token_from_file(self):
        path = Path(tempfile.mkdtemp()) / "token"
        path.write_text(TOKEN + "\n")
        path.chmod(0o600)
        self.assertEqual(load_token(AuthSettings(bearer_token_file=str(path))), TOKEN)

    def test_unusable_settings_stop_the_server(self):
        empty = Path(tempfile.mkdtemp()) / "empty"
        empty.write_text("\n")
        for auth in (AuthSettings(bearer_token_env="HERMES_BRIDGE_UNSET_VAR"),
                     AuthSettings(bearer_token_file=str(empty)),
                     AuthSettings(bearer_token_file=str(empty) + "-missing"),
                     AuthSettings(bearer_token_file=str(ROOT / "config.example.toml")),
                     AuthSettings("A", "B")):
            with self.assertRaises(ValueError):
                load_token(auth)


if __name__ == "__main__":
    unittest.main()
