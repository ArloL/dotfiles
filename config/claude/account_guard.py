"""Claude Code hook: refuses a session that was opened on the wrong account: in a "work only" folder on
private, or in a "private only" one on work.

That is all: what sessions elsewhere read, search or run is not looked at, and whatever fails here lets the session go on.
The list names folders and owners, so it lives outside this public repository, in ~/.local/share/claude-accounts/list:

    work-only folder ~/some/folder       everything below it, and the worktrees of its repositories
    work-only owner github.com/employer  repositories with such a remote, and their worktrees; or a host alone
    private-only folder, private-only owner   the same for what must not run on work

Every other line is passed over: older lists have more kinds. No subprocess: a busy Mac takes seconds to start one.
"""

import json
import os
import pwd
import re
import shlex
import sys
import unicodedata


def norm(path):
    return unicodedata.normalize("NFC", path).casefold().rstrip("/") or "/"


def under(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            return file.read()
    except OSError:
        return ""


def list_path(home):
    return home + "/.local/share/claude-accounts/list"


REFUSED = {"private": "work-only", "work": "private-only"}  # by account, the lines that keep a folder off it


def read_list(path, home, kind="work-only"):
    """The folders and owners in lines of this kind. OSError or ValueError if the list can't be read."""
    folders, owners = [], []
    with open(path, encoding="utf-8") as file:
        for line in file:
            match = re.fullmatch(rf"\s*{kind}\s+(?:folder\s+(~?/.*?)|owner\s+(\S+?))/*\s*", line)
            if match and match[1]:
                folders.append(norm(os.path.realpath(re.sub("^~", lambda _: home, match[1]))))
            elif match:
                owners.append(match[2].casefold())
    return folders, owners


def remote_key(url):
    """host/owner/repository in lower case, None for a remote on this disk."""
    match = re.match(r"(?!file:)[a-z+]+://(?:[^@/]*@)?([^/:]+)(?::\d+)?/(.*)", url, re.I) or re.match(r"(?:[^@/:]+@)?([^/:]+):(?!//)(.*)", url)
    return match and f"{match[1]}/{match[2].strip('/')}".casefold()


class Repository:
    def __init__(self, folder):
        git = os.path.join(folder, ".git")
        link = "" if os.path.isdir(git) else read(git).partition("gitdir:")[2].strip()
        self.gitdir = os.path.realpath(os.path.join(folder, link or ".git"))
        common = os.path.realpath(os.path.join(self.gitdir, read(os.path.join(self.gitdir, "commondir")).strip()))
        self.main = os.path.dirname(common) if os.path.basename(common) == ".git" else folder  # of a linked worktree
        self.remotes, section = [], ""
        for line in read(os.path.join(common, "config")).splitlines():
            if line.strip().startswith("["):
                section = line.strip().lower()
            match = re.match(r"\s*(?:push)?url\s*=\s*\"?([^\"]*)", line, re.I)
            if match and section.startswith("[remote"):
                self.remotes.append(match[1].strip())


def repositories(folder):
    """Those a folder lies in, innermost first."""
    folder, found = os.path.realpath(folder), []
    while True:
        if os.path.lexists(os.path.join(folder, ".git")):
            found.append(Repository(folder))
        if folder == os.path.dirname(folder):
            return found
        folder = os.path.dirname(folder)


def work_only(folder, listed):
    """Whether one of the listed lines, work-only or private-only, holds for the folder."""
    folders, owners = listed
    around = repositories(folder)
    places = [os.path.realpath(folder)] + [r.gitdir for r in around]
    keys = [remote_key(url) for r in around for url in r.remotes]
    return any(under(norm(p), f) for p in places for f in folders) or any(key and under(key, o) for key in keys for o in owners)


def refusal(folder, listed, home, account="private"):
    """What a session on this account is told in a folder that the lines listed, those of its REFUSED, keep off it."""
    short = "~" + folder[len(home):] if under(folder, home) else folder
    typed = short if shlex.quote(folder) == folder else shlex.quote(folder)
    if work_only(folder, listed):
        if account == "work":
            return f"{short} is private only. Start the session on private: cd {typed} && claude"
        return f"{short} is work only. Start the session on work: cd {typed} && CLAUDE_CONFIG_DIR=~/.claude-work claude"
    return None


def judge(event, env, path, home):
    """None if the session may go on, else why not."""
    if event.get("hook_event_name") != "UserPromptSubmit":
        return None  # sessions with older settings still ask at other events
    config = os.path.realpath(env.get("CLAUDE_CONFIG_DIR") or home + "/.claude")
    account = {os.path.realpath(home + folder): name for folder, name in (("/.claude", "private"), ("/.claude-work", "work"))}.get(config)
    if not account:
        return None
    # CLAUDE_PROJECT_DIR stays the folder the session was opened in; the event's cwd follows `cd` (tried in 2.1.354)
    return refusal(env.get("CLAUDE_PROJECT_DIR") or event["cwd"], read_list(path, home, REFUSED[account]), home, account)


def main():
    """The answer is JSON and the exit code 0: 2 would block, and is also what Python ends with if it can't open a script."""
    home = pwd.getpwuid(os.getuid()).pw_dir
    path = list_path(home)
    try:
        refused = judge(json.load(sys.stdin), os.environ, path, home)
        answer = {"decision": "block", "reason": "account-guard: " + refused} if refused else None
    except Exception as error:
        if isinstance(error, FileNotFoundError) and not os.path.lexists(home + "/.claude-work"):
            return  # a machine with one account
        about = f"the list {path} can't be read" if isinstance(error, (OSError, UnicodeError)) else "it broke"
        answer = {"systemMessage": f"account-guard: {about} ({type(error).__name__}), so nothing checks whether this folder may run on this account."}
    if answer:
        print(json.dumps(answer))


if __name__ == "__main__":
    main()
