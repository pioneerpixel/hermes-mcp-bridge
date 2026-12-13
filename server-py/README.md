# hermes-bridge (Python skeleton)

A small MCP server that lets Claude drive your own Hermes Agent. One way only:
Claude calls this server, the server talks to Hermes. Hermes never calls Claude,
and no Claude login ever goes into Hermes.

**Status:** runnable. Streamable HTTP transport, three tools, two backends
picked in config (an in-memory fake, and a real one that runs Hermes in
one-shot mode), a repo allowlist, input checks, 12 tests.
**Not yet:** auth (OAuth 2.1), and the one-shot command still needs checking
against your Hermes version. Keep it on `127.0.0.1` until auth is in.

## Layout

```
server-py/
  hermes_bridge/
    server.py    # the MCP server and its three tools
    backend.py         # HermesBackend interface + FakeHermesBackend (in memory)
    hermes_oneshot.py  # HermesOneshotBackend: runs `hermes chat` once per task
    config.py          # reads config.toml (backend, allowlist, host, port, shutdown)
  tests/test_tools.py           # the tools, through the MCP client, on the fake
  tests/test_hermes_oneshot.py  # the real backend, with a stub script as Hermes
  tests/test_shutdown.py        # SIGTERM exits within the time limit
  config.example.toml
  requirements.txt  # mcp>=2.3,<3 and uvicorn (tested on 2.3.0, Python 3.13)
```

## Run it

```
cd server-py
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp config.example.toml config.toml   # then fill in the two repo paths
python3 -m hermes_bridge.server      # listens on http://127.0.0.1:8000/mcp
```

Run the tests (in-process client; the shutdown test starts a server on a
free local port):

```
python3 -m unittest discover -v
```

### Stopping it

Ctrl+C or SIGTERM stops new connections, waits up to `shutdown_timeout`
seconds (default 5, in `[server]` of `config.toml`) for open ones, then drops
them and exits. Without a limit, a client that keeps a stream open, such as
Claude Code or MCP Inspector, can keep the server from ever exiting. The server
runs the app under uvicorn itself (`make_http_server` in `server.py`) because
`MCPServer.run()` has no shutdown option.

Under systemd, also set a stop timeout a little above `shutdown_timeout`, as a
backstop in case something else hangs:

```
[Service]
KillSignal=SIGTERM
TimeoutStopSec=15
```

## The tools

| Tool | Input | Output |
|---|---|---|
| `start_task` | `repo` (`repo-a` or `repo-b` by default), `prompt` (1 to 8000 chars) | `{task_id}` straight away |
| `task_status` | `task_id` (32 hex chars) | `{task_id, state, last_log_lines}`; state is `queued`, `running`, `succeeded` or `failed` |
| `read_devlog` | `repo`, optional `since` / `until` (YYYY-MM-DD, inclusive), optional `limit` (1 to 100, default 20) | `{status, message, entry_count, first_date, last_date, text}`. No dates: the latest `limit` entries. With dates: every entry in the range (`limit` ignored). `status` is `ok`, `missing` (no readable devlog file; `message` says why), `empty` (no dated entries) or `none_in_range` (entries exist, see `first_date`/`last_date`) |

Long jobs use start-then-poll: Claude calls `start_task`, then `task_status`
until it reads `succeeded` or `failed`. The fake backend moves a task one step
per poll (queued, running, succeeded), and a prompt containing `FAIL` ends in
`failed`, so you can see both paths.

Bad input comes back as a tool error (`isError: true`) with a plain message
Claude can read and correct: a repo off the allowlist, an empty prompt, a
malformed or unknown task id, `since` after `until`. The `repo` field's description lists
the allowed repo names, so Claude doesn't have to guess them.

## Poke it by hand

**MCP Inspector** (needs Node): `npx @modelcontextprotocol/inspector`, pick
"Streamable HTTP", URL `http://127.0.0.1:8000/mcp`, Connect, then List Tools.

**curl.** Initialize, keep the session id the server returns, then call tools
with it:

```
H='-H Content-Type:application/json -H Accept:application/json,text/event-stream'
curl -s -D /tmp/h $H -X POST http://127.0.0.1:8000/mcp -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
SID=$(grep -i mcp-session-id /tmp/h | awk '{print $2}' | tr -d '\r')
curl -s $H -H "mcp-session-id: $SID" -H "mcp-protocol-version: 2025-06-18" -X POST http://127.0.0.1:8000/mcp -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'
curl -s $H -H "mcp-session-id: $SID" -H "mcp-protocol-version: 2025-06-18" -X POST http://127.0.0.1:8000/mcp -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
curl -s $H -H "mcp-session-id: $SID" -H "mcp-protocol-version: 2025-06-18" -X POST http://127.0.0.1:8000/mcp -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"start_task","arguments":{"repo":"repo-a","prompt":"add a README"}}}'
```

Replies come back as Server-Sent Events (`event: message` / `data: {...}`).

**SDK client** (same thing in Python):

```python
import asyncio
from mcp import Client

async def main():
    async with Client("http://127.0.0.1:8000/mcp") as c:
        print([t.name for t in (await c.list_tools()).tools])
        print((await c.call_tool("start_task", {"repo": "repo-a", "prompt": "hi"})).structured_content)

asyncio.run(main())
```

## Where the next pieces plug in

**Backends (dependency injection).** `build_server(config, backend)` takes any
object with the three methods in `hermes_bridge/backend.py` (`start_task`,
`get_task`, `read_devlog`). `make_backend(config)` in `server.py` is the one
place that picks it, from `backend = "fake"` or `"hermes-oneshot"` in
config.toml. Tests build their own backend and pass it in, so they never touch
Hermes.

The `hermes-oneshot` backend, for each task:

1. makes `runs/<task_id>/` and writes the prompt to `prompt.txt`
2. starts the command from `[hermes] command` as a subprocess, with an argument
   list (no shell), in the repo's allowlisted path
3. sends stdout and stderr to `run.log`, and keeps pid, state and exit code in
   `meta.json`
4. on each `task_status`, checks the process: exit code `0` is `succeeded`,
   anything else `failed`; the last lines of `run.log` come back as the log,
   with the repo path, the runs folder and the home folder swapped for
   `<repo>`, `<runs>` and `~` (best effort: other paths Hermes prints pass
   through)

The default command is
`["hermes", "chat", "--oneshot", "-Q", "--query-file", "{prompt_file}"]`, with
placeholders `{prompt_file}`, `{repo_path}` and `{task_id}`. Hermes' flags
changed around v0.21, so run `hermes chat --help` and adjust it in config. The
fuller form from `../docs/HERMES-SIDE.md`, once your version supports it, as a
config line:

```
command = ["hermes", "chat", "--oneshot", "-Q", "--format", "stream-json", "--source", "claude-bridge", "--in", "{repo_path}", "--query-file", "{prompt_file}"]
```

**Finding the devlog.** Only the `hermes-oneshot` backend reads devlog files:
with `backend = "fake"` (the default) every repo reads as `missing`, and the
server logs a warning saying so at startup. Repo paths in `[repos]` may use `~` or `$VARS`; both
are expanded as the user the server runs as (under systemd, the service user).
The backend tries `devlog_file` exactly, then the same name in any case, so
`devlog.md` is found too. If several case variants exist it reports them
rather than guessing, and it won't follow a link that points outside the repo.

When the devlog can't be found, Claude gets a reason that names only things
inside the repo, for example "Looked for DEVLOG.md (any case) at the repo root
and found nothing", or that the repo folder doesn't exist or can't be read.
The full path it checked goes only to the server's stderr (the journal under
systemd), prefixed `hermes_bridge:`, along with the devlog path found for each
repo at startup. Those log lines name real paths, so don't paste them anywhere
public.

Limits for now: if the server restarts while a run is going, that task reads
as `failed` with a note (the outcome wasn't captured). `read_devlog` reads
`DEVLOG.md` in the repo and splits it on dated headings like `## 2026-12-12`,
an assumption to check against your real devlog.

**OAuth 2.1.** The server becomes an OAuth *resource server*: it checks access
tokens, it does not issue them. In SDK 2.x that is `MCPServer(token_verifier=...,
auth=AuthSettings(issuer_url=..., resource_server_url=..., required_scopes=[...]))`
in `build_server()`. With `auth` set, the SDK serves the Protected Resource
Metadata document (RFC 9728, at `/.well-known/oauth-protected-resource/mcp`) that tells
Claude which authorization server to use, and answers unauthenticated calls with
`401` plus a `WWW-Authenticate` header pointing at it. The authorization server
(Keycloak, Zitadel, Ory Hydra and so on) runs separately; see the project design doc.

**Going public.** Only after auth works: put it behind TLS (Let's Encrypt),
set `host` to what the reverse proxy needs, and add the connector in Claude.
