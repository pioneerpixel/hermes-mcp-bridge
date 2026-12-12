#!/usr/bin/env bash
# run-overnight.sh: run each Hermes prompt in prompts/ once, in order, as a one-shot.
#
# Read it before you run it. It:
#   - runs `hermes chat --oneshot --query-file <prompt>` per prompt, from inside KB_PATH,
#     each under `timeout`, one at a time, and keeps going when one fails;
#   - writes logs only under LOG_ROOT (outside the KB);
#   - if KB_PATH is a git repo: needs a clean tree, makes one local branch per task off the
#     current branch, commits anything Hermes left uncommitted on that branch, then switches back.
#     It never pushes, merges or deletes branches;
#   - if KB_PATH isn't a git repo: lists the KB files each task changed instead;
#   - never uses sudo, installs nothing, and touches no service or config.
#
# Usage:
#   KB_PATH=/abs/path/to/hermes/kb KB_SKILL=/my-kb-skill ./run-overnight.sh --dry-run   # print what it would do
#   KB_PATH=/abs/path/to/hermes/kb KB_SKILL=/my-kb-skill ./run-overnight.sh
#
# Settings (environment variables):
#   KB_PATH       required. Absolute path of Hermes's knowledge base folder.
#   KB_SKILL      required. Name of the Hermes skill that writes KB entries, e.g. /my-kb-skill.
#   LOG_ROOT      default $HOME/hermes-overnight. A new folder per run is made inside it.
#   PROMPTS_DIR   default: prompts/ next to this script. Files run in name order (01-, 02-...).
#   TIMEOUT_MIN   default 45. Minutes per task before it's stopped.
#   HERMES_BIN    default hermes.
#   HERMES_ARGS   default "chat --oneshot". --query-file <prompt> is added after it.
#   MAX_TURNS     optional. Adds --max-turns N if your Hermes version has that flag.
set -uo pipefail

DRY_RUN=0
case "${1:-}" in
  -n|--dry-run) DRY_RUN=1 ;;
  "") ;;
  *) echo "usage: KB_PATH=/abs/path KB_SKILL=/skill $0 [--dry-run]" >&2; exit 2 ;;
esac

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
KB_PATH="${KB_PATH:-}"
KB_SKILL="${KB_SKILL:-}"
LOG_ROOT="${LOG_ROOT:-$HOME/hermes-overnight}"
PROMPTS_DIR="${PROMPTS_DIR:-$SCRIPT_DIR/prompts}"
TIMEOUT_MIN="${TIMEOUT_MIN:-45}"
HERMES_BIN="${HERMES_BIN:-hermes}"
HERMES_ARGS="${HERMES_ARGS:-chat --oneshot}"
MAX_TURNS="${MAX_TURNS:-}"

die() { echo "error: $*" >&2; exit 2; }

# --- checks -------------------------------------------------------------------------------
[ -n "$KB_PATH" ] || die "set KB_PATH to the absolute path of Hermes's knowledge base"
[ -n "$KB_SKILL" ] || die "set KB_SKILL to the name of Hermes's knowledge-base skill"
case "$KB_PATH" in /*) ;; *) die "KB_PATH must be absolute" ;; esac
KB_PATH="${KB_PATH%/}"
[ -d "$KB_PATH" ] || die "KB_PATH is not a folder: $KB_PATH"
[ "$KB_PATH" != "$HOME" ] && [ "$KB_PATH" != "" ] || die "KB_PATH can't be / or your home folder"
case "$TIMEOUT_MIN" in ''|*[!0-9]*) die "TIMEOUT_MIN must be a whole number" ;; esac
command -v timeout >/dev/null || die "timeout (coreutils) not found"
command -v "$HERMES_BIN" >/dev/null || [ "$DRY_RUN" = 1 ] || die "$HERMES_BIN not found"

shopt -s nullglob
PROMPTS=("$PROMPTS_DIR"/[0-9]*.md)
[ "${#PROMPTS[@]}" -gt 0 ] || die "no prompt files in $PROMPTS_DIR"

IS_GIT=0
if git -C "$KB_PATH" rev-parse --is-inside-work-tree >/dev/null 2>&1 \
   && [ "$(git -C "$KB_PATH" rev-parse --show-toplevel)" = "$KB_PATH" ]; then
  IS_GIT=1
  BASE_BRANCH="$(git -C "$KB_PATH" symbolic-ref --quiet --short HEAD)" \
    || die "the KB repo is on a detached HEAD; check out a branch first"
  if [ -n "$(git -C "$KB_PATH" status --porcelain)" ]; then
    [ "$DRY_RUN" = 1 ] && echo "warning: KB has uncommitted changes; a real run would stop here" \
      || die "the KB repo has uncommitted changes; commit or stash them first"
  fi
fi

RUN_ID="$(date +%Y%m%d-%H%M%S)"
TODAY="$(date +%Y-%m-%d)"
RUN_DIR="$LOG_ROOT/$RUN_ID"
case "$RUN_DIR/" in "$KB_PATH"/*) die "LOG_ROOT must be outside KB_PATH" ;; esac

if [ "$DRY_RUN" = 0 ]; then
  mkdir -p "$LOG_ROOT"
  mkdir "$LOG_ROOT/.lock" 2>/dev/null || die "another run holds $LOG_ROOT/.lock (remove it if not)"
  trap 'rmdir "$LOG_ROOT/.lock" 2>/dev/null' EXIT
  mkdir -p "$RUN_DIR"
fi

echo "run:      $RUN_ID"
echo "kb:       $KB_PATH (git: $([ "$IS_GIT" = 1 ] && echo "yes, base branch $BASE_BRANCH" || echo no))"
echo "logs:     $RUN_DIR"
echo "prompts:  ${#PROMPTS[@]}, timeout ${TIMEOUT_MIN}m each"
[ "$DRY_RUN" = 1 ] && echo "DRY RUN: nothing will be run or written."
echo

SUMMARY="$RUN_DIR/summary.md"
if [ "$DRY_RUN" = 0 ]; then
  {
    echo "# Overnight run $RUN_ID"
    echo
    echo "KB: \`$KB_PATH\`$([ "$IS_GIT" = 1 ] && echo ", base branch \`$BASE_BRANCH\`")"
    echo
    echo "| Task | Exit | Minutes | Result | KB changes |"
    echo "|---|---|---|---|---|"
  } > "$SUMMARY"
fi

GIT_OK=1   # set to 0 if a branch switch fails, so later tasks can't land on the wrong branch

for prompt in "${PROMPTS[@]}"; do
  name="$(basename "$prompt" .md)"
  task_dir="$RUN_DIR/$name"
  branch="overnight/$RUN_ID-$name"

  if [ "$IS_GIT" = 1 ]; then
    git_note="The knowledge base is a git repo and you are on local branch \`$branch\`. Commit your KB entry there. Never push, merge, switch or delete branches."
  else
    git_note="The knowledge base is not a git repo. Just save the entry through $KB_SKILL."
  fi

  cmd=("$HERMES_BIN")
  read -r -a extra <<< "$HERMES_ARGS"
  cmd+=("${extra[@]}")
  [ -n "$MAX_TURNS" ] && cmd+=(--max-turns "$MAX_TURNS")
  cmd+=(--query-file "$task_dir/prompt.md")

  echo "== $name"
  if [ "$DRY_RUN" = 1 ]; then
    [ "$IS_GIT" = 1 ] && echo "   git -C $KB_PATH switch -c $branch $BASE_BRANCH"
    echo "   render $prompt -> $task_dir/prompt.md (TASK=$name, DATE=$TODAY)"
    echo "   cd $KB_PATH && timeout --kill-after=60 ${TIMEOUT_MIN}m ${cmd[*]} > $task_dir/output.log 2> $task_dir/stderr.log"
    [ "$IS_GIT" = 1 ] && echo "   commit leftovers on $branch, then git -C $KB_PATH switch $BASE_BRANCH"
    continue
  fi

  mkdir -p "$task_dir"
  if [ "$IS_GIT" = 1 ] && [ "$GIT_OK" = 0 ]; then
    echo "   skipped: an earlier branch switch failed"
    echo "| $name | - | - | skipped (git) | - |" >> "$SUMMARY"
    continue
  fi

  # Fill the placeholders into a copy of the prompt (the original stays untouched).
  text="$(cat "$prompt")"
  text="${text//\{\{TASK\}\}/$name}"
  text="${text//\{\{KB_PATH\}\}/$KB_PATH}"
  text="${text//\{\{KB_SKILL\}\}/$KB_SKILL}"
  text="${text//\{\{DATE\}\}/$TODAY}"
  text="${text//\{\{GIT_NOTE\}\}/$git_note}"
  printf '%s\n' "$text" > "$task_dir/prompt.md"

  if [ "$IS_GIT" = 1 ]; then
    if ! git -C "$KB_PATH" switch -q -c "$branch" "$BASE_BRANCH" >"$task_dir/git.log" 2>&1; then
      echo "   could not create $branch (see git.log); skipping"
      echo "| $name | - | - | skipped (branch) | - |" >> "$SUMMARY"
      continue
    fi
  else
    touch "$task_dir/.start"
  fi

  start=$(date +%s)
  ( cd "$KB_PATH" && timeout --kill-after=60 "${TIMEOUT_MIN}m" "${cmd[@]}" ) \
    > "$task_dir/output.log" 2> "$task_dir/stderr.log" < /dev/null
  rc=$?
  mins=$(( ( $(date +%s) - start + 59 ) / 60 ))
  echo "$rc" > "$task_dir/exit_code"

  case "$rc" in
    0) result="done" ;; 124|137) result="timed out" ;; 130) result="interrupted" ;; *) result="failed" ;;
  esac

  if [ "$IS_GIT" = 1 ]; then
    if [ -n "$(git -C "$KB_PATH" status --porcelain)" ]; then
      git -C "$KB_PATH" add -A >>"$task_dir/git.log" 2>&1 \
        && git -C "$KB_PATH" commit -q -m "overnight $RUN_ID: uncommitted changes left by $name" \
             >>"$task_dir/git.log" 2>&1 \
        || result="$result, leftover commit failed"
    fi
    commits=$(git -C "$KB_PATH" rev-list --count "$BASE_BRANCH..$branch" 2>/dev/null || echo "?")
    changes="$commits commit(s) on \`$branch\`"
    if ! git -C "$KB_PATH" switch -q "$BASE_BRANCH" >>"$task_dir/git.log" 2>&1; then
      GIT_OK=0
      result="$result, could not switch back"
    fi
  else
    find "$KB_PATH" -type f -newer "$task_dir/.start" -not -path '*/.git/*' \
      > "$task_dir/changed-files.txt" 2>/dev/null
    changes="$(wc -l < "$task_dir/changed-files.txt" | tr -d ' ') file(s), see changed-files.txt"
  fi

  echo "   exit $rc ($result), ${mins}m, $changes"
  echo "| $name | $rc | $mins | $result | $changes |" >> "$SUMMARY"
done

if [ "$DRY_RUN" = 0 ]; then
  {
    echo
    echo "Exit codes: 0 done, 1 failed or partial, 124/137 stopped by timeout, 130 interrupted."
    echo "Each task folder has prompt.md, output.log (Hermes's answer), stderr.log and exit_code."
  } >> "$SUMMARY"
  echo
  echo "Summary: $SUMMARY"
fi
