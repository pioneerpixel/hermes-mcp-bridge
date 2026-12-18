#!/bin/sh
# Waits for a bridge task to finish, without polling from the client.
#
#   wait-task.sh <task_id> [base_url]
#
# base_url: the argument, else $HERMES_BRIDGE_URL, else http://127.0.0.1:8000
# token (optional): $HERMES_BRIDGE_TOKEN, else the first line of the file $HERMES_BRIDGE_TOKEN_FILE.
#   It is sent as "Authorization: Bearer" and never printed.
# Prints the final JSON line. Exit codes:
#   0  succeeded, and the reply's STATUS is done
#   3  succeeded, but the STATUS is partial, blocked or missing: read the result
#   1  failed or cancelled
#   2  usage or HTTP error
# Run it as a background command (Claude Code: run_in_background) and the agent is told when it exits.
set -u

[ "$#" -ge 1 ] && [ "$#" -le 2 ] || { echo "usage: wait-task.sh <task_id> [base_url]" >&2; exit 2; }
task_id=$1
base=${2:-${HERMES_BRIDGE_URL:-http://127.0.0.1:8000}}
base=${base%/}
case $task_id in
  *[!0-9a-fA-F]*|"") echo "task_id should be 32 hex characters" >&2; exit 2 ;;
esac
[ "${#task_id}" -eq 32 ] || { echo "task_id should be 32 hex characters" >&2; exit 2; }

token=${HERMES_BRIDGE_TOKEN:-}
if [ -z "$token" ] && [ -n "${HERMES_BRIDGE_TOKEN_FILE:-}" ]; then
  token=$(head -n 1 "$HERMES_BRIDGE_TOKEN_FILE" 2>/dev/null) || token=
  [ -n "$token" ] || { echo "can't read a token from HERMES_BRIDGE_TOKEN_FILE" >&2; exit 2; }
fi

# The token goes through a temporary curl config file, not the command line, so it
# doesn't show in the process list.
cfg=$(mktemp) || exit 2
body=$(mktemp) || exit 2
trap 'rm -f "$cfg" "$body"' EXIT INT TERM
chmod 600 "$cfg"
[ -z "$token" ] || printf 'header = "Authorization: Bearer %s"\n' "$token" > "$cfg"

json_field() {  # json_field <name>: prints a field of the JSON in $body ("" if absent)
  python3 -c 'import json,sys
try:
    v = json.load(open(sys.argv[1])).get(sys.argv[2])
except Exception:
    v = None
print("" if v is None else str(v).lower() if isinstance(v, bool) else v)' "$body" "$1"
}

failures=0
while :; do
  code=$(curl -sS -K "$cfg" -o "$body" -w '%{http_code}' --max-time 660 \
    "$base/tasks/$task_id/wait?timeout=600" 2>/dev/null) || code=000
  if [ "$code" = "000" ]; then   # network error: retry 3 times, 5 s apart
    failures=$((failures + 1))
    [ "$failures" -le 3 ] || { echo "can't reach the bridge at $base" >&2; exit 2; }
    sleep 5
    continue
  fi
  failures=0
  if [ "$code" != "200" ]; then
    echo "bridge answered HTTP $code: $(head -c 300 "$body")" >&2
    exit 2
  fi
  [ "$(json_field finished)" = "true" ] && break
done

cat "$body"; echo
state=$(json_field state)
outcome=$(json_field outcome)
case $state in
  succeeded) [ "$outcome" = "done" ] && exit 0 || exit 3 ;;
  failed|cancelled) exit 1 ;;
  *) exit 2 ;;
esac
