# Claude Code context cleanup

Decision record, started 2026-12-21 on Claude Code 2.1.353 with Opus 5.5.
Goal: fewer tokens loaded at session start.

`settings.json` is shared by both Macs, so a feature counts as unused only if
neither uses it.

Savings are each switch measured alone against the 41,131 baseline; they
overlap, so they don't add up.

## Decided

Applied 2026-12-21, lowest risk and highest gain first: 41,131 -> 23,140
tokens (-44%).

| Change | Tokens | Why |
|---|---|---|
| `disableArtifact: true` | -7,892 | Not wanted in any session |
| `disableWorkflows: true` | -2,148 | 0 calls on both Macs |
| Deny the `ScheduleWakeup` tool | -1,603 | 0 calls on both Macs; ends self-paced `/loop` |
| Deny the `ReportFindings` tool | -941 | 0 calls on both Macs |
| Deny the `computer-use` MCP server | -900 | 0 tool calls on both Macs |
| `disableClaudeAiConnectors: true` | about -1,400 (from `/context`) | Claude Docs live on claude.ai as artifacts; 4 calls on the other Mac, 0 here. Loads after the first request, so not in the total above |
| 8 skills to `name-only` | -2,319 on top of the rest | The name says enough: code-review, claude-api, docx, xlsx, pptx, pdf, skill-creator, deep-research |
| Shorter `AGENTS.md` | -323 (1,211 -> 888) | Every rule kept; dropped the second watcher example, the CI story behind the `status` rule, usage field names and the auto-watch date |
| 7 bundled skills to `user-invocable-only` | not measured alone | Claude rarely or never picked them; still work when typed |
| 5 `anthropic-skills:` to `off` | not measured alone | Widget builders and built-in-browser never used, computer-use once; docs needs the connector |

`skillOverrides` in `settings.json` lists the skills.

## To re-evaluate

- `deep-research` by name only: does it still get used without its description?
  If not, remove its line from `skillOverrides`.
- The same for the other `name-only` skills. How often Claude picks a skill by
  name alone is untested.
- The shorter `AGENTS.md`: if a rule stops being followed, restore its old
  wording from git.

## Kept

| What | Tokens | Why |
|---|---|---|
| superpowers | 2,176 | Most used plugin |
| Claude in Chrome | 2,515 | 3,177 calls on the other Mac. On this one, 12 of 118 transcripts, all in one project. The default is per machine (`~/.claude.json`), so it could be opt-in here with `claude --chrome`; decided against it |
| modularity | 426 | Rarely used, but only 0.1% of the 400k the status line counts against. Type-only isn't possible: `skillOverrides` ignores plugin skills (tested) |
| dataviz, update-config | 480, 240 | Their descriptions hold triggers the names don't |
| pdf-ocr | 110 | New, should activate on its own |
| elements-of-style | 92 | Used 2026-12-19 |
| plannotator | 43 | Cheap once the rest is off |

## Traps

- `disableBundledSkills` makes the context bigger (+5,185).
- So does hiding single skills: `workflow-authoring` (+6,481) and the bundled
  `computer-use` (+1,469). Likely cause: their instructions get inlined
  instead. Use `disableWorkflows` and the MCP deny.
- Synced claude.ai skills need the `anthropic-skills:` prefix in
  `skillOverrides`.
- `claude -p "/context"` reported 27k where interactive sessions start at
  41-45k. Measure interactive sessions.
- The status line percentage is based on about 400k tokens, not the 1M window it
  also reports. Cause unknown.

## zsh wording experiment

Question: can the two zsh rules in `AGENTS.md` be shorter?

Current text, short text and no rule, on 3 tasks, 6 runs each (54 runs, Opus
5.5, high effort): no zsh mistakes in any variant. The tasks were too easy to
tell the variants apart, and a harder round was never completed. This Mac's
transcripts show one `read-only variable: status` failure in about 17,000 Bash
calls.

Inconclusive: no sign that shortening hurts, no proof that the rules can go.

## Method

- Tokens: start an interactive session with `--settings <json>` and a one-line
  prompt, then add up `input_tokens`, `cache_creation_input_tokens` and
  `cache_read_input_tokens` of the first request in its transcript. Two
  baseline runs gave the same number. claude.ai connectors may load after that
  request, so their cost isn't captured.
- Usage: `skillUsage` in `~/.claude.json` and tool calls in the transcripts.
  The other Mac's figures cover both accounts, tools since 2026-10-28.
