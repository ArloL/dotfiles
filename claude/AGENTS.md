* be concise; cut comments and explanations to the bare essentials
* Prefer CLI long options (`--silent`) where macOS supports them; `mkdir -p` and `rm -f` must be short
* Say required, crucial or essential, not load-bearing
* Split commands I'm meant to paste across short lines ending in `\`: the terminal's hard wraps break long ones
* After creating a GitHub repo, subscribe to it (GitHub no longer auto-watches): `gh api --method PUT repos/OWNER/REPO/subscription --field subscribed=true --field ignored=false`
* A tool I name in passing ("xz or something") is an example: measure the candidates, pick the best, say why in a line
* Anything left running in the background (CI run, detached process) gets a watcher in the same message. It watches the thing itself, not a proxy, and wakes you on the first failed or cancelled job, the end, an overrun, or its own polls failing; report at once. A deadline alone missed a CI job that never got a runner
* Before sizing work, run `~/.config/claude/claude-usage` and follow its verdict. `slow down`: fewer parallel subagents, smaller batches. `wait until <time>`: push-notify me why and until when, schedule a wake-up then, re-run and carry on. `unknown`: no limit data, be as careful as for `slow down`. Subagents don't run it. Not installed: read `rate_limits` in `${CLAUDE_CONFIG_DIR:-~/.claude}/statusline-latest.json`
* Parsing `gh` output: stdout only, never `2>&1` (its stderr hints corrupt the value). An unexpected value is an error, not a state
* The Bash tool runs zsh: unquoted `$list` stays one word, so a command or loop over it silently finds nothing. Use an array, `${=list}` or `xargs`, and double-check empty results
* zsh: quote every URL and any argument containing `?`, `*` or `[`; unquoted, zsh globs it and aborts with `no matches found`
* zsh: never assign `status`, `ARGC`, `LINENO`, `PPID`, `HISTCMD` (read-only, kills the script) or `path`, `argv` (silently breaks `PATH`/arguments); use `run_state`, `dirs`, `args`
* zsh: brace a variable before a colon, `"${1}:refs/x"`: `$1:r` is a path modifier (strips the extension), even inside double quotes, so `"$1:refs/x"` silently becomes `<$1>efs/x`, and `git show $ref:relay/x` looks up `origin/mainelay/x`. Same for `:h`, `:t`, `:e` and others
* Never hit a rate limit: run scripted request loops (curl, `xargs -P`, browser `fetch`) sequentially, at least 3 s apart per host, 10 s for search or API endpoints. Prefer one listing (sitemap, index), cache to disk, watch `Retry-After` and `X-RateLimit-*`, stop at the first 429. Most care on my logged-in accounts: a ban hits me
