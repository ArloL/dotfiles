#!/usr/bin/env python3
"""Start a Claude Code cloud session from a brief in a file, wait for its report and print it. Ends, and so wakes whoever started it in the background, when the session is done, didn't start, went silent or overran."""
import argparse
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
from fcntl import ioctl
from pathlib import Path

ENVIRONMENT = Path.home() / ".local/state/cloud-sessions/environment"
ESCAPES = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]|[\x00-\x08\x0b-\x1f]")
FRAME = """{brief}

---
How to report. Nobody reads this chat or answers questions in it: only what you push to the branch `{branch}` arrives. If you need a decision, write the question into the report and finish.
1. Before anything else, in the clone of {repo}:
   git worktree add --detach /tmp/report && cd /tmp/report && git checkout --orphan {branch} && git rm -rfq . && echo started > report.md && git add report.md && git commit -m started && git push origin HEAD:refs/heads/{branch}
   Use exactly this branch name, whatever other branch you were told to work on. Only report.md ever goes on it; code goes on a branch of its own, if the brief asks for code.
2. While you work, push a commit there at least every {beat} minutes, its subject one line on where you are. Without one you count as stuck. Before a command that takes longer, push a commit that says so.
3. At the end, write the whole report to /tmp/report/report.md, replacing what is there, and push it with the commit subject `done`. Its first {summary} lines are all that is read at once: put the result and every finding there, a line each, and the details below under `##` headings. If you can't do the job, do the same and say why in the report.
4. Only once the `done` push has succeeded, and any code is pushed too, as your very last action: call `mcp__claude-code-remote__archive_session` on this session's own id, which `mcp__claude-code-remote__get_session` without arguments gives as `ccr.id`, and on no other session. It waits for a person's approval; that is expected. If the tool is missing or refused, stop there.
The repository may be public: no e-mail addresses, credentials or personal notes in the report.
"""


SUMMARY = 25  # lines


def git(repo, *args, timeout=60):
    """stdout, or None if git failed."""
    try:
        out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout,
                             env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def create(repo, prompt, environment, model, seconds=120):
    """`claude --cloud` refuses to run without a terminal, so it gets a pseudo-terminal. Returns the session's id, or None, and what the screen said."""
    command = ["claude"]
    if environment:
        command += ["--settings", json.dumps({"remote": {"defaultEnvironmentId": environment}})]
    if model:
        command += ["--model", model]
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(repo)
        os.execvp("claude", [*command, "--cloud", prompt])
    ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
    raw, session, end = b"", None, time.monotonic() + seconds
    while time.monotonic() < end:
        if not select.select([fd], [], [], 1)[0]:
            continue
        try:
            chunk = os.read(fd, 65536)
        except OSError:  # it exited
            break
        if not chunk:
            break
        raw += chunk
        found = re.search(r"session_[A-Za-z0-9]{10,}", ESCAPES.sub("", raw.decode(errors="replace")))
        if found and not session:
            session, end = found.group(), min(end, time.monotonic() + 15)  # let it finish by itself
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    os.close(fd)
    os.waitpid(pid, 0)
    return session, ESCAPES.sub(" ", raw.decode(errors="replace"))


def wait(a, branch, session):
    """The last line for the caller, and the exit code."""
    start = moved = time.monotonic()
    head, subject, failed = None, None, 0
    again = f"--repo {a.repo} --brief {a.brief} --branch {branch}" + (f" --session {session}" if session else "")
    tell = f"look: https://claude.ai/code/{session}\nask it: claude -p \"...\" --cloud {session}\n" if session else ""
    tell += f"wait on: python3 -I {Path(__file__).resolve()} wait {again}"
    while True:
        now = time.monotonic()
        listed = git(a.repo, "ls-remote", "--heads", "origin", f"refs/heads/{branch}")
        fetched = listed
        if listed and listed.split()[0] != head:
            sha = listed.split()[0]
            fetched = git(a.repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin", sha)
            if fetched is not None:
                head, moved = sha, now
                subject = (git(a.repo, "log", "-1", "--format=%s", sha) or "").strip()
        failed = failed + 1 if fetched is None else 0
        if failed >= 3:
            return f"POLLS FAIL: git ls-remote or fetch failed 3 times in a row\n{tell}", 1
        if subject == "done":
            return finish(a, branch, head)
        last = f"last progress: {subject or 'none'}"
        if not head and now - start > a.start * 60:
            return f"NOT STARTED: no branch {branch} after {a.start:g} min\n{tell}", 1
        if head and now - moved > a.silent * 60:
            return f"SILENT for {a.silent:g} min, {last}\n{tell}", 1
        if now - start > a.deadline * 60:
            return f"OVERRUN after {a.deadline:g} min, {last}\n{tell}", 1
        time.sleep(a.poll)


def finish(a, branch, head):
    report = git(a.repo, "show", f"{head}:report.md")
    if not report:
        return f"DONE, but without report.md; branch {branch} kept", 1
    saved = a.brief.with_name(f"{a.brief.stem}.report.md")
    saved.write_text(report)
    if git(a.repo, "ls-tree", "-r", "--name-only", head) != "report.md\n":
        kept = f"branch {branch} kept: it holds more than the report"
    elif git(a.repo, "push", "--quiet", f"--force-with-lease=refs/heads/{branch}:{head}", "origin",
             f":refs/heads/{branch}") is None:
        kept = f"branch {branch} could not be deleted"
    else:
        kept = "branch deleted"
    return f"{brief_view(report)}\n\nDONE: report saved to {saved}, {kept}", 0


def brief_view(report):
    """The report's first lines, and where the headings of the rest are, to read on from the file."""
    lines = report.rstrip().splitlines()
    shown, rest = lines[:SUMMARY], lines[SUMMARY:]
    if rest:
        shown.append(f"\n{len(rest)} more lines in the file:")
        shown += [f"{n}: {line}" for n, line in enumerate(rest, SUMMARY + 1) if line.startswith("#")]
    return "\n".join(shown)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["run", "wait"], help="run: start a session and wait; wait: only wait, for one already started")
    p.add_argument("--repo", type=Path, required=True, help="a local checkout, on a branch that is pushed: the session clones that branch from GitHub")
    p.add_argument("--brief", type=Path, required=True, help="file with the job; the report is saved beside it")
    p.add_argument("--branch", help="for the report, default claude/report-<brief's name>-<time>")
    p.add_argument("--session", help="with wait: the session's id, for the links")
    p.add_argument("--environment", help=f"id of the cloud environment, default the content of {ENVIRONMENT}, else the /remote-env pick")
    p.add_argument("--model")
    p.add_argument("--deadline", type=float, default=90, help="minutes in all")
    p.add_argument("--silent", type=float, default=30, help="minutes without a push")
    p.add_argument("--start", type=float, default=10, help="minutes until the first push")
    p.add_argument("--poll", type=float, default=30, help="seconds between polls, at least 10")
    a = p.parse_args()
    a.repo, a.brief, a.poll = a.repo.resolve(), a.brief.resolve(), max(a.poll, 10)

    branch, session = a.branch, a.session
    if a.command == "wait":
        if not branch:
            p.error("wait needs --branch")
    else:
        branch = branch or f"claude/report-{re.sub('[^a-z0-9]+', '-', a.brief.stem.lower()).strip('-')}-{time.strftime('%m%d%H%M%S')}"
        local = (git(a.repo, "rev-parse", "HEAD") or "").strip()
        on = (git(a.repo, "branch", "--show-current") or "").strip()
        if not on or git(a.repo, "merge-base", "--is-ancestor", local, f"refs/remotes/origin/{on}") is None:
            sys.exit(f"NOT STARTED: {a.repo} is not on a pushed branch, the session would not see its commits")
        environment = a.environment or (ENVIRONMENT.read_text().strip() if ENVIRONMENT.exists() else None)
        prompt = FRAME.format(brief=a.brief.read_text().strip(), branch=branch, repo=a.repo.name, beat=max(a.silent // 2, 1), summary=SUMMARY)
        session, screen = create(a.repo, prompt, environment, a.model)
        log = Path(tempfile.gettempdir()) / f"{branch.replace('/', '-')}.screen.txt"
        log.write_text(screen)
        if not session:
            sys.exit(f"NOT STARTED: claude --cloud named no session; its screen: {log}\n{' '.join(screen.split())[-600:]}")
        print(f"started {session}, report on {branch}", flush=True)
    text, code = wait(a, branch, session)
    print(text)
    sys.exit(code)


if __name__ == "__main__":
    main()
