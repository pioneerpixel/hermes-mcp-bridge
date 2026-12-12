# Task: Tailscale policy so only one client device can reach the bridge port

Task: `{{TASK}}`. Writes to: your knowledge base at `{{KB_PATH}}`, through `{{KB_SKILL}}`.

## Goal

Before anything is public, I want Claude Desktop on one client device to reach an MCP bridge on this
machine over Tailscale, and nothing else on the tailnet to reach that port. Find, from
Tailscale's own docs:

1. The current recommended policy syntax for this: `grants` or the older `acls`. Which is current,
   and are both still supported? Quote the docs.
2. A policy snippet that allows only device `<CLIENT_DEVICE>` (or a tag on it) to reach
   `<BRIDGE_DEVICE>` on TCP port `<BRIDGE_PORT>`, and nothing else to that port. Show how tags,
   `tagOwners` and hosts would be used, with placeholders only.
3. How the default "allow all" policy interacts with this (what must be removed for it to be
   restrictive).
4. How to test the policy before applying it (policy tests block, `tailscale ping`, or similar).
5. Whether Tailscale Serve or Funnel would be involved, and the difference (Funnel makes a port
   public on the internet; note it but don't recommend it for this step).

Done when 1 to 4 have quoted sources and the snippet uses placeholders only.

Do not run any `tailscale` command that changes settings. Reading `tailscale status` is fine.

## Rules for this run (no exceptions)

- Write only inside your local knowledge base at `{{KB_PATH}}`, and only through your
  `{{KB_SKILL}}` skill, so the entry follows its usual layout. The one exception is your usual
  entry in the Hermes-wide devlog. Don't write to any repo or anywhere else.
- {{GIT_NOTE}}
- No installs, upgrades or removals. No changes to Hermes config, skills, cron, profiles or any
  systemd service. No sudo.
- Web research uses your own search and page-extraction tools only. Read pages; never submit
  forms, sign in, or post anything.
- Never write secrets, tokens, keys or `.env` contents into any file.
- Cap: about 40 tool calls. If you hit the cap or get stuck, stop, record what you have, and list
  what's missing under Open questions. A partial, honest entry beats a guessed one.

## What the KB entry must contain

Use `{{KB_SKILL}}` for the file name, location and front matter. Tag or file it under
`hermes-bridge`. Inside the entry:

1. A one-paragraph answer up front.
2. Findings: each claim followed by the exact quoted line from the source (as a `>` quote) and the
   source URL. Mark anything you couldn't find a source for as **UNVERIFIED**.
3. Open questions.
4. Sources: every URL you read, with the date you read it ({{DATE}}).

Prefer official docs, specs and source code over blog posts. If sources disagree, quote both.

## When you finish

- Devlog entry: task name `{{TASK}}`, what you did, what failed, open questions, and the KB
  entry's path.
- Your final chat answer: the KB entry's path, then one paragraph with the headline answer and
  whether anything is UNVERIFIED.
