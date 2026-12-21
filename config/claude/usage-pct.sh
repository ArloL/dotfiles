#!/usr/bin/env bash
# Status-line JSON on stdin; appends a pct line when 5h/7d usage or a reset time changes.

exec >/dev/null 2>&1
set -o nounset
here=$(cd "$(dirname "$0")" && pwd)
. "$here/usage-common.sh"

main() {
  local input key state line
  input=$(cat)
  key=$(jq -r '.rate_limits // empty
    | [.five_hour.used_percentage, .five_hour.resets_at, .seven_day.used_percentage, .seven_day.resets_at]
    | map(. // "") | join(" ")' <<<"$input") || return
  [ -n "${key// /}" ] || return
  state="$(usage_dir)/.last-pct"
  [ "$(cat "$state" 2>/dev/null)" = "$key" ] && return
  line=$(jq -c --arg ts "$(usage_iso "$(usage_now)")" --arg machine "$(usage_machine)" '
    {v: 1, kind: "pct", ts: $ts, machine: $machine, session: .session_id,
     h5: .rate_limits.five_hour.used_percentage, h5_resets: .rate_limits.five_hour.resets_at,
     d7: .rate_limits.seven_day.used_percentage, d7_resets: .rate_limits.seven_day.resets_at}
    | with_entries(select(.value != null))' <<<"$input") || return
  usage_append "$line" && echo "$key" > "$state"
}

main
exit 0
