# Overnight Hermes batch: bridge research

Four research tasks for Hermes, run one after another as one-shots. Each records its findings in
Hermes's own knowledge base through its knowledge-base skill (`KB_SKILL`). Nothing here has been run.

| File | Asks Hermes to find out |
|---|---|
| `prompts/01-authelia-rfc8707.md` | Whether Authelia honours the RFC 8707 `resource` parameter and sets `aud` to the MCP URL |
| `prompts/02-claude-desktop-remote-mcp.md` | How Claude Desktop on a desktop PC reaches a remote MCP server: native connectors and `mcp-remote` flags |
| `prompts/03-authelia-host.md` | Installing and tuning Authelia on a small, low-memory Linux host, and checking the config template (copied in) |
| `prompts/04-tailscale-acl.md` | A Tailscale policy that lets only one client device reach the bridge port |

## Limits built in

- Research writes go only to the Hermes knowledge base (`KB_PATH`), plus Hermes's usual entry in
  its Hermes-wide devlog. The bridge's allowed repos aren't touched by these tasks.
- No pushes, installs, sudo, or changes to Hermes config, skills, cron or the systemd service.
- About 40 tool calls per task, and the script stops any task after 45 minutes.
- Every claim has to come with a quoted line and its source URL, or be marked UNVERIFIED.

## Before you run it

1. Read the four prompts and `run-overnight.sh`.
2. Copy the `overnight/` folder to the Hermes machine.
3. Dry run, which only prints what it would do:

   ```
   KB_PATH=/abs/path/to/hermes/kb KB_SKILL=/my-kb-skill bash run-overnight.sh --dry-run
   ```

4. Real run, for example in `tmux` or with `nohup` so it survives you logging out:

   ```
   KB_PATH=/abs/path/to/hermes/kb KB_SKILL=/my-kb-skill nohup bash run-overnight.sh > ~/hermes-overnight.out 2>&1 &
   ```

Optional settings: `TIMEOUT_MIN` (default 45), `MAX_TURNS` (adds `--max-turns` if your version
has it), `LOG_ROOT` (default `~/hermes-overnight`), `HERMES_ARGS` (default `chat --oneshot`).

If the KB folder is a git repo, the script needs it clean, makes one local branch per task
(`overnight/<run id>-<task>`), commits anything left over on that branch and switches back. If it
isn't a git repo, the script lists the files each task changed.

## In the morning

1. Open `~/hermes-overnight/<run id>/summary.md`: one line per task with exit code, minutes and
   what changed in the KB. Exit 124 or 137 means the timeout stopped it.
2. For each task, its folder holds `output.log` (Hermes's final answer, which starts with the KB
   entry's path), `stderr.log`, and `changed-files.txt` or `git.log`.
3. Read each KB entry. Check the quoted lines against their links, and look at anything marked
   UNVERIFIED and the Open questions.
4. If the KB is git: `git -C "$KB_PATH" log --oneline main..overnight/<run id>-<task>` per branch,
   then merge what you keep and delete the rest yourself. Replace `main` with your branch name.
5. Read the Hermes-wide devlog entries for what failed.

Bring the findings back here and we'll fold them into the bridge design.
