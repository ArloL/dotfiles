#!/usr/bin/env bash
# SessionStart hook: export the session id to later Bash calls; gzip day files older than 8 days.

exec >/dev/null 2>&1
set -o nounset
here=$(cd "$(dirname "$0")" && pwd)
. "$here/usage-common.sh"

export_session() {
  local session
  [ -n "${CLAUDE_ENV_FILE:-}" ] || return
  session=$(jq -r '.session_id // empty' <<<"$1")
  [ -n "$session" ] && echo "export CLAUDE_USAGE_SESSION=$session" >> "$CLAUDE_ENV_FILE"
}

compress_old() {
  local dir cutoff f day
  dir=$(usage_dir)
  cutoff=$(jq -nr --argjson t "$(usage_now)" '$t - 8 * 86400 | todate[:10]')
  for f in "$dir"/????-??-??.jsonl; do
    [ -f "$f" ] || continue
    day=$(basename "$f" .jsonl)
    [[ "$day" < "$cutoff" ]] && [ ! -e "$f.gz" ] && gzip "$f"
  done
}

input=$(cat)
export_session "$input"
compress_old
exit 0
