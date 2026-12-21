#!/usr/bin/env bash
# Usage-log tests. Run: bash config/claude/tests/run.sh [name-filter]

set -o nounset

TESTS=$(cd "$(dirname "$0")" && pwd)
SRC=$(dirname "$TESTS")
FIX=$TESTS/fixtures
failed=0
current_failed=0

assert_eq() {
  if [ "$1" != "$2" ]; then
    printf '  %s\n    expected: %s\n    actual:   %s\n' "$3" "$1" "$2"
    current_failed=1
  fi
}

day_lines() {
  local f
  for f in "$CLAUDE_USAGE_DIR"/*.jsonl "$CLAUDE_USAGE_DIR"/*.jsonl.gz; do
    [ -f "$f" ] || continue
    case "$f" in *.gz) gzip -dc "$f" ;; *) cat "$f" ;; esac
  done
}

# Runs a script with stdin; asserts exit 0 and no stdout
run_quiet() {
  local script=$1 out code
  out=$(bash "$SRC/$script")
  code=$?
  assert_eq 0 "$code" "$script exit"
  assert_eq "" "$out" "$script stdout"
}

stop_hook() { # EVENT SESSION TRANSCRIPT
  jq -n --arg e "$1" --arg s "$2" --arg t "$3" \
    '{hook_event_name:$e, session_id:$s, transcript_path:$t, cwd:"/p"}' |
    run_quiet usage-turn-hook.sh
}

subagent_hook() { # SESSION AGENT TYPE TRANSCRIPT
  jq -n --arg s "$1" --arg a "$2" --arg ty "$3" --arg t "$4" \
    '{hook_event_name:"SubagentStop", session_id:$s, transcript_path:"/nonexistent/main.jsonl",
      agent_id:$a, agent_type:$ty, agent_transcript_path:$t}' |
    run_quiet usage-turn-hook.sh
}

line_count() { day_lines | wc -l | tr -d ' '; }

# --- Task 1: turn lines ---

test_turn_sums_and_dedupes() {
  stop_hook Stop s1 "$FIX/main.jsonl"
  assert_eq 2 "$(line_count)" "one line per model, C held back"
  local opus
  opus=$(day_lines | jq -c 'select(.model=="claude-opus-5-5")')
  assert_eq '{"in":10,"out":100,"thinking":40,"cache_read":1000,"cache_w1h":50,"api_calls":1,"tools":{"Bash":1},"web_search":1,"permission_mode":"auto","session":"s1","project":"/p","branch":"b","effort":"high","t0":"2026-12-20T10:00:00Z"}' \
    "$(jq -c '{in,out,thinking,cache_read,cache_w1h,api_calls,tools,web_search,permission_mode,session,project,branch,effort,t0}' <<<"$opus")" opus
  assert_eq '{"v":1,"kind":"turn","machine":"testmac","entrypoint":"cli","cc_version":"9.9.9","requested_model":"opus","speed":"standard","tier":"standard","ts":"2026-12-20T10:00:01Z"}' \
    "$(jq -c '{v,kind,machine,entrypoint,cc_version,requested_model,speed,tier,ts}' <<<"$opus")" "opus metadata"
  assert_eq 'false' "$(jq -c 'has("cache_w5m") or has("agent") or has("web_fetch")' <<<"$opus")" "zero and missing values omitted"
  assert_eq '{"Read":1}' "$(day_lines | jq -c 'select(.model=="claude-haiku-5-5").tools')" haiku
}

test_turn_session_end_flushes() {
  stop_hook Stop s1 "$FIX/main.jsonl"
  stop_hook SessionEnd s1 "$FIX/main.jsonl"
  assert_eq 7 "$(day_lines | jq -s 'map(select(.model=="claude-opus-5-5").out)|.[-1]')" "C logged on flush"
  assert_eq 3 "$(line_count)" "flush adds one line"
}

test_turn_second_run_only_new() {
  stop_hook Stop s1 "$FIX/main.jsonl"
  stop_hook Stop s1 "$FIX/main.jsonl"
  assert_eq 2 "$(line_count)" "nothing new"
}

test_turn_skips_sidechain_in_main() {
  stop_hook SessionEnd s1 "$FIX/main.jsonl"
  assert_eq 0 "$(day_lines | jq -s 'map(select(.in==999))|length')" sidechain
}

test_turn_partial_last_line() {
  printf '%s' "$(cat "$FIX/main.jsonl")" > "$T/m.jsonl"
  stop_hook SessionEnd s1 "$T/m.jsonl"
  assert_eq 100 "$(day_lines | jq -s 'map(select(.model=="claude-opus-5-5").out)|add')" "C's line incomplete, not read"
  printf '\n' >> "$T/m.jsonl"
  stop_hook SessionEnd s1 "$T/m.jsonl"
  assert_eq 107 "$(day_lines | jq -s 'map(select(.model=="claude-opus-5-5").out)|add')" "C read once complete"
}

test_subagent_stop_uses_agent_transcript() {
  subagent_hook s1 ag1 Explore "$FIX/agent.jsonl"
  assert_eq '{"session":"s1","agent":"ag1","agent_type":"Explore","in":3,"out":30,"tools":{"Grep":1}}' \
    "$(day_lines | jq -c '{session,agent,agent_type,in,out,tools}')" agent
}

test_hook_survives_bad_input() {
  stop_hook Stop s1 "$T/missing.jsonl"
  assert_eq 0 "$(line_count)" missing
  { echo 'not json'; cat "$FIX/main.jsonl"; } > "$T/m.jsonl"
  stop_hook Stop s1 "$T/m.jsonl"
  assert_eq 2 "$(line_count)" "valid lines still logged"
  CLAUDE_USAGE_DIR=/dev/null/x stop_hook Stop s1 "$FIX/main.jsonl"
  echo 'garbage' | run_quiet usage-turn-hook.sh
}

test_turn_day_file_from_now() {
  CLAUDE_USAGE_NOW=1797811200 stop_hook Stop s1 "$FIX/main.jsonl"
  assert_eq yes "$(test -f "$CLAUDE_USAGE_DIR/2026-12-21.jsonl" && echo yes)" dayfile
}

# --- Task 2: pct lines ---

SAMPLE=$SRC/sample.json
pct_render() { run_quiet usage-pct.sh < "$1"; }

test_pct_first_render() {
  pct_render "$SAMPLE"
  assert_eq '{"v":1,"kind":"pct","ts":"2026-12-20T18:06:40Z","machine":"testmac","session":"abc123...","h5":23.5,"h5_resets":1738425600,"d7":41.2,"d7_resets":1738857600}' \
    "$(day_lines)" pct
}

test_pct_skips_unchanged() {
  pct_render "$SAMPLE"
  pct_render "$SAMPLE"
  assert_eq 1 "$(line_count)" dedupe
}

test_pct_writes_on_reset_change() {
  pct_render "$SAMPLE"
  jq '.rate_limits.five_hour.resets_at += 18000' "$SAMPLE" > "$T/s.json"
  pct_render "$T/s.json"
  assert_eq 2 "$(line_count)" reset
}

test_pct_absent_rate_limits() {
  jq 'del(.rate_limits)' "$SAMPLE" > "$T/s.json"
  pct_render "$T/s.json"
  assert_eq 0 "$(line_count)" absent
}

test_statusline_output_unchanged() {
  assert_eq "cw:8% 5h:24% 5hr:0h00m 7d:41%" \
    "$(CLAUDE_CONFIG_DIR=$T bash "$SRC/statusline-command.sh" < "$SAMPLE")" statusline
  assert_eq 1 "$(CLAUDE_USAGE_DIR=$T/usage line_count)" "statusline logs pct"
}

# --- Task 3: session start ---

session_start() { jq -n --arg s "$1" '{hook_event_name:"SessionStart", session_id:$s}' | run_quiet usage-session-start.sh; }

test_session_start_exports_id() {
  export CLAUDE_ENV_FILE=$T/env
  echo 'export OTHER=1' > "$CLAUDE_ENV_FILE"
  session_start s1
  assert_eq $'export OTHER=1\nexport CLAUDE_USAGE_SESSION=s1' "$(cat "$CLAUDE_ENV_FILE")" env
}

test_session_start_without_env_file() {
  unset CLAUDE_ENV_FILE
  session_start s1
}

test_session_start_gzips_days_older_than_8() {
  mkdir -p "$CLAUDE_USAGE_DIR"
  for d in 2026-12-11 2026-12-12 2026-12-19 2026-12-20; do echo '{}' > "$CLAUDE_USAGE_DIR/$d.jsonl"; done
  session_start s1
  assert_eq "2026-12-11.jsonl.gz 2026-12-12.jsonl 2026-12-19.jsonl 2026-12-20.jsonl" \
    "$(cd "$CLAUDE_USAGE_DIR" && ls | sort | tr '\n' ' ' | sed 's/ $//')" gzip
  assert_eq '{}' "$(gzip -dc "$CLAUDE_USAGE_DIR/2026-12-11.jsonl.gz")" "gz content"
}

test_session_start_leaves_existing_gz() {
  mkdir -p "$CLAUDE_USAGE_DIR"
  echo '{}' | gzip > "$CLAUDE_USAGE_DIR/2026-12-01.jsonl.gz"
  local before
  before=$(cksum < "$CLAUDE_USAGE_DIR/2026-12-01.jsonl.gz")
  session_start s1
  assert_eq "$before" "$(cksum < "$CLAUDE_USAGE_DIR/2026-12-01.jsonl.gz")" untouched
}

# --- Task 4: claude-usage ---

NOW=1797790000
H=3600
D=86400
write_line() { mkdir -p "$CLAUDE_USAGE_DIR"; echo "$1" >> "$CLAUDE_USAGE_DIR/2026-12-20.jsonl"; }
pct_line() { # OFFSET H5 H5_RESETS D7 D7_RESETS
  write_line "$(jq -nc --argjson t $((NOW + $1)) --argjson h5 "$2" --argjson h5r "$3" --argjson d7 "$4" --argjson d7r "$5" \
    '{v:1,kind:"pct",ts:($t|todate),machine:"testmac",h5:$h5,h5_resets:$h5r,d7:$d7,d7_resets:$d7r}')"
}
turn_line() { # OFFSET SESSION MODEL IN OUT
  write_line "$(jq -nc --argjson t $((NOW + $1)) --arg s "$2" --arg m "$3" --argjson in "$4" --argjson out "$5" \
    '{v:1,kind:"turn",ts:($t|todate),machine:"testmac",session:$s,model:$m,in:$in,out:$out}')"
}
report() { bash "$SRC/claude-usage" --json --session s1 "$@"; }
q() { report | jq -c "$1"; }

test_report_go_under_cap() {
  pct_line -$H 20 $((NOW + 4*H)) 50 $((NOW + 5*D))
  pct_line 0 22 $((NOW + 4*H)) 50 $((NOW + 5*D))
  assert_eq '["go",2,4,96,92.5]' "$(q '[.verdict,.windows.h5.burn_60m,.windows.h5.burn_30m,.windows.h5.cap,.windows.d7.cap]')" go
}

test_report_slow_down() {
  pct_line -$H 40 $((NOW + 3*H)) 50 $((NOW + 5*D))
  pct_line 0 60 $((NOW + 3*H)) 50 $((NOW + 5*D))
  assert_eq '["slow down",120]' "$(q '[.verdict,.windows.h5.projected]')" slow
}

test_report_wait_soon() {
  pct_line -$H 80 $((NOW + 2*H)) 50 $((NOW + 5*D))
  pct_line 0 95 $((NOW + 2*H)) 50 $((NOW + 5*D))
  assert_eq "[\"wait\",$((NOW + 1800))]" "$(q '[.verdict,.until]')" "wait 30 min"
}

test_report_wait_cap_catches_up() {
  pct_line 0 10 $((NOW + 3*H)) 96 $((NOW + 3*D))
  assert_eq "[\"wait\",95.5,$((NOW + D))]" "$(q '[.windows.d7.verdict,.windows.d7.cap,.windows.d7.until]')" "d7 wait"
}

test_report_d7_wait_beats_h5_go() {
  pct_line -$H 8 $((NOW + 3*H)) 96 $((NOW + 3*D))
  pct_line 0 10 $((NOW + 3*H)) 96 $((NOW + 3*D))
  assert_eq "[\"go\",\"wait\",$((NOW + D))]" "$(q '[.windows.h5.verdict,.verdict,.until]')" overall
}

test_report_reset_in_span() {
  pct_line -3000 80 $((NOW - 600)) 50 $((NOW + 5*D))
  pct_line -1200 3 $((NOW + 4*H)) 50 $((NOW + 5*D))
  pct_line 0 5 $((NOW + 4*H)) 50 $((NOW + 5*D))
  assert_eq '[6,6]' "$(q '[.windows.h5.burn_30m,.windows.h5.burn_60m]')" "post-reset only"
}

test_report_window_past_reset() {
  pct_line -600 50 $((NOW - 60)) 50 $((NOW + 5*D))
  assert_eq '[0,"go",false]' "$(q '[.windows.h5.pct,.windows.h5.verdict,(.windows.h5|has("resets"))]')" past
}

test_report_no_data() {
  assert_eq '["go",false]' "$(q '[.verdict,has("k")]')" empty
  assert_eq 0 "$(bash "$SRC/claude-usage" >/dev/null; echo $?)" "text exit"
}

test_report_self_share() {
  local h r=$((NOW + 3*H)) start=$((1797789600 - 6*H))   # 12:00Z
  for h in 0 1 2 3 4 5 6; do pct_line $((start + h*H - NOW)) $((10 + h)) $r 50 $((NOW + 5*D)); done
  for h in 0 1 2 3 4 5; do turn_line $((start + h*H + 1800 - NOW)) other claude-opus-5-5 1000 0; done
  pct_line -60 20 $r 50 $((NOW + 5*D))
  turn_line -300 s1 claude-opus-5-5 2000 0
  assert_eq '[0.001,5,2,3]' "$(q '[.k,.windows.h5.burn_60m,.windows.h5.self_per_h,.windows.h5.others_per_h]')" share
}

test_report_appends_advice() {
  pct_line 0 22 $((NOW + 4*H)) 50 $((NOW + 5*D))
  report >/dev/null
  assert_eq '["s1","go"]' "$(day_lines | jq -c 'select(.kind=="advice") | [.session,.verdict]')" advice
}

test_report_text_output() {
  pct_line 0 22 $((NOW + 4*H)) 50 $((NOW + 5*D))
  assert_eq "verdict: go" "$(bash "$SRC/claude-usage" --session s1 | tail -1)" text
}

# --- runner ---

for name in $(declare -F | awk '{print $3}' | grep '^test_' | grep -- "${1:-}"); do
  T=$(mktemp -d)
  export CLAUDE_USAGE_DIR=$T/usage CLAUDE_USAGE_NOW=1797790000 CLAUDE_USAGE_MACHINE=testmac
  current_failed=0
  ( cd "$T" && "$name" ) > "$T/out" 2>&1 || current_failed=1
  if grep -q . "$T/out" || [ $current_failed -ne 0 ]; then
    echo "FAIL $name"; cat "$T/out"; failed=1
  else
    echo "PASS $name"
  fi
  rm -rf "$T"
done
[ $failed -eq 0 ] && echo "all passed"
exit $failed
