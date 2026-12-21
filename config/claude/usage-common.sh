# Sourced by the usage-log scripts. Overrides: CLAUDE_USAGE_DIR, CLAUDE_USAGE_NOW, CLAUDE_USAGE_MACHINE

usage_dir() { echo "${CLAUDE_USAGE_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/usage}"; }
usage_machine() { echo "${CLAUDE_USAGE_MACHINE:-$(hostname -s)}"; }
usage_now() { echo "${CLAUDE_USAGE_NOW:-$(date +%s)}"; }
usage_iso() { jq -nr --argjson t "$1" '$t | todate'; }

usage_append() {
  local dir day
  dir=$(usage_dir)
  day=$(jq -nr --argjson t "$(usage_now)" '$t | todate[:10]')
  mkdir -p "$dir" && printf '%s\n' "$1" >> "$dir/$day.jsonl"
}
