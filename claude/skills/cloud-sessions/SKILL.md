---
name: cloud-sessions
description: Use when handing a job on a GitHub repository to a Claude Code cloud session (Claude Code on the web, a Linux container) from a session without a terminal, when the local machine is too busy for another worker, or when `claude --cloud` says it requires an interactive terminal, RemoteTrigger answers or run logs fill the context, `isolation: "remote"` ran locally, or nothing reports that a cloud session has ended.
---

# Cloud sessions

`scripts/workstream_cloud.py` starts a cloud session from a brief in a file and ends when its report is there, so a background run of it wakes you, a subagent too.

Use one for work that needs only Linux and what is on GitHub: web code, sync, fuzzing, reviews. It can't do a job that needs macOS, Xcode, the Simulator, a display, a device, local files or logins, or commits that aren't pushed. Cloud sessions draw on the same usage limits.

## Start a job

Write the brief to a file, with the job only: the script adds how to report. Nobody can answer a question while it runs, so put in it what to do when in doubt. Then, with Bash and `run_in_background: true`:

```bash
python3 -I ~/.claude/skills/cloud-sessions/scripts/workstream_cloud.py run \
  --repo ~/path/to/checkout --brief /path/to/job.md --deadline 60
```

The session clones the branch the checkout is on, as GitHub has it. For another starting point, name it in the brief. `--model sonnet` picks a cheaper model. Set `--deadline` to about twice the time you expect, in minutes.

When the run ends, read its output once. It holds the report's first 25 lines, with the result and every finding, the headings of the rest with their line numbers, and the file with the whole report: read on there only where you need to. Or it holds one of these and what to do next:

| First word | Meaning |
|---|---|
| `NOT STARTED` | no session, or no push within 10 minutes (`--start`) |
| `SILENT` | no push for 30 minutes (`--silent`); the session was told to push a line of progress every 15 |
| `OVERRUN` | past `--deadline`, 90 minutes unless given; the session goes on |
| `POLLS FAIL` | git failed three times in a row; the session goes on |

After the last three, or when the session that started the job is gone, `workstream_cloud.py wait` with the `--branch` from the first line of output goes on waiting. `claude -p "…" --cloud <session id>` sends the session a message; its answer appears only on the web page, so ask for it in the report.

The report travels on a branch `claude/report-…`, which anyone can read while it exists if the repository is public. The script saves it beside the brief as `<brief>.report.md` and deletes the branch, unless the branch holds more than the report. Code the session wrote stays on its own branch.

An archived environment is replaced by the default one (docs, read 2026-12-22). The id comes from `--environment env_…`, else from `~/.local/state/cloud-sessions/environment`, one line, not in any repository; else it is the `/remote-env` pick.

## What it costs

Tokens in the caller's context, 2026-12-22:

| | RemoteTrigger | `workstream_cloud.py` |
|---|---|---|
| Before the first job | 8,100 for the skill `schedule`, 14,700 for `list` | this page |
| Start, brief included | 6,300 to 10,000 | 800, the brief stays in its file |
| End | 500 to 4,100 for each `list_runs`, then 5,400 to 23,600 for `get_run_log` | 2,000 with a report of 2,100 characters, printed whole; since then only the first 25 lines |

## Traps

| Trap | Known from |
|---|---|
| The Agent tool's `isolation: "remote"` ran in a local worktree and didn't say so. Check `uname` before saying where a job runs. | seen 2026-12-22 |
| RemoteTrigger answers `create` with the whole prompt three times. | seen 2026-12-22 |
| `get_run_log` cuts off the end, where the report is. | seen 2026-12-22 |
| Subagents aren't offered RemoteTrigger, so a cheap one can't be the launcher. | seen 2026-12-22 |
| A finished session asks to archive itself and stays in the list on claude.ai/code until the user clicks Allow once there; the report has arrived by then. An allow rule in the environment's `~/.claude/settings.json` doesn't skip the prompt, and `claude stop` and `rm` know only local sessions. | seen 2026-12-22 |
| `claude --cloud` refuses to run without a terminal; in a pseudo-terminal it creates the session and exits. | seen 2026-12-22, version 2.1.354 |
| A session that waits for a connector's approval counts as idle, and its machine can be taken away with unpushed work. Here it shows as `SILENT`. | docs, read 2026-12-22 |
| Where Claude's GitHub App isn't installed on the repository, `--cloud` uploads the checkout instead, uncommitted changes included. | docs, read 2026-12-22 |
