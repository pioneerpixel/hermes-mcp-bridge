# hermes-bridge (Python skeleton)

A small MCP server that lets Claude drive your own Hermes Agent. One way only:
Claude calls this server, the server talks to Hermes. Hermes never calls Claude,
and no Claude login ever goes into Hermes.

**Status:** runnable. Streamable HTTP transport, six tools and one prompt, two
backends picked in config (an in-memory fake, and a real one that runs Hermes in
one-shot mode), allowlisted repos, workspaces and profiles, run limits, and an
optional bearer token.
**Not yet:** OAuth 2.1, and a full task run against a real Hermes. Keep it on
`127.0.0.1` or a private network.

## Layout

```
server-py/
  hermes_bridge/
    server.py          # the MCP server: tools, prompt, HTTP startup
    backend.py         # HermesBackend interface + FakeHermesBackend (in memory)
    hermes_oneshot.py  # runs `hermes chat` once per task; limits, cancel, results
    stream_json.py     # reads Hermes' stream-json output
    guards.py          # refuses commands that turn approvals off
    auth.py            # optional bearer token
    audit.py           # optional append-only audit log
    handoff.py         # the template for writing a task prompt
    config.py          # reads config.toml
  tests/               # tests/fake_hermes.py stands in for Hermes
  config.example.toml
  requirements.txt     # mcp>=2.3,<3 and uvicorn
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

Stopping the server also stops the `hermes` process of any running task (`cancelled`,
reason `server_shutdown`, or `detached` if the turn carries on in the Hermes gateway: see
"Stopping a run" below). Ctrl+C or SIGTERM stops new connections, waits up to `shutdown_timeout`
seconds (default 5, in `[server]` of `config.toml`) for open ones, then drops
them and exits. Without a limit, a client that keeps a stream open, such as
Claude Code or MCP Inspector, can keep the server from ever exiting. The server
runs the app under uvicorn itself (`make_http_server` in `server.py`) because
`MCPServer.run()` has no shutdown option.

Stopping the server can take up to `shutdown_timeout` + 10 seconds: open
connections first, then SIGTERM to running tasks and up to 5 seconds before
SIGKILL, then up to 5 more. Under systemd, set the stop timeout above that, so
the tasks are recorded as cancelled before systemd steps in:

```
[Service]
KillSignal=SIGTERM
TimeoutStopSec=20
```

## The tools

| Tool | Input | Output |
|---|---|---|
| `start_task` | `repo` (a repo or workspace name), `prompt` (1 to 8000 chars), optional `profile` | `{task_id}` straight away |
| `task_status` | `task_id` | `{task_id, state, outcome, note, last_log_lines, reason}` |
| `wait_task` | `task_id`, optional `timeout_seconds` (1 to 900, default 300) | `task_status`'s fields plus `finished` and `waited_seconds`. Returns when the task is final or the timeout passes |
| `task_result` | `task_id` | the result contract below |
| `list_tasks` | optional `limit` (1 to 50, default 10), `state` | `{tasks: [...], limits: {running, max_concurrent, started_today, daily_cap}}`, newest first |
| `cancel_task` | `task_id` | `{task_id, state, message}`; a finished task is left alone |
| `read_devlog` | `repo`, optional `since` / `until` (YYYY-MM-DD, inclusive), optional `limit` (1 to 100, default 20) | `{status, message, entry_count, first_date, last_date, text}`. `status` is `ok`, `missing`, `empty` or `none_in_range`. Repos only, not workspaces |

The MCP prompt `hermes_handoff` (`goal`, `acceptance_criteria`, `target`,
optional `output_path`, `kind` = `code` or `research`) fills in a task prompt:
pick it from the client's prompt menu. A short form of the same rules is in the
server instructions, which Claude reads.

Bad input and refusals come back as tool errors (`isError: true`) with a plain
message Claude can act on. Every tool declares an `outputSchema`, returns
`structuredContent`, and repeats the JSON as text.

### Task states

```
start_task -- refused (not allowlisted, too many running, daily cap) -> tool error, no task
    |
  running -- exit 0 ----------------------> succeeded
          -- exit not 0 ------------------> failed
          -- time limit ------------------> failed     (reason: timed_out)
          -- cancel_task -----------------> cancelled  (reason: cancelled)
          -- server stopped --------------> cancelled  (reason: server_shutdown)
          -- server killed, found later --> failed     (reason: server_restarted)

  any of the three stops above, when Hermes says it detached -> same state, reason: detached
```

`queued` only appears with the fake backend, which moves a task one step per
`task_status` call. A prompt containing `FAIL` ends in `failed` there.

Stopping a run (cancel, time limit or server shutdown) sends SIGINT to the `hermes`
process group. If it hasn't exited after `cancel_grace_seconds` (default 10), SIGTERM
follows, then SIGKILL. The bridge records the outcome when the `hermes` process exits.
Files Hermes already changed stay changed.

**Cancel and the time limit don't stop a turn that runs in the Hermes gateway.**
`hermes chat` runs every turn in the gateway; the `hermes` process the bridge starts
only watches it. On SIGINT that process prints "Detached; accepted work continues at the
gateway." on stderr and exits with code 130, and the turn keeps going, tool commands
included, until it ends by itself. Tested on the Pi (Hermes v1.0.0): after `cancel_task`,
the turn's `sleep 300` was still running under the gateway. The later SIGTERM and SIGKILL
don't reach it either: the gateway runs tool commands in their own process groups.

When the bridge sees that line, it says so instead of claiming the run stopped:

- `reason` is `detached`; `state` stays `cancelled` (cancel, shutdown) or `failed` (time
  limit), and `meta.json` keeps the trigger as `stopped_by`;
- `task_status` and `task_result` carry a note: the turn may still be working and
  changing files, and only `/stop` in that Hermes session stops it;
- `cancel_task` says the same in its `message`.

Known gaps until the bridge can stop gateway turns itself:

- A detached turn no longer counts as running, so the bridge can start the next task
  while it's still working (`max_concurrent_tasks` doesn't cover it).
- To stop it, send `/stop` in that Hermes session. There is no `hermes` command for it
  (checked in the v1.0.0 source); the gateway does it with its `session.interrupt` call.

Under systemd the default `KillMode=control-group` stops anything left in the bridge's
own unit when it stops; the gateway's turns aren't in that unit.

### What `task_result` returns

| Field | Meaning |
|---|---|
| `state`, `finished`, `reason`, `exit_code` | how the run ended; `finished: false` means the rest is partial |
| `outcome`, `note` | what the reply says about itself (see "Outcome" below); null until the task is final |
| `output_format` | `stream-json` or `plain` |
| `session_id` | Hermes' session id, or null |
| `result_text` | the final answer. Without a result record: the streamed text. In plain mode: the end of the output |
| `result_truncated`, `result_chars` | whether it was cut to `result_max_chars`, and the length before |
| `error` | Hermes' error, or the end of stderr for a failed run |
| `tool_uses` | `{total, errors, by_name, recent}`; `recent` is the last 20 calls with `name`, `ok`, `duration_ms` |
| `tokens`, `duration_ms` | from the result record |
| `notes` | plain sentences about anything missing, skipped or cut |

Tool arguments and outputs aren't returned by default, because commands can hold
secrets. Known local paths are swapped for `<repo>`, `<workspace>`, `<runs>` and
`~` (best effort: other paths Hermes prints pass through). Result text is data
from Hermes, not instructions.

### Outcome: what the run says, not just how the process ended

`state` only says whether the process exited cleanly. A run can give up (for example, stopped by a
loop guard) and still exit 0, so `state` reads `succeeded` with nothing reported. Task prompts end
with a required line, `STATUS: DONE | PARTIAL | BLOCKED`, and `outcome` is the **last** such line
in the final reply (any case): `done`, `partial`, `blocked`, or `missing` if there is none. It is
`null` until the task is final, is worked out once, and appears in `task_status`, `task_result`,
`list_tasks`, `wait_task` and the long-poll endpoint. When `state` is `succeeded` and `outcome` is
`missing`, `note` says "finished without a STATUS line; check the result before trusting it". Trust
`outcome`, not only `state`.

## Waiting without polling

Calling `task_status` in a loop blocks the client's turn and finds out late. Two ways to wait instead:

- **MCP tool `wait_task(task_id, timeout_seconds=300)`.** One call that returns as soon as the task is
  final (`finished: true`), or when the timeout passes (`finished: false`: call it again). It sends
  MCP progress notifications on each check when the client asks for them. Some clients cut off long tool
  calls (some at 60 seconds), so keep `timeout_seconds` under your client's limit; 300 suits most.
- **HTTP long-poll `GET /tasks/<task_id>/wait?timeout=<seconds>`**, on the same address and port as
  `/mcp`, so it works over the same private network address, and behind the same bearer token when
  `[auth]` is on. `timeout` is 1 to 900 (default 300). Answers:

  | Status | Meaning |
  |---|---|
  | 200 | `{task_id, state, outcome, reason, note, finished, waited_seconds}`; `finished: false` means the timeout passed |
  | 400 | bad task id or timeout |
  | 401 | missing or wrong token (when `[auth]` is on) |
  | 404 | no such task |
  | 405 | not a GET |
  | 429 | 8 waits are already open (the tool and the endpoint share this limit) |

At most 8 waits are open at once. At shutdown, open waits answer straight away with the task's
current state, so they don't hold up the graceful-shutdown limit. Each request is recorded in the audit
log as `http_wait` (never the headers or token).

**Script for a background command**, `scripts/wait-task.sh <task_id> [base_url]` (POSIX sh, curl and
python3). The URL comes from the argument or `HERMES_BRIDGE_URL` (default `http://127.0.0.1:8000`); a
token, if needed, from `HERMES_BRIDGE_TOKEN` or the file named by `HERMES_BRIDGE_TOKEN_FILE`. It is never
printed. The script loops on the long-poll until the task is final, prints the final JSON and exits:

| Exit | Meaning |
|---|---|
| 0 | succeeded, and `outcome` is `done` |
| 3 | succeeded, but `outcome` is `partial`, `blocked` or `missing`: read the result |
| 1 | failed or cancelled |
| 2 | usage or HTTP error (it retries network errors 3 times, 5 seconds apart, first) |

In Claude Code, start the task, then run the script as a **background command** (the Bash tool with
`run_in_background`). Claude Code tells the agent when the command exits, so nothing blocks in between:

```
HERMES_BRIDGE_URL=http://<BRIDGE_HOST>:8000 HERMES_BRIDGE_TOKEN_FILE=<TOKEN_FILE> \
  sh scripts/wait-task.sh <TASK_ID>
```

Limits to know: Claude Code runs a background command without a time limit in a normal session, but
30 minutes by default (2 hours at most) in unattended `-p` or CI runs; the script loops, so a long task
can outlast that, and the exit code then says the command was cut off, not that the task ended.

## Guards

The server refuses to start, and logs `refusing to start: ...`, if `command`
contains `--yolo`, `--accept-hooks` (or a shortened form), another
approve-everything flag, approvals set to `off` or `approve`, or the global
`hermes -z` / `hermes --oneshot PROMPT` form, which turns approvals off by
itself. It also refuses if `HERMES_YOLO_MODE` or `HERMES_ACCEPT_HOOKS` is set in
its environment, and never passes them on.

This checks the command and environment only. It can't see inside a wrapper
script or Hermes' `config.yaml`, so keep `approvals.mode` on and
`approvals.single_query_mode: deny` there, in every profile you allow.

## Bearer token (off by default)

Without `[auth]`, anyone who can reach the port can start tasks. To require a
token, make one outside the repo:

```
sudo install -d -m 700 -o <SERVICE_USER> /etc/hermes-bridge
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' | sudo -u <SERVICE_USER> tee /etc/hermes-bridge/token >/dev/null
sudo chmod 600 /etc/hermes-bridge/token
```

and point config at it:

```toml
[auth]
bearer_token_file = "/etc/hermes-bridge/token"
```

The server won't start if auth is configured but the token is missing or empty.
In Claude Desktop, send it with mcp-remote's `--header`. Keeping the value in
`env` with no spaces in the argument avoids a known Windows quoting problem:

```json
{
  "mcpServers": {
    "hermes": {
      "command": "npx",
      "args": ["mcp-remote", "http://<TAILNET_HOST>:8000/mcp", "--allow-http",
               "--header", "Authorization:${AUTH_HEADER}"],
      "env": { "AUTH_HEADER": "Bearer <TOKEN>" }
    }
  }
}
```

`--allow-http` is needed for a plain-http address, and is only for a private
network such as a tailnet. See `npx mcp-remote --help` for `--header-file`
(keeps the token out of the process list) and `--no-oauth` (stops a wrong token
from opening a browser sign-in).

This is a shared secret checked at the HTTP layer, not MCP's OAuth
authorization.

## Audit log (off by default)

Set `[audit] file` to keep an append-only record, one JSON object per line, with
UTC timestamps:

```
[audit]
file = "<PATH_OUTSIDE_REPOS_AND_RUNS>/bridge-audit.jsonl"
```

The folder must exist, and the file can't be inside a repo, a workspace or the
runs folder, where Hermes could edit it. If the file can't be opened the server
doesn't start.

| `event` | What it records |
|---|---|
| `server_start` | version, git commit if readable, pid, backend, targets, limits, whether auth is on. Written before startup sweeps runs, so any `run_swept` lines follow it |
| `server_ready` | the Hermes output format detected, host and port |
| `server_not_started` | why startup failed after the log was opened (bad config, a guard hit, auth without a token) |
| `server_stop` | the server stopped |
| `tool_call` | `tool`, the full `arguments`, `caller`, `status` (`ok` or `error`), `error`, `task_id`, `duration_ms` |
| `run_started` | `task_id`, target, kind, profile, the `argv` Hermes was started with, pid |
| `run_stop_requested` | `task_id`, `by`: `cancel`, `timeout` or `shutdown` |
| `run_finished` | `task_id`, state, reason (including `detached`), exit code, duration |
| `run_swept` | a run found still "running" at startup, marked `server_restarted` |
| `http_wait` | one per `GET /tasks/<id>/wait`: task id, HTTP status, state, outcome, `finished`, `waited_seconds`, client address |
| `auth_rejected` | client address, and `left_out_since_last`: the first rejection from an address is written, then at most one line per address every 10 seconds, counting the rejections in between. Never the header or the token. |

`caller` is what the server can tell about the client: `client_host` (the network
address), `user_agent`, `client` (name and version from the MCP handshake) and
`mcp_session_id` (null when the transport has no sessions). Apart from the address,
these are claims by the client, not proof of who it is. `auth` is `bearer`
when a token is required and `none` when not. Prompts are recorded in full, so the
file can hold anything you put in a prompt.

Each line has `seq` and `prev`, the SHA-256 of the previous line, so an edited,
removed or reordered line breaks the chain:

```
python3 -m hermes_bridge.audit verify <FILE>
```

This shows tampering; it doesn't prevent it. Anything running as the same user
(including Hermes) could rewrite the whole file and recompute the chain, so copy the
file elsewhere and hash it when the record matters. The server never rotates,
truncates or deletes it. The matching Hermes output for each run is in
`runs/<task_id>/`, under the same `task_id`.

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
object with the methods in `hermes_bridge/backend.py` (`HermesBackend`). `make_backend(config)` in `server.py` is the one
place that picks it, from `backend = "fake"` or `"hermes-oneshot"` in
config.toml. Tests build their own backend and pass it in, so they never touch
Hermes.

The `hermes-oneshot` backend, for each task:

1. makes `runs/<task_id>/` and writes the prompt to `prompt.txt`
2. starts `[hermes] command` as a subprocess, with an argument list (no shell),
   in the target's allowlisted path, adding `--format stream-json`,
   `--max-turns` and `-p` as configured
3. in stream-json mode sends stdout to `events.jsonl` and stderr to
   `stderr.log`; in plain mode sends both to `run.log`
4. watches the process from its own thread, so the outcome and the time limit
   are recorded in `meta.json` whether or not anyone is polling

With `output_format = "auto"` it runs `hermes chat --help` once at startup and
logs `output: stream-json (detected)` or `output: plain (...)`. If your command
already has `--format`, that wins. Run folders are never deleted by the server.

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

`read_devlog` reads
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

## Pi upgrade steps

Old config files keep working. What changes without editing anything: at most
one task at a time, a 60 minute time limit, 20 tasks a day, and stream-json
output if your Hermes lists it.

1. `cd <REPO_DIR> && git pull` (before the PR is merged:
   `git fetch && git checkout feature/results-and-run-controls`).
2. `vim server-py/config.toml`. All new keys are optional: `[workspaces]`,
   `profiles`, the limits and `[auth]`. See `config.example.toml`. In
   `command`, add `"--in", "{repo_path}"` (the server warns without it), and
   check it doesn't use `hermes -z`, or the server won't start. If it has
   `--source claude-bridge`, change it to `--source tool`: the gateway rejects
   other tags and every task fails (the server warns at startup).
   If the unit sets `TimeoutStopSec` below 20, raise it
   (`sudo systemctl edit <UNIT>`, then `sudo systemctl daemon-reload`).
3. If you want the token, make it as shown under "Bearer token", and add the
   header to Claude Desktop before restarting.
4. `sudo systemctl restart <UNIT>` (a user unit: `systemctl --user restart <UNIT>`).
   No new Python packages are needed beyond `requirements.txt`.
5. `journalctl -u <UNIT> -n 50` (user unit: `journalctl --user -u <UNIT> -n 50`).
   Look for:
   - `output: stream-json (detected)`
   - `auth: on` or `off`, the limits, and your repo and workspace names
   - no `refusing to start` or `not starting` lines
6. From Claude, start a small task and read it with `task_result`. Check that
   `session_id`, `result_text` and `tool_uses` are filled in.
