# hermes-mcp-bridge

A small MCP server that lets Claude drive a self-hosted Hermes Agent. It only ever works one
way: Claude starts and checks Hermes tasks. Hermes never drives Claude, and no Claude login is
ever given to Hermes.

Status: early prototype. The server runs against a fake backend or a one-shot Hermes runner.
No full task has been run against a real Hermes install yet.

## How it fits together

- Claude Desktop reaches the bridge over a private network (for example Tailscale) through
  `mcp-remote`. Nothing is exposed to the public internet for now.
- The bridge (Python, MCP SDK 2.x, Streamable HTTP) runs on the same machine as Hermes.
  Its tools start a task, check it, get its result, list recent tasks, cancel one, and read a
  repo's devlog.
- Only repos and workspaces listed in `config.toml` can be handed to Hermes (an allowlist, to
  keep the blast radius small). Runs are limited in number and time, and the server refuses a
  command that turns Hermes' approvals off.
- An optional bearer token protects the port. It's off by default.
- Authelia templates are kept for a later public connector with OAuth 2.1 and RFC 8707.

## Layout

| Path | What's there |
|---|---|
| `server-py/` | The MCP server, its config example and tests |
| `deploy/authelia/` | Authelia config templates and a secrets generator to review before running |
| `docs/` | The Hermes-side setup notes and a self-setup prompt for Hermes |
| `overnight/` | Research prompts and a script for unattended Hermes one-shot runs |
| `research/` | Notes on how Claude custom connectors register and authenticate |

The full design doc is kept in Claude, not in this repo.

## Quick start

```
cd server-py
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp config.example.toml config.toml   # then fill in your repo paths
python3 -m hermes_bridge.server      # listens on 127.0.0.1:8000/mcp
python3 -m unittest                  # or: pytest
```

## Secrets

Real config and secrets stay on your machine. `config.toml`, Authelia's `configuration.yml`,
`secrets.env`, the secrets folder, the users database, SQLite files, keys, run folders and logs
are all git-ignored. Only templates and `*.example` files are committed.
