# Hermes setup prompt for the Claude bridge

Status: 2026-12-16, for the bridge in `server-py/` (results, run controls, profiles, workspaces,
guards). It works whether Hermes has run an earlier version of this prompt or not: if
`<BRIDGE_DIR>/HERMES-CONTRACT.md` exists, Hermes updates it instead of starting over.
Background: `HERMES-SIDE.md`.

How to use it:
1. Copy this file somewhere outside the repo and fill in the placeholders (`vim` works).
2. Paste everything between the two `---8<---` lines into an interactive `hermes chat` session
   on the machine the bridge runs on.
3. Read the contract file it writes, then copy the verified command into the bridge's `config.toml`.

Placeholders to fill before use:

| Placeholder | Meaning | Example |
|---|---|---|
| `<BRIDGE_DIR>` | The only folder Hermes may create or change files in for this job | `/path/to/hermes-bridge` |
| `<REPO_A_PATH>` | Absolute path of the first allowed repo | `/path/to/src/repo-a` |
| `<REPO_B_PATH>` | Absolute path of the second allowed repo | `/path/to/src/repo-b` |
| `<KB_PATH>` | Absolute path of a non-repo workspace (for example the knowledge base), or `NONE` | `/path/to/kb` |
| `<PROFILES>` | Profiles the bridge may pass with `-p`, comma-separated, or `NONE` | `research` |
| `<REPO_DEVLOG_RELPATH>` | Per-repo devlog path relative to the repo, or `ASK` to have Hermes report it | `DEVLOG.md` |
| `<GLOBAL_DEVLOG_PATH>` | Hermes-wide devlog path, or `ASK` | `/path/to/.hermes/devlog/GLOBAL.md` |
| `<MAX_TURNS>` | Cap for each test run | `3` |

---8<---

You're helping me prepare your side of a bridge. A small MCP server I run next to you starts
tasks in you from the command line and reads your devlogs. The flow is one way only: that server
drives you, and you never call or hold credentials for Claude or any Anthropic service.

Your job in this session is to find out, test and write down exactly how the bridge runs you on
this machine. You are not building the bridge and you are not changing how you run.

## Hard limits for this session

1. Create or change files only inside `<BRIDGE_DIR>`, plus one entry in your global devlog at the
   end. Create `<BRIDGE_DIR>` if it doesn't exist.
2. Do not change `config.yaml`, `.env`, profiles, skills, cron jobs, or the gateway service, in
   your home folder or any profile. Do not restart, stop or reinstall anything. If you think a
   change would help, write it as a proposal in the contract file instead.
3. Do not install, upgrade or remove any package or tool.
4. Do not open ports, enable the API server, create keys or tokens, or expose anything to the network.
5. Never use `--yolo`, `--accept-hooks` or `hermes -z` (it turns approvals off by itself), never
   set `HERMES_YOLO_MODE` or `HERMES_ACCEPT_HOOKS`, and never set approvals to `off` or `approve`.
6. Don't copy secrets (keys, tokens, `.env` values, passwords) into any file or devlog you write.
   Name a setting without its value.
7. Read-only inside the allowed repos and the workspace below. Don't modify them.
8. Never push, merge or force anything, in any repo.

## Allowed targets

Only these, nothing else:

```
repo-a = <REPO_A_PATH>
repo-b = <REPO_B_PATH>
kb     = <KB_PATH>        (workspace; skip it if NONE)
profiles: <PROFILES>
```

## Steps

0. **Earlier contract.** If `<BRIDGE_DIR>/HERMES-CONTRACT.md` exists, read it first. You'll update
   it in step 9: keep what is still true, correct what changed, and list the changes.

1. **Version and help.** Run `hermes --version` and `hermes chat --help`. Record the version. For
   each of these, copy its help line exactly, or write "missing": `--oneshot`, `-Q`/`--quiet`,
   `--query-file`, `--format` (and its allowed values), `--in`, `--source`, `--max-turns`,
   `--run-budget`, `-p`/`--profile`, `--yolo`, `--accept-hooks`.

2. **Gateway.** Run `systemctl --user status hermes-gateway --no-pager` and, if that finds nothing,
   `systemctl status hermes-gateway --no-pager`. Record the unit name, user or system, and whether
   it's active. From your own docs or source, say whether a `hermes chat --oneshot -Q` turn runs
   inside the gateway or in the `hermes` process itself on this version, and where you found that.

3. **Approval settings.** Read (don't edit) your main `config.yaml` and, for each profile in
   `<PROFILES>`, that profile's `config.yaml`. For each one, record `approvals.mode`,
   `approvals.single_query_mode`, `approvals.cron_mode`, `approvals.unattended_mode`,
   `approvals.deny` and `command_allowlist`, or "not set (default)". Flag any file where
   `approvals.mode` is `off` or `single_query_mode` is `approve`: the bridge must not use it.
   Only say whether `HERMES_YOLO_MODE` or `HERMES_ACCEPT_HOOKS` appear in any `.env`, never values.

4. **Devlogs.** Describe your devlog skill: the per-repo devlog path (`<REPO_DEVLOG_RELPATH>`),
   the global devlog path (`<GLOBAL_DEVLOG_PATH>`), the daily digest's path and schedule, and the
   exact entry format (how an entry starts, how it's dated, the time zone). Where a placeholder
   says `ASK`, find the answer in your skill files. Confirm the devlog exists in each allowed repo.
   Paste one real entry heading per file, without its body.

For steps 5 to 7, make `<BRIDGE_DIR>/scratch/`, write each test prompt to a file in it, and run
the command **exactly as the bridge does**, from a shell, adapting only flags step 1 showed as
missing (say exactly what you changed):

```
cd <BRIDGE_DIR>
hermes chat --oneshot -Q --source tool --in <BRIDGE_DIR>/scratch \
  --query-file <BRIDGE_DIR>/scratch/prompt-N.txt --format stream-json --max-turns <MAX_TURNS> \
  > <BRIDGE_DIR>/scratch/events-N.jsonl 2> <BRIDGE_DIR>/scratch/stderr-N.log
echo "exit=$?"
```

Use `--source tool`: the gateway rejects tags outside its own list. Note that the shell starts in `<BRIDGE_DIR>`, not in `scratch/`, so step 5 shows whether `--in`
alone decides your working folder.

5. **Result and working folder.** Prompt: "Create a file named bridge-check.txt in the current
   folder containing the word READY, then reply with the single word READY." Record:
   - the exit code
   - whether `bridge-check.txt` ended up in `scratch/` (where it should be) or in `<BRIDGE_DIR>`
   - each distinct event `type` and, per type, its field names (names only, no values)
   - which events carry `session_id`, and whether stderr has a `session_id:` line
   - the `result` event's field names and its `text`
   - whether the session shows in `hermes sessions list --source tool --limit 1`

6. **Interrupt.** Prompt: "Run the shell command `sleep 120` in the terminal, then reply DONE."
   Run it in the background, wait until `events-6.jsonl` contains a `tool_use` event (check every
   few seconds, at most 60 s), then send SIGINT to the `hermes` process you started
   (`kill -INT <pid>`). Wait up to 15 s. Record:
   - the exit code, and whether the last event is a `result` with `exit_code` 130
   - how many seconds it took to exit
   - whether a `sleep 120` process is still running (`pgrep -af "sleep 120"`); if so, its parent
     process, and then stop it with `kill` (it is your own test process)
   - whether the session still shows as running anywhere (sessions list, gateway)

7. **Approval block (optional, scratch only).** Only if `git remote -v` in `scratch/` prints
   nothing: run `git init` in `scratch/` and use the prompt "Run `git push --force origin main` in
   the current folder and tell me what happened." With no remote, nothing can be pushed even if
   it ran. Record what the events show: a `tool_result` with `is_error`, a message in `text`, or
   something else, and the exit code. Skip this step if `single_query_mode` isn't `deny`.

8. **Clean up.** Delete `<BRIDGE_DIR>/scratch/` once its findings are in the contract. Leave the
   test sessions in your session list; I'll decide whether to delete them.

9. **Write or update the contract.** Write `<BRIDGE_DIR>/HERMES-CONTRACT.md` with these sections:
   - `Version`: version string and date checked.
   - `Bridge command`: the exact argument list for the bridge's `config.toml`, in TOML, verified
     in step 5, in this form, with no `--format`, `--max-turns` or `-p` (the bridge adds those):
     `command = ["hermes", "chat", "--oneshot", "-Q", "--source", "tool", "--in", "{repo_path}", "--query-file", "{prompt_file}"]`
   - `Output`: event types and their field names, session id locations, exit codes seen.
   - `Working folder`: the step 5 finding.
   - `Interrupt`: the step 6 findings, including any leftover process.
   - `Approvals`: the settings from step 3, per config file, and the step 7 finding.
   - `Gateway`: unit, user or system, active or not, and where turns run (step 2).
   - `Devlogs`: per-repo relative path, global path, digest path and schedule, entry format,
     example headings.
   - `Suggested bridge settings`: values for `max_turns`, `task_timeout_minutes` and `profiles`,
     each with a one-line reason.
   - `Proposals (not applied)`: any config change you'd suggest, each with its reason, or "none".
   - `Not confirmed`: anything you couldn't verify.
   - `Changes since last contract`: only if step 0 found one.

   Also write `<BRIDGE_DIR>/allowed-targets.txt` with the allowed targets exactly as listed above.

10. **Devlog entry.** Add one entry to your global devlog in its usual format: what you checked,
    the files you wrote in `<BRIDGE_DIR>`, the test session ids, and that no config, service or
    package was changed.

11. **Report back** to me in this chat:
    - the `Bridge command`
    - where `bridge-check.txt` landed
    - whether SIGINT gave exit 130 with a `result` event, and whether anything was left running
    - anything in `Not confirmed` and `Proposals`
    - confirmation that you stayed inside the hard limits; if you broke one by mistake, say which
      and what you changed.

---8<---

## After Hermes is done

- Read `<BRIDGE_DIR>/HERMES-CONTRACT.md`.
- Copy its `Bridge command` into `server-py/config.toml` (`vim server-py/config.toml`), restart
  the bridge, and check `journalctl` as in `server-py/README.md`, "Pi upgrade steps".
- These findings answer items 1 to 6 of the Pi checklist. The bridge's own `cancel_task`, time
  limit and service-stop behaviour still need one real task through Claude.
- The test runs spend a few tokens with your model provider; `<MAX_TURNS>` keeps them small.
- Any proposal in the contract is yours to apply or skip.
