# Hermes setup prompt for the Claude bridge

Status: draft, 2026-12-12. Review it, fill in the placeholders, then paste everything between the
two `---8<---` lines into an interactive `hermes chat` session. Background: `HERMES-SIDE.md`.

Placeholders to fill before use:

| Placeholder | Meaning | Example |
|---|---|---|
| `<BRIDGE_DIR>` | The only folder Hermes may create or change files in for this job | `/path/to/hermes-bridge` |
| `<REPO_A_PATH>` | Absolute path of the first allowed repo | `/srv/src/repo-a` |
| `<REPO_B_PATH>` | Absolute path of the second allowed repo | `/path/to/src/repo-b` |
| `<REPO_DEVLOG_RELPATH>` | Per-repo devlog path relative to the repo, or `ASK` to have Hermes report it | `DEVLOG.md` |
| `<GLOBAL_DEVLOG_PATH>` | Hermes-wide devlog path, or `ASK` | `/path/to/.hermes/devlog/GLOBAL.md` |
| `<MAX_TURNS>` | Cap for the test run | `3` |

---8<---

You're helping me prepare your side of a bridge. A small MCP server I'll run next to you will start
tasks in you from the command line and read your devlogs. The flow is one way only: that server
drives you, and you never call or hold credentials for Claude or any Anthropic service.

Your job in this session is to find out, verify and write down how you can be run headlessly on this
machine. You are not building the bridge and you are not changing how you run.

## Hard limits for this session

1. Create or change files only inside `<BRIDGE_DIR>`, plus one entry in your global devlog at the
   end. Create `<BRIDGE_DIR>` if it doesn't exist.
2. Do not change `~/.hermes/config.yaml`, `~/.hermes/.env`, profiles, skills, cron jobs, or the
   `hermes-gateway` systemd service. Do not restart, stop or reinstall anything. If you think a
   change would help, write it as a proposal in the contract file instead.
3. Do not install, upgrade or remove any package or tool.
4. Do not open ports, enable the API server, create keys or tokens, or expose anything to the network.
5. Never use `--yolo` and never set approvals to `off` or `approve`.
6. Don't copy secrets (keys, tokens, `.env` values, passwords) into any file or devlog you write.
   Name a setting without its value.
7. Read-only inside the allowed repos below. Don't modify them.

## Allowed repos

Only these two, nothing else:

```
repo-a = <REPO_A_PATH>
repo-b = <REPO_B_PATH>
```

## Steps

1. **Version and help.** Run `hermes --version`, `hermes chat --help` and `hermes --help`. Record
   the version, and whether these exist on this version: `--oneshot`, `-Q`/`--quiet`, `-q`/`--query`,
   `--query-file` (and `-` for stdin), `--format stream-json`, `--in`, `--source`, `--max-turns`,
   `-p`/`--profile`, and `hermes -z`. Copy each flag's help line exactly.

2. **How you run here.** Run `systemctl --user status hermes-gateway --no-pager` and, if that finds
   nothing, `systemctl status hermes-gateway --no-pager`. Record whether it's a user or system
   unit and whether it's active. Don't change it.

3. **Approval settings.** Read (don't edit) `~/.hermes/config.yaml` and record the values of
   `approvals.mode`, `approvals.single_query_mode`, `approvals.cron_mode`,
   `approvals.unattended_mode`, `approvals.deny` and `command_allowlist`, or "not set (default)".
   Note whether `gateway.api_server.enabled` is set. Never copy values from `.env`; only say whether
   `API_SERVER_ENABLED` appears there.

4. **Devlogs.** Describe your devlog and knowledge-base skill: the per-repo devlog path
   (`<REPO_DEVLOG_RELPATH>`), the global devlog path (`<GLOBAL_DEVLOG_PATH>`), the daily digest's
   output path and schedule, and the exact entry format (how an entry starts, how it's dated, the
   time zone). Where a placeholder says `ASK`, find the answer from your skill files. Confirm each
   path exists for every allowed repo. Paste one short real entry heading per file as an example,
   without its body.

5. **Test run.** Only if step 1 showed `--oneshot` (or `-Q`), `--format stream-json` and `--in`
   exist: make `<BRIDGE_DIR>/scratch/` and run, from a shell,

   ```
   echo "Reply with the single word READY and do nothing else." | \
     hermes chat --oneshot -Q --format stream-json --source claude-bridge-test \
       --in <BRIDGE_DIR>/scratch --max-turns <MAX_TURNS> --query-file - \
       > <BRIDGE_DIR>/scratch/test-events.jsonl 2> <BRIDGE_DIR>/scratch/test-stderr.log
   echo "exit=$?"
   ```

   If a flag is missing, adapt to the closest documented equivalent on this version (for example
   `-q "..."` in place of `--query-file -`; never `hermes -z`, which turns approvals off), say
   exactly what you used, and skip
   stream-json parts that don't apply. Then record: the exit code; each distinct event `type`
   seen; which field in which event holds the session id; what the final `result` event looks
   like (field names only, plus the text); and whether the session shows up in
   `hermes sessions list --source claude-bridge-test --limit 1`.

6. **Approval behaviour (no test).** From your own docs or help, write what a one-shot run does
   when it hits a command that needs approval under the current `single_query_mode`, and what that
   looks like in stream-json if documented. Don't trigger one.

7. **Write the contract.** Create `<BRIDGE_DIR>/HERMES-CONTRACT.md` with these sections:
   - `Version`: version string and date.
   - `Start command`: the exact command line the bridge should use, verified in step 5, with
     `{REPO_PATH}`, `{MAX_TURNS}` and the prompt on stdin as the only variables.
   - `Output`: event types, the session id field, the completion signal, exit codes seen.
   - `Status lookups`: commands that work here to find a session (`hermes sessions list ...`).
   - `Devlogs`: per-repo relative path, global path, digest path and schedule, entry format,
     example headings.
   - `Approvals`: the settings from step 3 and the behaviour from step 6.
   - `Service`: unit name, user or system, active or not.
   - `Proposals (not applied)`: any config change you'd suggest, each with its reason. Leave empty
     if none.
   - `Not confirmed`: anything you couldn't verify.

   Also write `<BRIDGE_DIR>/allowed-repos.txt` with the allowed repos exactly as listed above.

8. **Clean up.** Delete `<BRIDGE_DIR>/scratch/` once its findings are in the contract. Leave the
   test session in your session list; I'll decide whether to delete it.

9. **Devlog entry.** Add one entry to your global devlog in its usual format: what you checked,
   the two files you wrote in `<BRIDGE_DIR>`, the test session's id, and that no config, service or
   package was changed.

10. **Report back** to me in this chat: the contract's `Start command`, anything in
    `Not confirmed` and `Proposals`, and confirm you stayed inside the hard limits. If you broke one
    by mistake, say which and what you changed.

---8<---

## After Hermes is done

- Read `<BRIDGE_DIR>/HERMES-CONTRACT.md`. The bridge's config takes its start command, output
  fields and devlog paths from there.
- The test run spends a few tokens with your model provider; `<MAX_TURNS>` keeps it small.
- Any proposal in the contract is yours to apply or skip.
