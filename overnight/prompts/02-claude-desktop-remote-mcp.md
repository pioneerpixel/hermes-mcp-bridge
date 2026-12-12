# Task: how Claude Desktop reaches a remote Streamable HTTP MCP server

Task: `{{TASK}}`. Writes to: your knowledge base at `{{KB_PATH}}`, through `{{KB_SKILL}}`.

## Goal

I want Claude Desktop on a desktop PC (`<CLIENT_OS>`) to use an MCP server I host (Streamable HTTP transport,
OAuth 2.1 protected, on a private network first, public later). Find the current, documented ways
to do that:

1. Native remote connectors in Claude Desktop (custom connectors): where they're added, whether
   they work with a server that's only reachable on a private network or VPN, and what auth they
   support. Quote Anthropic's help or docs pages.
2. The `mcp-remote` npm package used as a local stdio-to-remote proxy in
   `claude_desktop_config.json`: current version, the exact config JSON shape on `<CLIENT_OS>`
   (`command`, `args`, how `npx` is called there), and its flags for:
   - sending a static header such as `Authorization: Bearer <token>` (and how it's passed so it
     isn't mangled by the shell's argument quoting),
   - OAuth mode: where it stores tokens, which callback port it uses, how to force a fresh login,
   - transport selection (Streamable HTTP vs SSE) and allowing a self-signed or private-CA HTTPS
     certificate, if supported.
   Quote its README or source for each flag.
3. Any known problems specific to `<CLIENT_OS>` (paths with spaces, `npx.cmd` on Windows, Node version) from the
   package's issues, with dates.

Done when 1 and 2 each have quoted sources and a ready-to-copy example config with placeholders
`<MCP_URL>` and `<TOKEN_ENV_VAR>` (never a real token).

Useful starting points (search, don't assume URLs): the geelen/mcp-remote GitHub repo and its npm
page, the Model Context Protocol docs on connecting remote servers, Anthropic's help center pages on
custom connectors.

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
