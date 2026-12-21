#!/usr/bin/env bash
# Stop / SubagentStop / SessionEnd hook: append usage not yet logged for this transcript.
# Never fails the turn and never prints.

exec >/dev/null 2>&1
set -o nounset
here=$(cd "$(dirname "$0")" && pwd)
. "$here/usage-common.sh"

main() {
  local input transcript event agent_type flush dir state offset size chunk result consume bytes
  input=$(cat)
  event=$(jq -r '.hook_event_name // empty' <<<"$input") || return
  transcript=$(jq -r '.agent_transcript_path // .transcript_path // empty' <<<"$input") || return
  agent_type=$(jq -r 'if .agent_transcript_path then .agent_type // "subagent" else "" end' <<<"$input") || return
  [ -f "$transcript" ] || return
  flush=false
  case "$event" in SessionEnd | SubagentStop) flush=true ;; esac

  dir=$(usage_dir)
  mkdir -p "$dir/.offsets" || return
  state="$dir/.offsets/$(basename "$transcript" .jsonl)"
  offset=$(cat "$state" 2>/dev/null || echo 0)
  size=$(wc -c < "$transcript" | tr -d ' ')
  [ "$size" -gt "$offset" ] || return

  chunk=$(mktemp) || return
  trap 'rm -f "$chunk"' RETURN
  # Complete lines only: wc -l counts newlines, so head drops an unterminated last line
  tail -c +"$((offset + 1))" "$transcript" > "$chunk.all" || return
  head -n "$(wc -l < "$chunk.all" | tr -d ' ')" "$chunk.all" > "$chunk"
  rm -f "$chunk.all"
  [ -s "$chunk" ] || return

  result=$(jq -R -s -c -f "$here/usage-turn.jq" \
    --arg machine "$(usage_machine)" --arg agent_type "$agent_type" --argjson flush "$flush" "$chunk") || return
  consume=$(jq -r '.consume' <<<"$result")
  jq -c '.lines[]' <<<"$result" | while IFS= read -r line; do usage_append "$line"; done
  bytes=$(head -n "$consume" "$chunk" | wc -c | tr -d ' ')
  echo "$((offset + bytes))" > "$state"
}

main
exit 0
