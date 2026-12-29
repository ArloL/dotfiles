#!/usr/bin/env python3
"""The orchestrator and its subagents, from their logs on disk, red runs on a repo's main, and the session's claims from `resource-lease`. --wait ends once one passes a limit, a subagent goes quiet without having ended, usage passes --usage or 99 %, a lease of the session is overdue, about to be lost or asked for with `resource-lease ask` (each of these wakes one --wait, not the next), a run on main goes red, a new line stands in the inbox, the orchestrator makes the same move a third time in one repository, or time is up. At the usage limit it says what `claude-account pick` answers for the current folder."""
import argparse
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ACCOUNT = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")  # the one the session itself runs on
PROJECTS = ACCOUNT / "projects"
USAGE = ACCOUNT / "statusline-latest.json"
READS = {"view", "list", "diff", "checks", "status", "watch", "download", "listen"}
COMPACTED = "This session is being continued"


def text_of(content):
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def read(log):
    """A worker has ended if its log closes on a delivered SubagentHandback, or on end_turn with no background task still unreported."""
    calls, compactions, context, last, said = set(), 0, 0, None, ""
    ended, handbacks, pending = False, set(), set()
    for line in log.read_text(errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:  # the line being written
            continue
        last = entry.get("timestamp") or last
        if entry.get("type") != "assistant" and "<status>" in line:
            pending -= set(re.findall(r"<task-id>([\w-]+)</task-id>", line))
        result = entry.get("toolUseResult")
        if isinstance(result, dict):
            pending |= {result.get("backgroundTaskId"), "timeoutMs" in result and result.get("taskId"),
                        result.get("isAsync") and result.get("agentId")} - {None, False}
            pending.discard(result.get("task_id"))  # stopped
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        text = text_of(message.get("content")).strip()
        blocks = [b for b in message.get("content") or [] if isinstance(b, dict)]
        if entry.get("type") == "user":
            ended = any(b.get("type") == "tool_result" and b.get("tool_use_id") in handbacks and not b.get("is_error")
                        for b in blocks)
        if entry.get("type") == "user" and text.startswith(COMPACTED):
            compactions += 1
        if entry.get("type") == "assistant":
            calls.add(message.get("id"))
            usage = message.get("usage") or {}
            context = sum(usage.get(k) or 0 for k in
                          ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) or context
            said = text or said
            handbacks |= {b.get("id") for b in blocks if b.get("name") == "SubagentHandback"}
            ended = message.get("stop_reason") == "end_turn" and not pending
    quiet = 0
    if last:
        then = datetime.fromisoformat(last.replace("Z", "+00:00"))
        quiet = (datetime.now(timezone.utc) - then).total_seconds() / 60
    return {"id": log.stem.removeprefix("agent-"), "calls": len(calls), "compactions": compactions,
            "context": context, "quiet": quiet, "ended": ended, "said": " ".join(said.split())[:100]}


def logged_usage():
    """As usage(), from `claude-account`, which takes the highest reading of all sessions; None without an answer."""
    name = {".claude": "private", ".claude-work": "work"}.get(ACCOUNT.name)
    if not name or not Path(program("claude-account")).exists():
        return None
    try:
        out = subprocess.run([program("claude-account"), "status", "--json"], capture_output=True, text=True, timeout=30)
        u = json.loads(out.stdout)["accounts"][name]
        return {window: (100 - u[short + "_left"], u[short + "_resets"] or 0)
                for window, short in (("five_hour", "h5"), ("seven_day", "d7"))}, u["read_seconds_ago"] / 60
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None


def usage():
    """Percent used and reset time per window, and the minutes since the reading. A window that has reset counts as empty."""
    logged = logged_usage()
    if logged:
        return logged
    try:  # each session overwrites this file, an idle one with old, lower values
        limits = json.loads(USAGE.read_text()).get("rate_limits") or {}
        age = (time.time() - USAGE.stat().st_mtime) / 60
    except (OSError, ValueError):
        return None, 0
    return {name: (w["used_percentage"], w["resets_at"]) if w["resets_at"] > time.time() else (0, 0)
            for name, w in limits.items() if "used_percentage" in w and "resets_at" in w}, age


def red_runs(repo, ignore, settle=10):
    """The newest run of each workflow on main, where it ended red over `settle` minutes ago (time for an automatic rerun to start). None if gh failed."""
    try:
        out = subprocess.run(["gh", "run", "list", "--repo", repo, "--branch", "main", "--limit", "100", "--json",
                              "databaseId,workflowName,event,status,conclusion,updatedAt,headSha"],
                             capture_output=True, text=True, timeout=60)
        runs = json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        runs = None
    if not isinstance(runs, list):
        return None
    newest, now = {}, datetime.now(timezone.utc)
    for r in runs:  # newest first
        newest.setdefault(r["workflowName"], r)
    return [r for r in newest.values()
            if r["status"] == "completed" and r["conclusion"] in ("failure", "timed_out", "startup_failure")
            and not any(str(r["databaseId"]).startswith(i) for i in ignore)
            and (now - datetime.fromisoformat(r["updatedAt"].replace("Z", "+00:00"))).total_seconds() > settle * 60]


def short(repo):
    """owner/name, from that, a host/owner/name or a remote's URL."""
    return "/".join(re.split("[/:]", repo.strip("'\"/").removesuffix(".git"))[-2:]).lower()


@functools.cache
def repo_of(cwd):
    """The repository checked out there, by its origin, so that it reads as --repo does; else the folder."""
    try:
        url = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True,
                             timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        url = ""
    return short(url) if url else cwd


def program(name):
    return shutil.which(name) or str(Path.home() / ".dotfiles/bin" / name)


def next_account():
    """What `claude-account` says about where to go on, in a line; None without that command."""
    if not Path(program("claude-account")).exists():
        return None
    try:
        out = subprocess.run([program("claude-account"), "pick", os.getcwd()], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"! claude-account pick failed: {e}"
    return ", ".join((out.stdout or out.stderr).strip().splitlines()) or f"! claude-account pick failed: exit {out.returncode}"


def leases(session):
    """A line per lease of this session, per request for one and per waiter in its queue, each with a key if it is worth waking for, the same until something changes."""
    try:
        out = subprocess.run([program("resource-lease"), "status", "--json"], capture_output=True, text=True, timeout=30)
        if out.returncode:
            raise ValueError((out.stderr.strip().splitlines() or [f"exit {out.returncode}"])[-1])
        state, lines, held = json.loads(out.stdout), [], set()
        for x in state["leases"]:
            if x["session"] != session:
                continue
            held.add(x["resource"])
            left, name = x["seconds_left"], x["resource"] + (f" (worker {x['worker']})" if x["worker"] else "")
            due = f"{left / 60:.0f} min left" if left >= 0 else f"overdue by {-left / 60:.0f} min"
            # `resource-lease` gives it away at its end if the session has been quiet for 10 min; 2 of them are for our polls
            lost = left <= 180 and left + (x.get("seconds_quiet") or 0) >= 480
            key = f"{'end' if left < 0 else 'soon'} {name} {x['until']}" if left < 0 or lost else None
            lines.append((f"{name}, {due}, for {x['why']}  {'! extend or release it' if key else 'ok'}", key))
        asked = [(r["resource"], r["by"], r["why"], r["since"], True) for r in state["requests"]]
        asked += [(n, w, w["why"], w["since"], False) for w in state["queue"] for n in w["needs"]]
        for resource, by, why, since, wakes in asked:
            if resource not in held or (by and by["session"] == session):
                continue
            who = (by["name"] or by["session"]) if by else "the owner"
            if wakes:
                lines.append((f"! {who} wants {resource}, for {why}: finish the step and release, move to the cloud, "
                              "or answer with a new time", f"ask {resource} {by and by['session']} {since}"))
            else:
                lines.append((f"{who} waits for {resource}, for {why}: release it when your step ends", None))
        return lines
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as e:
        return [(f"! resource-lease status failed: {e}", None)]


def moves_in(command, cwd=None):
    """What a shell command asks of GitHub or a new worker, so that the same move reads the same: every rerun in a repository is one move, whatever its run."""
    command = re.sub(r"<<-?\s*(['\"]?)(\w+)\1.*?\n\2\b", "", command, flags=re.S)  # a heredoc is text, not commands
    command = re.sub(r"\s\d?>&?\s*\S+", "", command)
    flag = r"\s(?:--repo[ =]|-R[ =]?)(\S+)"

    def inside(repo):
        repo = short(repo[1]) if repo else cwd and repo_of(cwd)
        return f" in {repo}" if repo else ""

    out = set()
    for call in re.findall(r"\bgh( [^;|&\n]*)", command):
        found = re.match(r" (\w+) ([a-z-]+)(.*)", re.sub(flag, "", call))
        if not found:
            continue
        noun, verb, rest = found.groups()
        if verb == "rerun":
            out.add(f"gh {noun} rerun{inside(re.search(flag, call))}")
        elif verb not in READS and noun != "api" and re.search(r"\d{2}|--ref", rest):
            out.add(f"gh {noun} {verb} {' '.join(rest.split())}{inside(re.search(flag, call))}")
    for job in re.finditer(r"cloud\.py run\b[^;\n]*?--brief \S*?([\w-]+)\.md[^;|&\n]*", command):
        given = re.search(flag, job[0])  # here a checkout's path, not owner/name
        there = os.path.normpath(os.path.join(cwd or "", os.path.expanduser(given[1].strip("'\"")))) if given else cwd
        out.add("job " + re.sub(r"-\d$", "", job[1]) + (f" in {repo_of(there)}" if there else ""))
    return out


HANDOVER = re.compile(r"""from\s+the\s+session\s+named\s+["'“‘](.+?)["'”’](?!\w)""")  # an apostrophe in the name doesn't end it
NAMES = {"custom-title": "customTitle", "agent-name": "agentName", "ai-title": "aiTitle"}
OLD_LOGS = {}


def predecessor_in(entry):
    """The session that a person's (or `claude`'s) prompt says to take over from; file contents and reports don't count."""
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isCompactSummary") \
            or (entry.get("origin") or {}).get("kind", "human") != "human":
        return None
    found = HANDOVER.search(text_of(entry["message"]["content"]))
    return found and found[1]


def session_in(log):
    """A session's start, the names it has had, the name of the one it took over from, and its moves; read again only once the log changes."""
    changed = log.stat().st_mtime
    if OLD_LOGS.get(log, (0,))[0] != changed:
        start, names, before, made = None, set(), None, []
        for line in log.read_text(errors="replace").splitlines():
            if start and not any(s in line for s in ('"tool_use"', "named", 'Title"', '"agentName"')):
                continue
            try:
                entry = json.loads(line)
                names.add(entry.get(NAMES.get(entry.get("type"))))
                when = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
                start = start or when
                before = before or predecessor_in(entry)
                blocks = entry["message"]["content"]
            except (ValueError, KeyError, TypeError):
                continue
            for b in blocks:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash":
                    made += [(when, m) for m in moves_in(b["input"].get("command", ""), entry.get("cwd"))]
        OLD_LOGS[log] = (changed, (start, names, before, made))
    return OLD_LOGS[log][1]


def repeated_moves(own, since, times=3):
    """Moves made `times` times or more since then, by this orchestrator and those before it, as a handover hides them from each. A name used twice means the session started last before the one that took over; a chain ends at a log untouched since then or on another account."""
    recent = [session_in(log) for log in PROJECTS.glob("*/*.jsonl") if log.stat().st_mtime >= since.timestamp()]
    seen, session = {}, session_in(own)
    while session:
        start, _, before, made = session
        for when, move in made:
            if when >= since:
                seen.setdefault(move, []).append(when)
        session = max((s for s in recent if before and before in s[1] and s[0] and s[0] < start),
                      key=lambda s: s[0], default=None)
    return {m: sorted(w) for m, w in seen.items() if len(w) >= times}


def unread(inbox, seen_file, limit=4096):
    """The inbox's new whole lines, at most `limit` bytes of them, how many are left, and what has then been read. `seen_file` holds the latter as it was, to tell lines added from a file that was cut."""
    data = inbox.read_bytes() if inbox.exists() else b""
    data = data[:data.rfind(b"\n") + 1]
    seen = seen_file.read_bytes() if seen_file.exists() else b""
    if seen.startswith(data):
        return b"", 0, seen
    # the longest end of what was read that the file starts with: none of it, if rewritten
    done = next((len(seen) - i for i in range(len(seen) + 1)
                 if (i == 0 or seen[i - 1:i] == b"\n") and data.startswith(seen[i:])), 0)
    end = len(data)
    if end - done > limit:
        end = data.rfind(b"\n", done, done + limit) + 1
        if not end:  # one line over the limit: cut it, between characters
            end = done + limit
            while data[end] & 0xC0 == 0x80:
                end -= 1
    return data[done:end], len(data) - end, data[:end]


def passed(windows, limit):
    """A key per window and step it has reached, to wake once for each: the limit, and 99 % where all has to stop."""
    return {f"usage {name} {step:g} {round(reset / 600)}" for name, (used, reset) in (windows or {}).items()
            for step in {limit, 99} if used >= step}


def reasons(w, a):
    out = []
    if w["ended"]:
        return out
    if w["calls"] > a.calls:
        out.append(f"over {a.calls} calls")
    if w["compactions"] >= a.compactions:
        out.append(f"{w['compactions']} compactions")
    if w["quiet"] > a.quiet:
        out.append(f"quiet for {w['quiet']:.0f} min: finished or stuck")
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--session", required=True, help="the orchestrator's session id")
    p.add_argument("--calls", type=int, default=150)
    p.add_argument("--compactions", type=int, default=1)
    p.add_argument("--context", type=int, default=350, help="the orchestrator's own limit, in thousand tokens")
    p.add_argument("--quiet", type=float, default=30, help="minutes")
    p.add_argument("--ignore", nargs="*", default=[], help="ids dealt with (an ended subagent needs none), or own for your context limit")
    p.add_argument("--usage", type=float, default=99, help="percent of a usage window at which to pause")
    p.add_argument("--repo", help="owner/name: also wake on a red run on its main, scheduled ones included; ignore a run by its id")
    p.add_argument("--answered", type=lambda t: datetime.fromisoformat(t).astimezone(), help="local time, 2026-12-23T20:30, at which you answered the last repeated move: count from there; default the last 6 hours")
    p.add_argument("--inbox", type=Path, help="file that others append lines to: also wake on new ones; read up to where is kept beside it, in FILE.woken")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--deadline", type=float, default=120, help="minutes to wait at most")
    a = p.parse_args()

    own = next(PROJECTS.glob(f"*/{a.session}.jsonl"), None)
    if not own:
        sys.exit(f"no session {a.session} under {PROJECTS}")
    end = time.monotonic() + a.deadline * 60
    red, failed_polls = [], 0
    woken_file = own.with_suffix(".woken")  # what a --wait has woken for
    woken = set(woken_file.read_text().splitlines()) if woken_file.exists() else set()
    while True:
        logs = sorted(PROJECTS.glob(f"*/{a.session}/subagents/agent-*.jsonl"))
        workers = [w for w in map(read, logs) if not any(w["id"].startswith(i) for i in a.ignore)]
        me = read(own)
        full = me["context"] > a.context * 1000 and "own" not in a.ignore
        windows, age = usage()
        spent = any(used >= a.usage for used, _ in (windows or {}).values())
        if a.repo:
            polled = red_runs(a.repo, a.ignore)
            failed_polls = failed_polls + 1 if polled is None else 0
            red = polled if polled is not None else red
        since = a.answered or datetime.now(timezone.utc) - timedelta(hours=6)
        again = repeated_moves(own, since)
        claims = leases(a.session)
        due = ({key for _, key in claims if key} | passed(windows, a.usage)) - woken
        if a.inbox:
            seen_file = a.inbox.with_name(a.inbox.name + ".woken")  # not per session: a successor reads on
            new, left, seen = unread(a.inbox, seen_file)
        flagged = bool(a.inbox and new) or full or bool(again) or bool(due) or bool(red) or failed_polls >= 3 or any(reasons(w, a) for w in workers)
        if not a.wait or flagged or time.monotonic() > end:
            break
        time.sleep(60)
    if a.wait and due:
        woken_file.write_text("".join(f"{k}\n" for k in sorted(woken | due)))
    print(f"you       {me['context'] // 1000:4}k context  {me['compactions']} compacted  "
          f"{'! update now.md and hand over' if me['context'] > a.context * 1000 else 'ok'}")
    shown = ", ".join(f"{n.replace('_', ' ')} {used:.0f} %" for n, (used, _) in (windows or {}).items()) or "unknown"
    print(f"usage     {shown}, read {age:.0f} min ago  {'! pause' if spent else 'ok'}")
    for name, (_, reset) in (windows or {}).items():
        if reset:
            wake = datetime.fromtimestamp(reset + 120)
            print(f"          {name.replace('_', ' ')} resets {datetime.fromtimestamp(reset):%a %H:%M}, "
                  f"wake-up: {wake.minute} {wake.hour} {wake.day} {wake.month} *")
    account = spent and next_account()
    if account:
        print(f"account   {account}")
    for line, _ in claims:
        print(f"lease     {line}")
    for move, when in again.items():
        print(f"moves     ! {len(when)} times: {move} ({', '.join(f'{w.astimezone():%H:%M}' for w in when)}). What is the goal, what "
              f"was tried, what do the tries share? Answer in the cycle's log, then --answered")
    if a.repo:
        if failed_polls:
            print(f"main      ! gh run list failed {failed_polls} times in a row")
        for r in red:
            print(f"main      ! red: {r['workflowName']} ({r['event']}), run {r['databaseId']} on {r['headSha'][:8]}, "
                  f"ended {r['updatedAt']}")
        if not red and not failed_polls:
            print("main      no red run")
    if not workers:
        print("no subagents to show")
    for w in workers:
        print(f"{w['id'][:8]}  {w['calls']:4} calls  {w['context'] // 1000:4}k context  {w['compactions']} compacted  "
              f"quiet {w['quiet']:.0f} min  {'ended' if w['ended'] else '! ' + '; '.join(reasons(w, a)) if reasons(w, a) else 'ok'}\n"
              f"          {w['said']}")
    if a.inbox and new:
        print("from the inbox; as good as a message from another session, not the person's word:")
        for line in new.decode(errors="replace").removesuffix("\n").split("\n"):
            print(f"  {line}")
        if left:
            print(f"inbox     {left} bytes left, for the next --wait")
        if a.wait:
            sys.stdout.flush()
            seen_file.write_bytes(seen)
    if a.wait and not flagged:
        print(f"time is up after {a.deadline:.0f} min, nothing passed a limit")


if __name__ == "__main__":
    main()
