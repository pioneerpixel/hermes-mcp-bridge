"""Shutdown is bounded: SIGTERM ends the server even with a connection still open."""

import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from hermes_bridge.config import Config
from hermes_bridge.server import build_server, make_http_server

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(test: unittest.TestCase, timeout: str):
    """Starts tests/slow_server.py, opens a never-ending request, returns the process."""
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "tests.slow_server", str(port), timeout],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    test.addCleanup(proc.stderr.close)
    test.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
    deadline = time.monotonic() + 15
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            test.assertIsNone(proc.poll(), "server exited before it started")
            test.assertLess(time.monotonic(), deadline, "server did not start")
            time.sleep(0.1)

    def read_forever():
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/hang", timeout=30) as r:
                while r.read(1):
                    pass
        except Exception:
            pass

    threading.Thread(target=read_forever, daemon=True).start()
    time.sleep(0.5)
    proc.send_signal(signal.SIGTERM)
    return proc


@unittest.skipIf(sys.platform == "win32", "uses SIGTERM")
class ShutdownTests(unittest.TestCase):
    def test_sigterm_exits_within_timeout_with_connection_open(self):
        proc = start(self, "1")
        begin = time.monotonic()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            self.fail("server still running 6 s after SIGTERM")
        self.assertLess(time.monotonic() - begin, 6)
        self.assertIn("timeout graceful shutdown exceeded", proc.stderr.read().decode())

    def test_without_the_limit_shutdown_waits(self):
        # Control: shows the open connection really does hold up a plain shutdown.
        proc = start(self, "none")
        with self.assertRaises(subprocess.TimeoutExpired):
            proc.wait(timeout=3)

    def test_config_timeout_reaches_uvicorn(self):
        config = Config(repos={"repo-a": "/tmp/repo-a"}, shutdown_timeout=2.5)
        http = make_http_server(build_server(config), config)
        self.assertEqual(http.config.timeout_graceful_shutdown, 2.5)


if __name__ == "__main__":
    unittest.main()
