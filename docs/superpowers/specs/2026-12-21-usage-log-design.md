# Usage log and `claude-usage` design

## Intent

Agents running in parallel (two Macs, cloud sessions, subagents) should be able to tell how fast the account's 5h and 7d limits are being used, how much of that is their own doing, and whether to wait for a reset before continuing. Today they only see the latest status-line snapshot (`statusline-latest.json`): no trend, and its `cost`/token fields belong to whichever session rendered last.

Secondary: keep enough history for later analysis (which projects, models, effort levels and agents use the budget, how pacing advice played out).

## Goals

- An append-only log per machine of usage per turn and of the account's 5h/7d percentage over time
- Subagent usage recorded and tied to the parent session
- `claude-usage`: one command agents run before sizing work; it reports burn rate, own share, projected exhaustion versus reset, and a verdict
- Records that could later be posted to a server unchanged

## Non-goals

- A server, or syncing logs between machines
- Seeing claude.ai or phone usage: it only appears in the unexplained remainder ("elsewhere")
- Cloud sessions in this change: their settings come from a separate setup repo (`~/arlo-setup`); see "Cloud sessions"
- Prompt or response content

## Anti-goals

- Hooks that slow a turn, fail a turn, or noticeably use budget
- Lines lost or interleaved when several sessions write at once
- Logging any message text, tool input or tool output

## Constraints

- Python 3.9+, standard library only (`config/claude/claude_usage.py`; first built in shell and jq, ported on review); `config/` is symlinked to `~/.config`, `claude/settings.json` to `~/.claude/settings.json`
- Each line under 4 KB so an `O_APPEND` write stays atomic
- Hooks always exit 0 and run with `"async": true`

## Approaches

1. **Self versus the rest (chosen).** Each machine logs its own sessions and the account percentage; an agent computes its own usage and attributes the remaining percentage movement to its other sessions and to "elsewhere". No sync, works per machine.
2. Read every session from the cloud session API. Full per-session breakdown, but only cloud agents have the tools, a page of events can be 65 KB, and Mac sessions report cost as 0. Kept as an optional future "who is using it" check.
3. A shared log in iCloud Drive. Cloud sessions can't reach it and syncing adds conflicts. Dropped.

A self-hosted backend was considered and deferred: it doesn't answer "should I wait" better, and the record format below is ready for it if "elsewhere" turns out too large to act on.

## Storage

- Directory: `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/usage/`
- One file per UTC day: `YYYY-MM-DD.jsonl`, name computed on every write
- Past days are never written again. At `SessionStart`, files older than 8 days are gzipped in place (`.jsonl.gz`); nothing is deleted
- Readers handle both `.jsonl` and `.jsonl.gz`

## Records

Every line: `{"v":1,"kind":...,"ts":<ISO-8601 UTC>,"machine":<short hostname>}` plus the fields below. Missing values are omitted, not null.

### `pct` (from the status line)

Written when 5h%, 7d% or a reset time differs from the last `pct` line written on this machine, and as a heartbeat every 10 min while unchanged, so gaps in observation show (state in `usage/.last-pct`). Two sessions racing may both write; readers take a running maximum within a reset period, which also ignores stale renders.

| Field | Source |
|---|---|
| `h5`, `h5_resets` | `rate_limits.five_hour.used_percentage`, `.resets_at` |
| `d7`, `d7_resets` | `rate_limits.seven_day.used_percentage`, `.resets_at` |
| `session` | `session_id` of the rendering session |

### `turn` (from `Stop` and `SubagentStop` hooks)

One line per finished turn or subagent run, holding only usage not yet logged for that transcript. Totals over any range are plain sums.

Reading: from a saved byte offset per transcript (`~/.claude/usage/.offsets/<id>`, shared by all accounts because they share transcripts), take assistant lines, dedupe by `message.id` keeping the last occurrence (the transcript writes a message several times while streaming), sum the usage.

| Field | Source in transcript lines |
|---|---|
| `session` | `sessionId` |
| `agent`, `agent_type`, `parent` | subagent id and type; parent session id (subagent runs only) |
| `t0`, `ts` | first and last assistant `timestamp` in the chunk |
| `project` | `cwd` |
| `branch` | `gitBranch` |
| `entrypoint`, `cc_version` | `entrypoint`, `version` |
| `permission_mode` | `permissionMode` of the turn's user line |
| `model`, `requested_model` | `message.model`, `requestedModel` |
| `effort` | `effort` |
| `speed`, `tier` | `message.usage.speed`, `.service_tier` |
| `api_calls` | distinct `message.id` count |
| `in`, `out`, `thinking` | `input_tokens`, `output_tokens`, `output_tokens_details.thinking_tokens` |
| `cache_read`, `cache_w5m`, `cache_w1h` | `cache_read_input_tokens`, `cache_creation.ephemeral_5m/1h_input_tokens` |
| `web_search`, `web_fetch` | `server_tool_use.*` |
| `tools` | count of `tool_use` blocks by tool name, e.g. `{"Bash":4,"Read":2}` |

If a turn uses more than one model, write one line per model.

Claude Code fires no `SubagentStop` for `web-fetch` agents (tested 2026-12-23, 2.1.357), so the parent's `Stop` and `SessionEnd` also log what is unread in `<session>/subagents/`.

### `advice` (from `claude-usage`)

Each verdict it gives: `session`, `verdict`, `h5`, `d7`, burn rates, `self_share`, `machine_*` and `elsewhere_*` (%/h per window), `until` (if waiting). Lets later analysis check whether pacing worked.

## `claude-usage`

`bin/claude-usage [--json]`, run by an agent from its session (session id from `CLAUDE_SESSION_ID` if set, else the most recent transcript in the current project; builder to confirm what is available).

Reports:

- Current 5h% and 7d% and time to each reset
- Burn rate in %/h from `pct` lines: 5h over the last hour; 7d over the last 24 hours, or the average since its reset, so nights count
- Own usage over the same span: this session plus its subagents, in cost-weighted units (tokens weighted by list price per model: cache reads cheap, output expensive)
- Own share of the percentage movement, "this machine" (its other sessions on the account) and "elsewhere" as the rest: other machines, cloud sessions, claude.ai, and turns still running in other sessions here
- Projected time to 100% for each window versus its reset
- Verdict: `go`, `slow down`, or `wait until <local time>`; the stricter of the 5h and 7d results wins

A 7d `slow down` becomes `go` when the 5h window says `go` and resets within the hour, since what is left of it is lost, unless 7d is within 15 points of its cap.

Cap: agents may use a window up to `100% − reserve`, where the reserve shrinks as the reset nears (Arlo's decision):

- 7d: 1.5% per day left until reset (Friday ≈ 95.5%, Saturday ≈ 97%, Sunday ≈ 98.5%)
- 5h: 1% per hour left (95% at window start, 99% in the last hour)

Verdicts compare the projected percentage at reset against the cap: `go` if it stays under, `slow down` if it crosses but the cap isn't reached within the next hour, `wait until <reset>` if the cap is already reached or will be within the hour (thresholds within this are the builder's call). The 1.5% may later be replaced by the measured "elsewhere" share per day.

Converting units to percent: estimate `k` (% per unit) from past hours on this machine as a lower envelope (hours where local usage explains the most movement), since other machines and claude.ai only add movement. A false `wait` stalls unattended work until the reset, so err towards `go`.

## Changes

- `config/claude/statusline-command.sh`: append `pct` lines on change; keep writing `statusline-latest.json`
- New hook script under `config/claude/` for `Stop` and `SubagentStop`, registered in `claude/settings.json`
- `SessionStart`: gzip old day files (extend an existing hook or add one)
- New `bin/claude-usage`
- On `wait`, the agent pauses by itself (Arlo's decision): it sends a push notification saying why and until when, schedules a wake-up at the reset with the session's scheduling tool, then re-runs `claude-usage` and carries on. The `AGENTS.md` rule states this
- `claude/AGENTS.md`: replace the `statusline-latest.json` bullet with "run `claude-usage` before sizing work and follow its verdict; if it isn't installed, read the snapshot as before". Linux installs link this file too, cloud sessions currently don't load it
- Subagents don't run `claude-usage`: the parent session decides, and subagent usage counts toward the parent's share (my call)

## Left to the builder

- Hook input field names for subagent transcript path and agent type, and where subagent transcripts live
- Price table for cost-weighted units (put it in one place in `claude-usage`)
- The `k` estimation details
- Which scheduling tool to use for the wake-up on a Mac session, and confirming push notifications reach the phone
- Test fixtures: a sample transcript chunk with streamed duplicates, a subagent run, a day boundary

## Cloud sessions

Installed by `claude-code-web-environment-setup`, which sets `CLAUDE_USAGE_PROBE=1`.

- Tested 2026-12-22: the status line never runs there, transcripts, hook input and `get_session` carry no percentages, and `claude --print /usage` shows only the session's cost
- A nested `claude --print` does report both windows, in its `rate_limit_event`. `claude-usage` makes that call (about 700 Haiku tokens) when its last `pct` line is 10 min old; a session that never asks spends nothing
- The first check has a 7d burn rate but none for 5h; a second one 10 min later has both
- A fresh VM can't calibrate `k`, so it uses `DEFAULT_K`, measured on a Mac
- No percentages at all gives `unknown`, not `go`

## Later

- A server receiving these lines unchanged, if "elsewhere" is too large to act on
- Rolling old days into hourly totals if a year of files ever gets slow
