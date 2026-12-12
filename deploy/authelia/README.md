# Authelia for hermes-bridge

Authelia is the OAuth 2.1 / OpenID Connect authorization server. It logs you in
and issues the access tokens Claude sends to the bridge. The bridge only checks
them. Nothing here installs or runs Authelia.

## Files

| File | In git? | What it is |
|---|---|---|
| `configuration.template.yml` | yes | Config with `<PLACEHOLDERS>`, no secrets |
| `users_database.template.yml` | yes | One-user database layout, no hash |
| `secrets.env.template` | yes | Env vars pointing Authelia at secret files |
| `generate-secrets.sh` | yes | Makes the secrets locally with Authelia's crypto commands |
| `configuration.yml`, `secrets.env`, `secrets/`, `data/` | **no** | Your real copies (see `../../.gitignore`) |

## Steps

1. Read `generate-secrets.sh`, then run it:
   `SECRETS_DIR=/abs/path/deploy/authelia/secrets ./generate-secrets.sh`.
   It writes four random secrets, an RSA key (RS256, ID tokens) and an ECDSA
   P-256 key (ES256, access tokens), and prints an argon2 hash of a password you
   type.
2. Copy `users_database.template.yml` to `secrets/users_database.yml` and paste
   the hash in.
3. Copy `configuration.template.yml` to `configuration.yml` and
   `secrets.env.template` to `secrets.env`, and fill in the placeholders.
4. `chmod 600` every real file; `chmod 700` the `secrets/` folders. Make them
   owned by the user Authelia runs as.
5. Validate: `authelia config validate --config configuration.yml` with the
   env from `secrets.env` loaded (`X_AUTHELIA_CONFIG_FILTERS=template` must be
   set, or the `{{ secret ... }}` lines won't expand).

## Choices made, and why

- **Pre-registered public client + PKCE S256.** One user, so pre-registration
  avoids Dynamic Client Registration. Claude can't keep a secret for you any
  better than PKCE protects the code, so public is the simple default; a
  commented confidential-client variant is in the template.
- **Audience = the exact MCP URL.** Claude sends it as the RFC 8707 `resource`.
  It must match character for character (lowercase host, no trailing slash),
  and the bridge must reject tokens whose `aud` isn't that URL.
  `requested_audience_mode: explicit`, with `implicit` as the fallback if
  tokens come back without the audience.
- **JWT access tokens** (`access_token_signed_response_alg: ES256`) so the
  bridge can verify them offline against Authelia's JWKS.
- **Signing keys.** Authelia requires at least one RSA key with RS256. ECDSA
  P-256 is used for access tokens. Ed25519 is listed in Authelia's algorithm
  names, but the key format isn't documented there, so it isn't used yet.
- **sqlite + in-memory sessions + file notifier.** Fine for one person on one
  machine; no Redis, no SMTP.

## Still to confirm

Lines marked `UNCONFIRMED` in the template: the `totp`, `authentication_backend.file`,
`storage.local` and `notifier.filesystem` key names, `default_policy: deny` with
no rules, which scopes Claude requests, and the pbkdf2 hash flags. `authelia
config validate` will catch wrong key names.

Sources: authelia.com docs for OIDC
[clients](https://www.authelia.com/configuration/identity-providers/openid-connect/clients/),
[provider](https://www.authelia.com/configuration/identity-providers/openid-connect/provider/),
[secrets](https://www.authelia.com/configuration/methods/secrets/),
[file filters](https://www.authelia.com/configuration/methods/files/),
[session](https://www.authelia.com/configuration/session/introduction/) and
[generating secure values](https://www.authelia.com/reference/guides/generating-secure-values/).
