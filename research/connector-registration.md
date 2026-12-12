# How Claude custom connectors register OAuth clients

Checked 2026-12-12 against Anthropic's connector docs (stored copies dated Oct 2026) and the MCP spec.

## Answer

Claude custom connectors accept all three registration methods today: Claude's own Client ID
Metadata Document (CIMD, the recommended option), Dynamic Client Registration (DCR), and a
pre-registered client ID (secret optional) entered when you add the connector. So no candidate
auth server is ruled out by registration alone: Ory Hydra, Zitadel, Keycloak, Authelia and Dex all
work through pre-registration even with DCR off. What can rule one out is the rest of the flow:
S256 PKCE, the RFC 8707 `resource` parameter, refresh-token rotation and fast endpoints.

## Details

| Question | Finding | Source |
|---|---|---|
| Registration methods | Add custom connector dialog offers: "Use Claude's published identity" (CIMD, recommended), "Register automatically" (DCR), "Use your own OAuth client" (client ID, secret only if your AS needs it). | add-unlisted, authentication |
| Order Claude tries | Org/admin-entered client first, then CIMD, then DCR. CIMD is chosen only if AS metadata has `client_id_metadata_document_supported: true` AND `"none"` in `token_endpoint_auth_methods_supported` (CIMD client is a public client). Otherwise falls back to DCR (`registration_endpoint`). | authentication |
| Static bearer token / API key | "Request headers" auth exists but is beta for a limited set of organizations. If the dialog has no Request headers section, you don't have it. Don't design around it. | add-unlisted |
| No auth | Supported ("No sign-in"). | authentication |
| Redirect URI (claude.ai web, Desktop, mobile, Cowork) | `https://claude.ai/api/mcp/auth_callback` | authentication |
| Redirect URI (Claude Code) | Loopback `http://localhost:<any port>/callback` and `http://127.0.0.1:<any port>/callback`, via Claude Code's own CIMD. Match ignoring the port. | authentication |
| RFC 8707 `resource` | Sent on both authorization and token requests, set to the canonical MCP server URL (lowercase scheme/host, path kept, no trailing slash, no default port). Tokens should carry that audience and the MCP server should check `aud`. | troubleshooting |
| PKCE | Always S256. AS should advertise `code_challenge_methods_supported: ["S256"]`. | authentication |
| Discovery | Unauthenticated request must get `401` with `WWW-Authenticate: Bearer resource_metadata="..."` (a header on a `200` is ignored). PRM (RFC 9728) `resource` must equal the URL entered in Claude; only the first `authorization_servers` entry is used. AS metadata via RFC 8414 or OIDC discovery. | authentication, lazy-authentication |
| Scopes | Taken from `scope` in the 401 header, else PRM `scopes_supported`; `offline_access` added if the AS lists it. 403 + `insufficient_scope` triggers step-up. | authentication, lazy-authentication |
| Token endpoint | Must accept `application/x-www-form-urlencoded`; refresh errors must be `invalid_grant`; rotate refresh tokens for public clients. Timeouts: 10 s discovery/registration/token, 30 s refresh. | authentication |
| Not supported | `client_credentials` (machine-to-machine) grant. | authentication |
| Network | HTTPS on port 443 only. Hostname must have a public IPv4 A record, every address globally routable (no private, CGNAT 100.64/10, IPv6-only). No redirect to another host (Authorization header is dropped). Traffic comes from `160.79.104.0/21`; the AS host must be reachable from there too. | support article, troubleshooting, authentication |
| Spec revision | Anthropic's docs link MCP spec 2025-11-25 throughout; no supported protocol version is stated outright. MCP spec latest (2026-07-28) marks DCR deprecated, priority: pre-registered, then CIMD, then DCR. | authentication, MCP spec |
| Changing auth later | Can't edit auth settings on an existing connector; remove and re-add. | add-unlisted |

## Couldn't find

- The URL of Claude's hosted CIMD for claude.ai (only Claude Code's is published: `https://claude.ai/oauth/claude-code-client-metadata`).
- How Authelia, Dex and Casdoor handle the `resource` parameter (only Hydra, Keycloak and Zitadel checked, below).

## How Hydra, Keycloak and Zitadel handle the `resource` parameter (checked 2026-12-12)

Claude sends `resource=<canonical MCP URL>` (e.g. `https://hermes.example.net/mcp`, no trailing
slash, lowercase host) on the authorization and token requests. Each server must accept it and put
that URL (or something the bridge can check) in the token's `aud`.

| | Ory Hydra | Keycloak | Zitadel |
|---|---|---|---|
| Accepts `resource` | Yes (RFC 8707), off by default on self-hosted. Enable `feature_flags.resource_indicators_enabled: true` (env `FEATURE_FLAGS_RESOURCE_INDICATORS_ENABLED=true`). Ignored while off. | Yes, experimental. Start with `--features=resource-indicators`. Without the flag it ignores `resource`. | No. Authorization requests don't use it for the audience; Token Exchange rejects it with `invalid_target`. RFC 8707 support is an open feature request (issue #12710, stored copy from Sep 2026). |
| Sets `aud` to the MCP URL | Yes, from the granted resources. | Yes: `aud` holds only the `resource` value, when it matches the MCP server client's configured `resource_url`. | Not from `resource`. Extra audiences come from a reserved scope `urn:zitadel:iam:org:project:id:{projectId}:aud`, so `aud` is a project ID, not the URL. |
| Config | Put the exact MCP URL in the client's `audience` allow list. Your consent app must grant at least one requested resource (copying `requested_access_token_audience` isn't enough, since it leaves out resources). | Create a client for the MCP server with `resource_url` set (Admin REST API or realm import) and an Audience mapper on Claude's client. Fallback without the flag: an optional client scope (e.g. `mcp:tools`) with an Audience mapper whose custom audience is the MCP URL, and put `scope="mcp:tools"` in the bridge's 401 header so Claude asks for it. | Advertise the reserved `:aud` scope (in the 401 `scope` or PRM `scopes_supported`) so Claude requests it, and have the bridge check `aud` contains the project ID instead of the URL. Claude's `resource` is ignored, not rejected. |
| Gotchas | Exact, case-sensitive match only; mismatch gives `invalid_target`. Refresh fails with `invalid_request` if the audience is later removed from the allow list. Hydra has no login/consent UI of its own: you write it, including the resource grant. | Feature is experimental and may change. Exact match; mismatch gives `invalid_target`, and the token request's `resource` must match the authorization request's. Its MCP guide (CIMD is also experimental, `--features=cimd`) notes Claude Desktop and Claude Code CIMD profiles conflict unless combined. Java. | Works only through the scope workaround, which is Zitadel-specific and less standard. AGPL v3. |

Easiest on this point: Keycloak, which has an MCP-specific guide and a non-experimental fallback.
Hydra is close behind and fits Go, but needs the flag, an exact allow-list entry and your own
consent app. Zitadel needs a workaround.

Sources:
- https://www.ory.com/docs/hydra/guides/audiences (last updated Dec 11, 2026)
- https://www.keycloak.org/securing-apps/mcp-authz-server (current docs, 26.8.x listed)
- https://github.com/zitadel/zitadel/issues/12710 (stored copy, Sep 27 2026; issue state not shown)

## Sources

- https://claude.com/docs/connectors/building/authentication
- https://claude.com/docs/connectors/custom/remote-mcp (add-unlisted)
- https://claude.com/docs/connectors/building/lazy-authentication
- https://claude.com/docs/connectors/building/troubleshooting
- https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp
- https://modelcontextprotocol.io/specification/latest/basic/authorization/client-registration
