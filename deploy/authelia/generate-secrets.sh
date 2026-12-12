#!/usr/bin/env bash
# Generates the secrets Authelia needs for hermes-bridge, using Authelia's own
# crypto commands. Read it before you run it. It only writes inside SECRETS_DIR,
# never overwrites an existing file, and prints nothing secret except the
# password hash (which is safe to paste into users_database.yml).
#
# Usage:
#   SECRETS_DIR=/abs/path/to/secrets ./generate-secrets.sh
#
# With the authelia binary installed, that's all. With docker instead:
#   AUTHELIA="docker run --rm -i -u $(id -u):$(id -g) -v /abs/path/to/secrets:/abs/path/to/secrets authelia/authelia:latest authelia" \
#   SECRETS_DIR=/abs/path/to/secrets ./generate-secrets.sh
set -euo pipefail

SECRETS_DIR="${SECRETS_DIR:?set SECRETS_DIR to an absolute path}"
AUTHELIA="${AUTHELIA:-authelia}"   # word-split on purpose, so it can be a docker command
case "$SECRETS_DIR" in /*) ;; *) echo "SECRETS_DIR must be absolute" >&2; exit 1 ;; esac

umask 077                           # new files 600, new dirs 700
mkdir -p "$SECRETS_DIR/oidc/jwks"
chmod 700 "$SECRETS_DIR" "$SECRETS_DIR/oidc" "$SECRETS_DIR/oidc/jwks"

# One 64-char alphanumeric secret per file. `crypto rand` may print a label
# before the value, so keep the last field only.
rand_secret() {
  local file="$1"
  if [ -e "$file" ]; then echo "exists, skipped: $file"; return; fi
  $AUTHELIA crypto rand --length 64 --charset alphanumeric | awk 'NF{v=$NF} END{print v}' > "$file"
  chmod 600 "$file"
  echo "wrote $file"
}
rand_secret "$SECRETS_DIR/oidc/hmac_secret"
rand_secret "$SECRETS_DIR/session_secret"
rand_secret "$SECRETS_DIR/storage_encryption_key"
rand_secret "$SECRETS_DIR/reset_password_jwt_secret"

# JWKS signing keys. Authelia requires one RSA/RS256 key (ID tokens);
# the ECDSA P-256 key signs the JWT access tokens (ES256).
J="$SECRETS_DIR/oidc/jwks"
if [ ! -e "$J/rs256.private.pem" ]; then
  $AUTHELIA crypto pair rsa generate --bits 2048 --directory "$J" \
    --file.private-key rs256.private.pem --file.public-key rs256.public.pem
  echo "wrote $J/rs256.private.pem"
else echo "exists, skipped: $J/rs256.private.pem"; fi
if [ ! -e "$J/es256.private.pem" ]; then
  $AUTHELIA crypto pair ecdsa generate --curve P256 --directory "$J" \
    --file.private-key es256.private.pem --file.public-key es256.public.pem
  echo "wrote $J/es256.private.pem"
else echo "exists, skipped: $J/es256.private.pem"; fi
chmod 600 "$J"/*.pem

# Password hash for your one user. It prompts for the password; nothing is saved.
echo
echo "Now hashing your login password (it prompts; type it twice)."
echo "Paste the digest into users_database.yml as the password value."
$AUTHELIA crypto hash generate argon2

echo
echo "Done. Check: ls -l $SECRETS_DIR (files should be -rw------- and owned by the user Authelia runs as)."
