# Hermes side of the bridge

Status: 2026-12-16. Option A is built (see `../server-py/README.md`). No full task has been run
against your Hermes.
Companion files: `design.md` (bridge, auth, hosting), `HERMES-SETUP-PROMPT.md` (prompt to give Hermes).

## Summary

- **Hermes Agent is Nous Research's open-source agent (MIT).** Its docs now live at
  `hermesagent.com/docs` (the old `hermes-agent.nousresearch.com/docs` URLs redirect there).
- **Hermes already has a non-interactive mode.** `hermes chat` is interactive by default, but the
  same command answers once and exits with `--oneshot`, `-Q`, or when stdin/stdout isn't a terminal.
  (`hermes -z` also exists, but it turns approvals off, so the bridge refuses it.)
- **Recommended for v1: the bridge starts each task as a child process** running a one-shot
  `hermes chat` in the target repo, and keeps its own task id, log and status. This needs **no change
  to your `hermes-gateway` systemd service**, no new port and no new credential.
- **Option for later: the gateway's built-in API server** (`/v1/runs`), which has real run ids,
  status and stop. It needs config changes to the service and has no documented per-run working
  directory, so it's not the first choice.
- Devlogs here come from a custom skill, not a Hermes built-in, so their paths and format have to come
  from you (or from Hermes describing its own skill, which the setup prompt asks it to do).

## 1. What Hermes offers for headless runs

From the CLI reference:

| Command | Behaviour |
|---|---|
| `hermes chat -q "..."` | Seeds an interactive session. Answers and exits if `--oneshot`, `-Q`, or stdio isn't a TTY. |
| `hermes chat --oneshot -q "..."` | Answer and exit (the pre-0.21 `-q` behaviour). |
| `hermes chat --query-file PATH` | Prompt from a file; `-` means stdin. Can't be combined with `-q`. |
| `hermes -z "<prompt>"` | Scripted one-shot. Prints only the final text. **It turns approvals off by itself (see below). The bridge refuses it.** |
| `-Q`, `--quiet` | "Programmatic mode": no banner, spinner or tool previews. |
| `--format stream-json` | One JSON object per stdout line: `system`, `text`, `tool_use`, `tool_result`, `result`. Needs `-q` or `--query-file`. The `result` record is the completion signal. |
| `--in <dir>` | `cd` into `<dir>` first. |
| `--source <tag>` | Tags the session (one-shot default is `oneshot`). The gateway only accepts `acp`, `cli`, `gui`, `oneshot`, `tui` and `tool`; any other tag fails. The bridge uses `tool`, the one meant for integrations. |
| `-r <id>`, `-c` | Resume a session by id/title, or the latest. |
| `-p <profile>` | Use a named profile for this run. |
| `-t <csv>`, `-s <skill>` | Toolsets / preloaded skills for this run. |
| `--max-turns N` | Cap tool-calling iterations per turn. |
| `--yolo` | Skip approval prompts. **The bridge must never use this.** |
| `--accept-hooks` | Auto-approves new shell hooks. **Refused too.** |

Exit codes: `hermes chat -Q`/`--oneshot` returns `0` done, `1` failed/partial/budget used up,
`130` interrupted. `hermes -z` returns `0` done, `1` done with no text, `2` failed or partial, `130` interrupted.

Other programmatic routes the docs list: the gateway's OpenAI-compatible API server, the gateway
JSON-RPC over WebSocket (`hermes gateway attach --json`), ACP over stdio (`hermes acp`), and the
Python class `run_agent.AIAgent` in-process.

**Version check:** the `--oneshot` note ("pre-0.21") means these flags changed around v0.21. Your
installed version decides what works. The setup prompt has Hermes check `hermes --version` and
`hermes chat --help` before anything else.

## 2. How the bridge should start tasks

This assumes Hermes runs as a systemd service (`hermes-gateway`, which the docs say also runs the cron
scheduler and, when enabled, the API server) and that work is started from the command line with `hermes chat`.

### Option A (built): one-shot child process

The bridge runs, per task, from the allowlisted repo or workspace folder:

```
hermes chat --oneshot -Q --source tool --in <TARGET_PATH> \
  --query-file <runs>/<task_id>/prompt.txt --format stream-json [--max-turns N] [-p <profile>]
```

`--in` matters: in recent versions every `hermes chat` turn runs inside the gateway, so the
folder has to be named to Hermes rather than only set as the working folder of the process the
bridge starts.

stdout goes to `events.jsonl`, stderr to `stderr.log`, and state and exit code to `meta.json`.

- Events: `system` (`model`, `session_id`), `text` (`text`), `tool_use` (`name`, `input`,
  `tool_call_id`), `tool_result` (`name`, `output`, `duration_ms`, `is_error`, `tool_call_id`) and a
  last `result` (`session_id`, `exit_code`, `text`, `tokens`, `duration_ms`, `error`).
- Limits, cancel and results: `../server-py/README.md`.
- One-shot runs follow `approvals.single_query_mode`, which defaults to `deny`, so a dangerous
  command is blocked instead of hanging.
- Cons: a bridge restart ends running tasks, and each task starts a fresh `hermes` process.
- Stopping: the bridge sends SIGINT to the `hermes` process. `hermes chat` runs the turn in the
  gateway, so SIGINT only detaches ("Detached; accepted work continues at the gateway.", exit
  130) and the turn carries on. The bridge reports this as reason `detached`. Only `/stop` in that
  Hermes session (the gateway's `session.interrupt`) stops it; there's no `hermes` command for
  it. Option B's `POST /v1/runs/{id}/stop` is a possible way for the bridge to stop runs itself.

### Option B (later): gateway API server

Turn on the API server in the gateway (`API_SERVER_ENABLED=true`, `API_SERVER_HOST=127.0.0.1`,
`API_SERVER_PORT=8642`, `API_SERVER_KEY` required) and have the bridge call `POST /v1/runs`,
`GET /v1/runs/{id}`, `GET /v1/runs/{id}/events`, `POST /v1/runs/{id}/stop`.

- Pros: native run ids, statuses (`running`, `completed`, `failed`, `cancelled`, `interrupted`...),
  token usage, stop.
- Cons: changes your service config and needs a restart; adds a key to manage; the docs list no
  working-directory or toolset field for `/v1/runs`, so the repo could only be named in the prompt
  text; and a `/v1/runs` client receives approval requests and must answer or let them time out
  (300 s, fails closed). The docs also warn it gives "full access to hermes-agent's toolset,
  including terminal commands".

### Fallbacks if your version lacks one-shot

1. A thin Python wrapper around `run_agent.AIAgent` (documented as the in-process entry point).
   Tied to Hermes internals, so it can break on upgrade.
2. Driving the interactive TUI through a pseudo-terminal (`pexpect`). Last resort: fragile, hard
   to read status from, and approvals would appear as prompts it has to recognise.

Upgrading Hermes to a version with `--oneshot`/`--format stream-json` is cleaner than either.

## 3. Devlogs and `read_devlog`

This assumes each repo has a devlog and there's a Hermes-wide devlog, possibly with a daily digest
cron. These come from a custom skill, so the docs can't tell us their paths or format. The bridge needs:

- Per-repo devlog path, relative to the repo: `<REPO_DEVLOG_RELPATH>` (for example `DEVLOG.md`).
- Global devlog path: `<GLOBAL_DEVLOG_PATH>`.
- Digest output path, if `read_devlog` should read it: `<DIGEST_PATH>`.
- Entry format: how an entry starts and how it's dated, so `read_devlog(repo, since, until)` can
  slice by time. A dated heading per entry (`## 2026-12-12T05:40Z <title>`) is the easiest to parse.

The bridge only reads these files, from fixed paths, never a path the caller passes.

## 4. Limits

| Limit | Where it's enforced |
|---|---|
| Allowed targets only | Bridge allowlists for repos and workspaces (`name -> path`), used as Hermes' working folder. Never a free path. |
| One way only | The bridge only receives calls. Hermes gets no Claude login, API key or token, and Claude is never added to Hermes as a provider or as an MCP server in its `mcp_servers`. |
| No dangerous commands unattended | Keep `approvals.single_query_mode: deny` (default). Never `--yolo`, never `approvals.mode: off`. Optional `approvals.deny` globs, e.g. `"git push --force*"`. Hermes already refuses `gh pr merge` and pushes to main/master in unattended deny contexts. |
| Writes stay in the repo | Optional `HERMES_WRITE_SAFE_ROOT` limits `write_file`/`patch` to listed prefixes. Note the terminal tool is not limited by it, and the docs warn it can block writes to Hermes's own state. Treat it as a later tightening. |
| No secrets in devlogs | Devlog text goes to Claude through `read_devlog`. The devlog skill should never write tokens, keys or `.env` contents; the bridge redacts obvious patterns as a backup. Hermes's session database stores commands as executed, so the bridge never exposes it. |
| Cost | `max_turns` per run, a wall-clock time limit, `max_concurrent_tasks` (default 1) and `daily_task_cap` (default 20). |
| Profiles | `start_task` accepts only names in `[hermes] profiles`, one per task. Each profile has its own approval config, so check them. |

## 5. What you fill in or decide

Decided 2026-12-12: one-shot (Option A) now, API server (Option B) as a later upgrade; the
allowlist starts with only two repos, `repo-a` and `repo-b`, to keep the blast radius small.

Built 2026-12-16, with defaults you can change in `config.toml`:

| Setting | Default | Key |
|---|---|---|
| Max turns per run | Hermes' own | `max_turns` |
| Time limit per run | 60 minutes | `task_timeout_minutes` |
| Tasks at once | 1 | `max_concurrent_tasks` |
| Tasks per day | 20 | `daily_task_cap` |
| Profiles | none: the `profile` argument is refused | `profiles`, `default_profile` |
| Non-repo targets | none | `[workspaces]` |
| Bearer token | off | `[auth]` |

Still yours to fill in or decide:

1. The paths for the two allowed repos (`[repos]` in `config.toml`), and any workspaces.
2. `<REPO_DEVLOG_RELPATH>`, `<GLOBAL_DEVLOG_PATH>`, `<DIGEST_PATH>` and the entry format (or let
   Hermes report them via the setup prompt). The bridge reads `devlog_file` in each repo.
3. Whether to allow a dedicated profile (for example `claude-bridge`) with its own toolsets and
   approval settings. It isolates the bridge but is one more config to keep in sync, and every
   allowed profile needs `approvals.single_query_mode: deny`.
4. Whether to turn on the bearer token.

## 6. Confirmed and not confirmed

Checked on 2026-12-16 against the `--help` text and source of a v0.22.5 install on a development
machine, without running a task. Your Pi runs v1.0.0 (2026.9.24), and its `chat --help` lists
`--in DIR`; the rest is assumed to match:

- `chat` has `--query-file`, `--oneshot`, `-Q`, `--format {text,stream-json}`, `--max-turns`,
  `--source`, `--in`; `-p` is read from anywhere on the command line.
- On the Pi (v1.0.0), the gateway rejects any `--source` outside its own list (`acp`, `cli`,
  `gui`, `oneshot`, `tui`, `tool`) with "Gateway does not support source". `--source tool`
  works and keeps the sessions out of human session pickers. Bridge sessions can't be told apart
  from other `tool` sessions by source; use the session ids in `task_result`.
- The event names and fields listed in section 2. The session id is on `system` and `result`, and
  as a `session_id:` line on stderr.
- SIGINT to `hermes chat` does **not** stop the turn: the client detaches, prints "Detached;
  accepted work continues at the gateway." on stderr, writes a `result` with exit code 130 and
  exits. Confirmed on the Pi (v1.0.0, 2026-12-16): after `cancel_task` the turn's tool command was
  still running under the gateway. `/stop` in the session is the only stop.
- `hermes -z` sets `HERMES_YOLO_MODE=1` and `HERMES_ACCEPT_HOOKS=1` itself.
- `chat` also has `--run-budget SECONDS`, Hermes' own wall-clock budget. The bridge enforces its
  own limit and doesn't use it.

Confirmed on the Pi (v1.0.0, 2026-12-16), through the bridge:

- A run end to end: stream-json output, `--in` puts Hermes in the target folder, and
  `task_result` gets `result_text`, `session_id`, `tool_uses`, `tokens` and `duration_ms`.
- The turn runs in the gateway, and cancel only detaches (above). An interrupted run's `result`
  reports 0 tokens, and the interrupted tool call has no `tool_result`.

Still not confirmed:

- That the rest of v1.0.0 behaves like the above.
- The time limit and a server shutdown with a task running (expected: reason `detached`).
- How a command blocked by `single_query_mode: deny` shows up in the events.
- Where your devlog skill writes and in what format.

## Audit

With `[audit]` set, the bridge keeps an append-only, hash-chained record of every tool
call and every Hermes run it starts, stops or finishes (`server-py/README.md`, "Audit
log"). It joins to each run's own files under `runs/<task_id>/` by `task_id`. Hermes keeps
its own session history and logs (`hermes sessions export`, `hermes logs`; see the
Sessions and CLI pages below), which the bridge neither reads nor changes.

## Sources

- CLI commands: https://hermesagent.com/docs/reference/cli-commands
- Programmatic integration: https://hermesagent.com/docs/developer-guide/programmatic-integration
- API server: https://hermesagent.com/docs/user-guide/features/api-server
- Sessions: https://hermesagent.com/docs/user-guide/sessions
- Security (approvals, allowlists, write guard): https://hermesagent.com/docs/user-guide/security
- Messaging / gateway service: https://hermesagent.com/docs/user-guide/messaging
- Docs index: https://hermesagent.com/docs/llms.txt
