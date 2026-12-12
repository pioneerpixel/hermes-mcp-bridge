# Task: Authelia on a small Linux host, checked against my config template

Task: `{{TASK}}`. Writes to: your knowledge base at `{{KB_PATH}}`, through `{{KB_SKILL}}`.

## Goal

I want to run Authelia on this machine (`<HOST_DESCRIPTION>`: fill in the CPU architecture, OS
and storage) as the OAuth authorization server for one user. Find out:

1. Supported install methods for this machine's OS and architecture: official binary release, `.deb` or APT repo, Docker
   image tags (is this architecture published?). Which is recommended, and how is it run under systemd?
   Quote the docs.
2. Memory and CPU use for a single-user setup with sqlite and in-memory sessions. Note that
   argon2 password hashing is memory-heavy: what are the default argon2 parameters, and what do the
   docs recommend for low-memory devices? Quote them.
3. Flash-storage-friendly settings: log level and log destination (journal vs file), sqlite location,
   anything that writes often.
4. Check the template below against the current docs. For each key marked UNCONFIRMED, say
   whether it's correct, and give the right key if not, with a quote. Also check every other key
   name and value you can. Do not write a filled-in config and do not invent secrets.
5. Any known issues specific to this OS or architecture, with dates.

Done when each of 1 to 5 has an answer with quoted sources or is marked UNVERIFIED.

You don't need to install or run Authelia. Do not run `authelia` even if it happens to be installed.

## The template to check (copied verbatim)

```yaml
# Authelia configuration template for hermes-bridge.
# Copy to configuration.yml (git-ignored) and replace every <PLACEHOLDER>.
# Secrets are NOT in this file: they come from files named in secrets.env
# and from the `secret` template function below.
#
# Option names checked against authelia.com docs on 2026-12-12 unless marked
# "UNCONFIRMED". Run `authelia config validate` (or start once) to be sure.
#
# Placeholders:
#   <AUTH_HOST>      host Authelia is served on, e.g. auth.example.com
#   <COOKIE_DOMAIN>  parent domain for the session cookie, e.g. example.com
#   <MCP_URL>        the bridge's exact MCP URL: lowercase host, no trailing
#                    slash, e.g. https://mcp.example.com/mcp. Must match, character
#                    for character, the resource Claude sends (RFC 8707) and the
#                    bridge's resource_server_url.
#   <CLAUDE_CLIENT_ID>  any id you pick (RFC 3986 unreserved chars); type the same
#                    value into Claude's custom connector settings.
#   <SECRETS_DIR>    absolute path of the secrets folder (see generate-secrets.sh)
#   <DATA_DIR>       absolute path for the sqlite DB and notifications file

server:
  address: 'tcp://127.0.0.1:9091/'   # behind your TLS reverse proxy

log:
  level: 'info'

totp:
  issuer: '<AUTH_HOST>'              # UNCONFIRMED key name in current docs

authentication_backend:
  file:                              # one user, file-based (UNCONFIRMED key names)
    path: '<SECRETS_DIR>/users_database.yml'
    password:
      algorithm: 'argon2'

access_control:
  # Nothing is protected by forward-auth; OIDC clients use their own
  # authorization_policy. UNCONFIRMED: whether 'deny' with no rules logs a warning.
  default_policy: 'deny'

session:
  # secret: from AUTHELIA_SESSION_SECRET_FILE (secrets.env)
  # No redis section, so Authelia keeps sessions in memory (local, single node).
  cookies:
    - domain: '<COOKIE_DOMAIN>'
      authelia_url: 'https://<AUTH_HOST>'

storage:
  # encryption_key: from AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE (secrets.env)
  local:                             # sqlite (UNCONFIRMED key names)
    path: '<DATA_DIR>/db.sqlite3'

notifier:
  # One-time codes (e.g. TOTP enrolment) are written here instead of emailed.
  filesystem:                        # UNCONFIRMED key names
    filename: '<DATA_DIR>/notification.txt'

identity_providers:
  oidc:
    # hmac_secret: from AUTHELIA_IDENTITY_PROVIDERS_OIDC_HMAC_SECRET_FILE (secrets.env)
    enforce_pkce: 'always'
    jwks:
      # Authelia requires at least one RSA key with RS256 (used for ID tokens).
      - algorithm: 'RS256'
        use: 'sig'
        key: {{ secret "<SECRETS_DIR>/oidc/jwks/rs256.private.pem" | mindent 10 "|" | msquote }}
      # ECDSA P-256 key used to sign JWT access tokens (ES256).
      - algorithm: 'ES256'
        use: 'sig'
        key: {{ secret "<SECRETS_DIR>/oidc/jwks/es256.private.pem" | mindent 10 "|" | msquote }}
      # Ed25519 ('Ed25519' / deprecated 'EdDSA') appears in the docs' algorithm list,
      # but its key format isn't described there. UNCONFIRMED, so ES256 is used instead.
    clients:
      - client_id: '<CLAUDE_CLIENT_ID>'
        client_name: 'Claude (hermes-bridge)'
        public: true                         # no secret; token_endpoint_auth_method none
        token_endpoint_auth_method: 'none'
        authorization_policy: 'two_factor'   # 'one_factor' is simpler for a first test
        consent_mode: 'explicit'
        require_pkce: true
        pkce_challenge_method: 'S256'
        redirect_uris:
          - 'https://claude.ai/api/mcp/auth_callback'
        audience:
          - '<MCP_URL>'
        # explicit: the client must request the audience (Claude sends `resource`).
        # Fallback if tokens come back without the audience: 'implicit', which
        # grants all allowed audiences when none is requested.
        requested_audience_mode: 'explicit'
        # offline_access is how Authelia hands out refresh tokens.
        # UNCONFIRMED: which scopes Claude requests; match the bridge's scopes_supported.
        scopes:
          - 'openid'
          - 'offline_access'
        grant_types:
          - 'authorization_code'
          - 'refresh_token'
        response_types:
          - 'code'
        access_token_signed_response_alg: 'ES256'   # JWT access tokens (RFC 9068)
        id_token_signed_response_alg: 'RS256'

      # Optional: confidential client instead of public. Store only a hash here:
      #   client_secret: '<CLIENT_SECRET_PBKDF2_HASH>'
      #   public: false
      #   token_endpoint_auth_method: 'client_secret_post'   # or client_secret_basic
      # Generate with: authelia crypto hash generate pbkdf2 --variant sha512 --random
      # (UNCONFIRMED flags) and give Claude the plain secret, never the hash.
```

Its secrets come from files named in environment variables:

```
# Copy to secrets.env (git-ignored), chmod 600, and load it into Authelia's
# environment (systemd EnvironmentFile=, or docker --env-file).
# Each *_FILE points at a file holding one secret. Don't also set the same
# secret in configuration.yml: Authelia refuses to start if a secret is set twice.
X_AUTHELIA_CONFIG=<CONFIG_DIR>/configuration.yml
X_AUTHELIA_CONFIG_FILTERS=template
AUTHELIA_IDENTITY_PROVIDERS_OIDC_HMAC_SECRET_FILE=<SECRETS_DIR>/oidc/hmac_secret
AUTHELIA_SESSION_SECRET_FILE=<SECRETS_DIR>/session_secret
AUTHELIA_STORAGE_ENCRYPTION_KEY_FILE=<SECRETS_DIR>/storage_encryption_key
AUTHELIA_IDENTITY_VALIDATION_RESET_PASSWORD_JWT_SECRET_FILE=<SECRETS_DIR>/reset_password_jwt_secret
```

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
