"""Test helper: runs the bridge over HTTP with one extra route that never ends.

Usage: python -m tests.slow_server <port> <shutdown_timeout | none>
GET /hang streams a byte every half second forever and ignores shutdown, which
is the kind of open connection that makes plain uvicorn wait before exiting.
"none" runs without the time limit, to show that the hang is real.
"""

import asyncio
import sys

from starlette.responses import StreamingResponse

from hermes_bridge.config import Config
from hermes_bridge.server import build_server, make_http_server


def main() -> None:
    port = int(sys.argv[1])
    timeout = None if sys.argv[2] == "none" else float(sys.argv[2])
    config = Config(repos={"repo-a": "/tmp/repo-a"}, port=port)
    server = build_server(config)

    @server.custom_route("/hang", methods=["GET"])
    async def hang(request):
        async def forever():
            while True:
                yield b"."
                await asyncio.sleep(0.5)
        return StreamingResponse(forever(), media_type="text/plain")

    http = make_http_server(server, config)
    http.config.timeout_graceful_shutdown = timeout
    http.run()


if __name__ == "__main__":
    main()
