# Task: does Authelia honour the RFC 8707 `resource` parameter?

Task: `{{TASK}}`. Writes to: your knowledge base at `{{KB_PATH}}`, through `{{KB_SKILL}}`.

## Goal

Claude's custom connectors send the OAuth 2.0 `resource` parameter (RFC 8707, "Resource
Indicators") on the authorization and token requests, set to the MCP server's URL, for example
`https://mcp.example.com/mcp`. The MCP server then rejects any access token whose `aud` claim isn't
that exact URL. I plan to use Authelia as the authorization server, with a pre-registered public
client, PKCE S256, JWT access tokens (`access_token_signed_response_alg: ES256`),
`audience: ['<MCP_URL>']` and `requested_audience_mode: explicit`.

Find out, from Authelia's own docs, source code and issue tracker:

1. Does Authelia read the `resource` parameter at all (authorize request, token request, refresh)?
   Since which version? Quote the docs or code.
2. If it does, does the issued access token's `aud` become that resource URL? Does it require the
   URL to be listed in the client's `audience`?
3. If it doesn't, does `requested_audience_mode: explicit` still put the client's audience into
   `aud` when the client only sends `resource` (not `audience`)? What does `implicit` do?
4. Is there an open issue or pull request about RFC 8707 support? Quote its title, status and date.
5. Which Authelia version is current, and does its release notes mention resource indicators?

Done when each of the five has an answer with a quoted source, or is marked UNVERIFIED with what
you searched.

Useful starting points (search for them, don't assume the URLs): authelia.com OpenID Connect
client and provider configuration pages, the authelia/authelia GitHub repo (search the code for
`resource` and `audience`), and RFC 8707 itself on rfc-editor.org.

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
