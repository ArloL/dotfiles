"""Claude Code hook: keeps "work only" repositories away from every session not started for one.

Runs at UserPromptSubmit and PreToolUse, and where those don't fire: PreCompact (/compact of a
resumed session) and PreSkillShellCommand (commands a skill injects). Exit code 2 refuses and stderr says why.
The list names folders and owners, so it lives outside this public repository:

    work-only folder ~/some/folder       everything below it
    work-only owner github.com/employer  or a host alone
    either owner github.com/me
    either folder ~/some/repository      also what lies below it, if it has no remote

Whatever isn't named may be opened by no account. Only the hook's own command line
can pick another list (--list FILE). No subprocess: a busy Mac takes seconds to start one.
"""

import fnmatch
import itertools
import json
import os
import re
import signal
import sys
import unicodedata

PATIENCE = 50  # seconds; the hook's timeout in settings.json is 60, this answers first
UNKNOWN = "\ue001"
QUOTED = 0xE100
GLOB = re.compile(r"[*?\[" + UNKNOWN + "]")


class Refused(Exception):
    pass


class Slow(BaseException):
    pass


class Unreadable(Exception):
    pass


def norm(path):
    path = unicodedata.normalize("NFC", path).casefold()
    if path.startswith("/system/volumes/data/"):
        path = path[len("/system/volumes/data"):]
    return path.rstrip("/") or "/"


def under(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def slug(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def read(path, size=1 << 18):
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            return file.read(size)
    except OSError:
        return ""


# --- the list and the classes of folders ---------------------------------------------------

class List:
    def __init__(self, path, home):
        self.path, self.spelled = path, {}
        self.folders, self.owners = {"work-only": [], "either": []}, {"work-only": [], "either": []}
        try:
            with open(path, encoding="utf-8") as file:
                lines = file.read().splitlines()
        except (OSError, UnicodeDecodeError) as error:
            raise Refused(f"the list {path} can't be read ({type(error).__name__}). Restore it; until then nothing runs.")
        for number, line in enumerate(lines, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(r"(work-only|either)\s+(folder|owner)\s+(\S.*)", line)
            value = match and match[3]
            if match and match[2] == "folder" and re.match(r"~?/", value):
                folder = os.path.realpath(home + value[1:] if value[0] == "~" else value)
                self.folders[match[1]].append(norm(folder))
                self.spelled[norm(folder)] = folder
            elif match and match[2] == "owner" and re.fullmatch(r"[\w-]+(\.[\w-]+)+(/[\w.-]+)*", value):
                self.owners[match[1]].append(value.casefold())
            else:
                raise Refused(f"line {number} of the list {path} is broken. Mend it; until then nothing runs.")
        if not self.folders["work-only"] and not self.owners["work-only"]:
            raise Refused(f"the list {path} names nothing work-only. Restore it; until then nothing runs.")
        names = [re.escape(owner.partition("/")[2] or owner) for owner in self.owners["work-only"]]
        self.owner_word = re.compile(r"(?<![\w.-])(?:" + "|".join(names) + r")(?![\w-])", re.I) if names else None

    def owner(self, kind, key):
        return any(under(key, owner) for owner in self.owners[kind])

    def names_owner(self, text):
        return bool(self.owner_word and self.owner_word.search(text.replace("%2F", "/").replace("%2f", "/")))

    def names_url(self, text):
        """A URL, or host/path or host:path, with a work-only host or owner in it."""
        text = text.replace("%2F", "/").replace("%2f", "/")
        for match in re.finditer(r"(?:[\w.+-]+@)?((?:[\w-]+\.)+[a-z][\w-]*)(?::\d+)?([/:][^\s'\"<>`]*)?", text, re.I):
            host = match[1].casefold()
            if not match[2] and "://" not in text[max(0, match.start() - 3):match.start()] and "@" not in match[0]:
                continue
            parts = re.split(r"[/:?&=+#]", (match[2] or "").casefold())
            for entry in self.owners["work-only"]:
                entry_host, _, owner = entry.partition("/")
                if owner and (owner in parts or host.split(".")[0] == owner or owner in "/".join(parts) and "/" in owner):
                    return True
                if not owner and (host == entry_host or host.endswith("." + entry_host)):
                    return True
        return False


def remote_key(url):
    """host/owner/repository, or None and a path for a remote on this disk."""
    match = re.match(r"(?:[a-z+]+)://(?:[^@/]*@)?([^/:]*)(?::\d+)?/(.*)", url, re.I)
    if match and url.lower().startswith("file:"):
        return None, "/" + match[2]
    match = match or re.match(r"(?:[^@/]+@)?([^/:]+):(.*)", url)
    if not match:
        return None, url
    return re.sub(r"\.git/?$", "", f"{match[1]}/{match[2].strip('/')}".casefold()), None


class Repository:
    def __init__(self, folder, gitdir):
        self.folder = folder
        common = read(os.path.join(gitdir, "commondir"), 4096).strip()
        common = os.path.normpath(os.path.join(gitdir, common)) if common else gitdir
        self.main = os.path.dirname(common) if os.path.basename(common) == ".git" else folder
        self.remotes = []
        section = ""
        for line in (read(os.path.join(common, "config")) + "\n" + read(os.path.join(gitdir, "config.worktree"))).splitlines():
            line = line.strip()
            if line.startswith("["):
                section = line.lower()
                line = line.partition("]")[2].strip()
            match = re.match(r"(?:push)?url\s*=\s*(.*)", line, re.I)
            if match and section.startswith("[remote"):
                self.remotes.append(match[1].strip().strip('"'))


class Folders:
    def __init__(self, names, home, temps):
        self.names, self.home, self.temps = names, home, [norm(os.path.realpath(t)) for t in temps]
        self.repositories, self.classes = {}, {}

    def temporary(self, path):
        path = norm(path)
        return any(under(path, t) for t in self.temps) or bool(
            re.match(re.escape(norm(self.home)) + r"/\.claude[^/]*/jobs/[^/]+/tmp(/|$)", path))

    def tilde(self, path):
        return "~" + path[len(self.home):] if under(path, self.home) else path

    def around(self, folder):
        """The repositories a folder lies in, innermost first."""
        if folder not in self.repositories:
            found = []
            git = os.path.join(folder, ".git")
            if os.path.isdir(git):
                found = [Repository(folder, git)]
            elif os.path.isfile(git):
                gitdir = read(git, 4096).partition("gitdir:")[2].strip()
                found = [Repository(folder, os.path.normpath(os.path.join(folder, gitdir)))]
            elif folder.endswith(".git") and os.path.isfile(os.path.join(folder, "HEAD")) and os.path.basename(folder) != ".git":
                found = [Repository(folder, folder)]
            parent = os.path.dirname(folder)
            self.repositories[folder] = found + (self.around(parent) if parent != folder else [])
        return self.repositories[folder]

    def work_folder(self, path):
        path = norm(path)
        if any(under(path, folder) for folder in self.names.folders["work-only"]):
            return True
        match = re.match(re.escape(norm(self.home)) + r"/\.claude[^/]*/projects/([^/]+)", path)
        return bool(match) and self.work_slug(match[1])

    def work_slug(self, name):
        return any((name.casefold() + "-").startswith(slug(folder) + "-") for folder in self.names.folders["work-only"])

    def of_repository(self, repository, depth=0):
        """work, either or unnamed, and for unnamed the line that would name it."""
        places = {norm(os.path.realpath(p)) for p in (repository.folder, repository.main)}
        if any(self.work_folder(p) for p in places):
            return "work", None
        strangers = []
        for url in repository.remotes:
            key, path = remote_key(url)
            if path is not None:
                path = os.path.realpath(os.path.join(repository.main, os.path.expanduser(path)))
                kind = self.of(path)[0] if depth < 3 else "unnamed"
                line = f"either folder {self.tilde(repository.main)}"
            else:
                kind = "work" if self.names.owner("work-only", key) else "either" if self.names.owner("either", key) else "unnamed"
                line = "either owner " + "/".join(key.split("/")[:2])
            if kind == "work":
                return "work", None
            if kind != "either":
                strangers.append(line)
        if any(p in self.names.folders["either"] for p in places):
            return "either", None
        if strangers:
            return "unnamed", strangers[0]
        if repository.remotes or any(under(p, f) for p in places for f in self.names.folders["either"]):
            return "either", None
        return "unnamed", f"either folder {self.tilde(repository.main)}"

    def of(self, path):
        """Class of a path, the repository's folder, and the line that would name it."""
        real = os.path.realpath(path)
        if self.work_folder(path) or self.work_folder(real):
            return "work", real, None
        folder = real if os.path.isdir(real) else os.path.dirname(real)
        if folder not in self.classes:
            around = self.around(folder)
            answer = ("ordinary", folder, None)
            for i, repository in enumerate(around):
                kind, line = self.of_repository(repository)
                if kind == "work" or not i:
                    answer = kind, repository.main, line
                if kind == "work":
                    break
            self.classes[folder] = answer
        return self.classes[folder]

    def private_matter(self, folder):
        """Unnamed repositories tools must keep out of: not caches, plugins, package managers or temporary clones."""
        inner = folder[len(self.home):]
        return under(folder, self.home) and "/." not in inner and not inner.startswith("/Library/") and not self.temporary(folder)

    def below(self, folder, depth=None):
        """The first work-only or unnamed place a search from this folder gets into."""
        here = norm(os.path.realpath(folder))
        for root in self.names.folders["work-only"]:
            if under(root, here) and root != here and (
                    depth is None or depth > root[len(here):].strip("/").count("/") + 1):
                return "work", self.names.spelled[root], None
        for config in ".claude", ".claude-work":
            projects = os.path.join(self.home, config, "projects")
            if under(norm(projects), here) and depth is None:
                for name in self.children(projects):
                    if self.work_slug(name):
                        return "work", os.path.join(projects, name), None
        if self.around(os.path.realpath(folder)):
            return None
        todo, budget = [(os.path.realpath(folder), 1)], 2000
        while todo and budget > 0:
            parent, level = todo.pop(0)
            for name in self.children(parent)[:budget]:
                budget -= 1
                child = os.path.join(parent, name)
                if os.path.lexists(os.path.join(child, ".git")):
                    kind, root, line = self.of(child)
                    if (depth is None or depth > level) and self.closed(kind, root):
                        return kind, root, line
                elif level < 2 and not name.startswith(".") and os.path.isdir(child):
                    todo.append((child, level + 1))
        return None

    def closed(self, kind, root):
        return kind == "work" or kind == "unnamed" and self.private_matter(root)

    @staticmethod
    def children(folder):
        try:
            return sorted(os.listdir(folder))
        except OSError:
            return []


# --- what a session may do -----------------------------------------------------------------

class Session:
    def __init__(self, event, env, names, home, temps):
        self.names, self.home, self.env = names, home, env
        self.folders = Folders(names, home, temps)
        self.cwd = event.get("cwd") or "/"
        self.account = self.account_of(env.get("CLAUDE_CONFIG_DIR"))
        if not self.account:
            raise Refused(f"{env.get('CLAUDE_CONFIG_DIR')!r} is no known account. "
                          "Start with CLAUDE_CONFIG_DIR unset (private) or ~/.claude-work (work).")
        starts = [env.get("CLAUDE_PROJECT_DIR") or self.cwd]
        first = re.search(r'"cwd":\s*("(?:[^"\\]|\\.)*")', read(event.get("transcript_path") or "", 1 << 16))
        if first:
            starts.append(json.loads(first[1]))
        kinds = [self.folders.of(start) for start in starts]
        self.start = next((k for k in kinds if k[0] == "work"), None) or next(
            (k for k in kinds if k[0] == "unnamed"), kinds[0])
        self.work = self.start[0] == "work"
        self.allow(self.start)
        self.origin = starts[0]

    def account_of(self, folder):
        if folder is None:
            return "private"
        folder = os.path.realpath(folder)
        return {os.path.realpath(self.home + "/.claude"): "private",
                os.path.realpath(self.home + "/.claude-work"): "work"}.get(folder)

    def allow(self, place):
        kind, root, line = place
        if kind == "unnamed":
            self.refuse_unnamed(root, line)
        if kind == "work" and self.account != "work":
            raise Refused(f"{self.folders.tilde(root)} is work only and this is the private account. Start it on work: "
                          f"cd FOLDER && CLAUDE_CONFIG_DIR=~/.claude-work claude --bg 'Read PATH'")

    def refuse_unnamed(self, root, line):
        raise Refused(f"{self.folders.tilde(root)} is not named in {self.names.path}, so no account may open it. "
                      f"Only the user may add a line there, for example: {line}")

    def refuse_work(self, what):
        raise Refused(f"{what} is work only and this session wasn't started for it. Leave it out (name the folders to search), "
                      "or start a session for it on work: cd FOLDER && CLAUDE_CONFIG_DIR=~/.claude-work claude --bg 'Read PATH'")

    def refuse_list(self):
        raise Refused(f"the list {self.names.path} is changed by the user only. Tell them the line to add.")

    def path(self, path, mode="use", depth=None, cwd=None):
        """mode: use, search (with everything below) or write."""
        cwd = cwd or self.cwd
        if path[:1] == "~" and path[1:2] in ("", "/"):
            path = self.home + path[1:]
        path = os.path.normpath(os.path.join(cwd, path))
        listed = norm(os.path.realpath(self.names.path))
        if mode == "write" and not GLOB.search(path) and under(listed, norm(os.path.realpath(path))):
            self.refuse_list()
        if GLOB.search(path):
            place = self.glob(path, mode)
        else:
            place = self.folders.of(path)
            if not self.folders.closed(place[0], place[1]) and mode == "search" and not self.work:
                place = self.folders.below(path, depth) or place
        if place[0] == "unnamed" and self.folders.closed(place[0], place[1]):
            self.refuse_unnamed(place[1], place[2])
        if place[0] == "work" and not self.work:
            self.refuse_work(self.folders.tilde(place[1]))
        if self.work and mode == "write" and place[0] != "work" and not self.folders.temporary(os.path.realpath(path)) \
                and not path.startswith("/dev/"):
            raise Refused(f"{self.folders.tilde(path)} lies outside the work-only folders, and a work-only session writes "
                          "nowhere else. Write it below its own folder or to a temporary file.")

    def glob(self, path, mode):
        parts = path.split("/")
        cut = next(i for i, part in enumerate(parts) if GLOB.search(part))
        base = os.path.realpath("/".join(parts[:cut]) or "/")
        rest = [norm(part.replace(UNKNOWN, "*")) for part in parts[cut:]]
        place = self.folders.of(base)
        if self.folders.closed(place[0], place[1]) or self.work:
            return place
        wanted = [p for p in norm(base).split("/") if p] + rest
        for root in self.names.folders["work-only"]:
            for i, part in enumerate(root.strip("/").split("/")):
                if i >= len(wanted):
                    if mode != "search":
                        break
                    return "work", self.names.spelled[root], None
                if wanted[i] == "**":
                    return "work", self.names.spelled[root], None
                if not fnmatch.fnmatchcase(part, wanted[i]):
                    break
            else:
                return "work", self.names.spelled[root], None
        if not self.folders.around(base):
            for name in self.folders.children(base)[:500]:
                child = os.path.join(base, name)
                if fnmatch.fnmatchcase(norm(name), rest[0]) and os.path.lexists(os.path.join(child, ".git")):
                    found = self.folders.of(child)
                    if self.folders.closed(found[0], found[1]):
                        return found
        return place

    def owner(self, text, anywhere=False):
        """anywhere: a bare owner name counts too, not only one in a URL."""
        if not self.work and (self.names.names_url(text) or anywhere and self.names.names_owner(text)):
            self.refuse_work("an owner named here")

    # tools

    TEXT = {"message", "prompt", "content", "old_string", "new_string", "summary", "description", "questions", "query",
            "pattern", "args", "caption", "reason", "plan", "title", "name", "text"}

    def tool(self, name, given):
        if name.lower() in ("bash", "monitor", "powershell"):
            command = given.get("command")
            if isinstance(command, str) and not (not self.work and self.clean_start(command)):
                Shell(self).run_text(command)
            return
        if name in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit"):
            mode = "use" if name == "Read" else "write"
            for key in "file_path", "notebook_path":
                if given.get(key):
                    self.path(given[key], mode)
            return
        if name in ("Glob", "Grep"):
            path = given.get("path") or self.cwd
            if name == "Grep":
                self.path(path, "search")
            else:
                self.path(path)
                self.path(os.path.join(path, os.path.expanduser(given.get("pattern") or "*")), "glob")
            return
        everything = json.dumps(given, ensure_ascii=False)
        if name == "RemoteTrigger" or given.get("isolation") == "remote":
            self.owner(everything, True)
            for path in embedded(everything):
                self.path(path)
        self.walk(given)

    def walk(self, value, key=""):
        if isinstance(value, dict):
            for k, v in value.items():
                self.walk(v, k)
        elif isinstance(value, list):
            for v in value:
                self.walk(v, key)
        elif isinstance(value, str) and key not in self.TEXT:
            self.owner(value)
            value = value[7:] if value.startswith("file://") else value
            if re.match(r"~?/", value) and "\n" not in value and len(value) < 1000:
                self.path(value)

    def prompt(self, event):
        self.allow_cwd()
        for match in re.finditer(r"(?:^|(?<=\s))@(?:\"([^\"\n]+)\"|(\S+))", event.get("prompt") or ""):
            self.path(match[1] or match[2])
        for attachment in event.get("attachments") or []:
            if isinstance(attachment, dict) and attachment.get("file_path"):
                self.path(attachment["file_path"])

    def allow_cwd(self):
        if not self.work and self.folders.of(self.cwd)[0] == "work":
            self.refuse_work(self.folders.tilde(self.cwd))

    # starting sessions

    CLEAN = re.compile(
        r"cd\s+(['\"]?)(?P<folder>[\w@%+.,/~-]+)\1\s*&&\s*CLAUDE_CONFIG_DIR=(?P<account>[\w./~-]+)\s+claude\s+(?:--bg|--background)"
        r"(?:\s+--(?:model|effort|permission-mode)[ =][\w.-]+)*(?:\s+--)?"
        r"\s+(['\"]?)(?:Read )?(?P<path>[\w@%+.,/~-]+)\4\s*(?:>\s*/dev/null\s*)?(?:2>&1\s*)?")

    def clean_start(self, command):
        """The one way from another session into a work-only folder: on work, in the background, told only a path."""
        match = self.CLEAN.fullmatch(command.replace("\\\n", " ").strip())
        if not match:
            return False
        def full(path, cwd):
            return os.path.join(cwd, self.home + path[1:] if path.startswith("~/") else path)
        folder = full(match["folder"], self.cwd)
        path = full(match["path"], folder)
        return (self.account_of(full(match["account"], self.cwd)) == "work" and self.folders.of(folder)[0] == "work"
                and self.folders.of(path)[0] == "work" and os.path.exists(path))

    NO_SESSION = {"agents", "stop", "kill", "rm", "auth", "auto-mode", "doctor", "gateway", "import", "install", "mcp",
                  "plugin", "plugins", "purge", "setup-token", "update", "upgrade", "accept-program"}

    def claude(self, args, cwd, account):
        if args[:1] and args[0] in self.NO_SESSION or set(args) & {"--help", "-h", "--version", "-v"}:
            return
        account = self.account if account == "same" else self.account_of(account)
        if not account:
            raise Refused("this starts Claude on no known account. Leave CLAUDE_CONFIG_DIR out, or write it as ~/.claude-work.")
        if args[:1] and args[0] in ("logs", "attach", "respawn"):
            if account != self.account:
                raise Refused("a session of the other account stays there. Open it in a terminal.")
            return
        options = {}
        for i, arg in enumerate(args):
            if arg.startswith("--"):
                name, equal, value = arg.partition("=")
                options.setdefault(name, []).append(value if equal else args[i + 1] if i + 1 < len(args) else "")
        settings = options.get("--settings", [])
        full = any(os.path.realpath(os.path.join(cwd, re.sub("^~", self.home, s))) ==
                   os.path.realpath(self.home + "/.claude/settings.json") for s in settings if len(s) < 1000)
        off = any(word in s or len(s) < 1000 and word in read(os.path.join(cwd, re.sub("^~", self.home, s)))
                  for s in settings for word in ("disableAllHooks", "CLAUDE_CONFIG_DIR"))
        if off or options.keys() & {"--bare", "--safe-mode", "--restricted"} or not full and any(
                "user" not in s.split(",") for s in options.get("--setting-sources", [])):
            raise Refused("this starts Claude without the account guard. Leave out --bare, --safe-mode, --restricted, "
                          "disableAllHooks and CLAUDE_CONFIG_DIR in --settings; with --setting-sources add --settings ~/.claude/settings.json.")
        if options.keys() & {"--cloud", "--environment", "--teleport"} or args[:1] == ["ultrareview"]:
            for arg in args:
                self.owner(arg, True)
        for folder in options.get("--add-dir", []):
            self.path(folder, cwd=cwd)
        work = self.folders.of(cwd)[0] == "work"
        if work and account != "work":
            raise Refused(f"{self.folders.tilde(cwd)} is work only and this would start it on the private account.")
        if work and not self.work:
            raise Refused("a work-only session is started from here only as: "
                          "cd FOLDER && CLAUDE_CONFIG_DIR=~/.claude-work claude --bg 'Read PATH', PATH being a file in FOLDER.")
        if self.work and not work:
            raise Refused("a work-only session starts no session outside the work-only folders: the prompt would carry work out.")


# --- shell commands ------------------------------------------------------------------------

def embedded(text):
    """Absolute and ~ paths inside code or prose."""
    text = re.sub(r"\$\{?HOME\}?", "~", text)
    text = re.sub(r"Path\.home\(\)\s*/\s*(['\"])", r"\1~/", text)
    text = re.sub(r"Path\.home\(\)|expanduser\((['\"])~\1\)", " ~/ ", text)
    text = re.sub(r"(?:process\.env\.HOME|(?:os\.environ|ENV)\[['\"]HOME['\"]\])\s*\+\s*(['\"])/", r"\1~/", text)
    return [m[0] for m in re.finditer(r"(?<![\w.$}/:*\\~)-])(?:~(?=/)|/[.@+-]*\w[\w.@+-]*)(?:/[^\s'\"`;|&<>(){}:,\\]*)?(?![\w])", text)
            if len(m[0]) < 1000] + re.findall(r"(?<=file://)/[^\s'\"`]+", text)


class Command:
    def __init__(self):
        self.words, self.redirects, self.heres, self.nested = [], [], [], []

    def __bool__(self):
        return bool(self.words or self.redirects or self.nested)


class Parser:
    """Splits a bash or zsh command; keeps quoted glob characters, variables and arrays apart."""

    def __init__(self, text):
        self.text, self.at, self.waiting = text, 0, []

    def peek(self, size=1):
        return self.text[self.at:self.at + size]

    def script(self, end=None):
        items, command, pattern = [], Command(), False

        def flush():
            nonlocal command
            if command:
                items.append(command)
            command = Command()

        while True:
            c = self.peek()
            if not c:
                if end:
                    raise Unreadable
                break
            if c == ")" and pattern:
                self.at += 1
                command, pattern = Command(), False
            elif c == ")":
                self.at += 1
                if end:
                    break
                flush()
            elif c in " \t\r":
                self.at += 1
            elif self.peek(2) == "\\\n":
                self.at += 2
            elif c == "\n":
                self.at += 1
                flush()
                self.here_documents()
            elif c == "#":
                stop = self.text.find("\n", self.at)
                self.at = len(self.text) if stop < 0 else stop
            elif self.peek(2) == "&>":
                self.at += 3 if self.peek(3) == "&>>" else 2
                self.redirect(command, ">")
            elif c in ";&|":
                pattern = pattern or self.peek(2) == ";;"
                while self.peek() and self.peek() in ";&|" and self.peek(2) != "&>":
                    self.at += 1
                flush()
            elif self.peek(2) == "((":
                stop = self.text.find("))", self.at)
                if stop < 0:
                    raise Unreadable
                self.at = stop + 2
            elif c == "(":
                self.at += 1
                if self.peek() == ")" and len(command.words) == 1:
                    self.at += 1
                    command = Command()
                elif command.words and command.words[0][0] in ("[[", "for", "case"):
                    self.script(")")
                else:
                    flush()
                    items.append("(")
                    items.extend(self.script(")"))
                    items.append(")")
            elif re.compile(r"\d*[<>]").match(self.text, self.at) and self.peek(2) not in ("<(", ">("):
                self.at = re.compile(r"\d*").match(self.text, self.at).end()
                operator = re.compile(r"<<<|<<-|<<|<>|<&|<|>>|>\||>&|>").match(self.text, self.at)[0]
                self.at += len(operator)
                self.redirect(command, operator)
            else:
                word = self.word(command)
                command.words.append(word)
                if word[0] == "esac":
                    pattern = False
                elif word[0] == "in" and command.words[0][0] == "case":
                    command.words = []
                    flush()
                    pattern = True
        flush()
        return items

    def redirect(self, command, operator):
        while self.peek() and self.peek() in " \t":
            self.at += 1
        if not self.peek() or self.peek() in "\n;|)":
            raise Unreadable
        word = self.word(command)[0]
        if operator in ("<<", "<<-"):
            self.waiting.append((command, plain(word), operator == "<<-"))
        elif operator == "<<<":
            command.heres.append(word)
        elif not (operator.endswith("&") and re.fullmatch(r"[\d-]+", word)):
            command.redirects.append((operator, word))

    def here_documents(self):
        for command, stop, indented in self.waiting:
            lines = []
            while True:
                if self.at >= len(self.text):
                    break
                line, _, _ = self.text[self.at:].partition("\n")
                self.at += len(line) + 1
                if (line.lstrip("\t") if indented else line) == stop:
                    break
                lines.append(line)
            command.heres.append("\n".join(lines))
        self.waiting = []

    def word(self, command):
        out, array = [], None
        while True:
            c = self.peek()
            if not c or c in " \t\r\n;&|)":
                break
            if c in "<>":
                if self.peek(2) not in ("<(", ">("):
                    break
                self.at += 2
                command.nested.append(self.script(")"))
                out.append(UNKNOWN)
            elif c == "(":
                text = "".join(out)
                if text.endswith("="):
                    self.at += 1
                    array = []
                    while True:
                        while self.peek() and self.peek() in " \t\r\n":
                            self.at += 1
                        if self.peek() == ")":
                            self.at += 1
                            break
                        before = self.at
                        array.append(self.word(command)[0])
                        if self.at == before:
                            raise Unreadable
                    break
                if self.text[self.at + 1:self.at + 2] == ")" and re.fullmatch(r"[\w.-]+", text):
                    break
                self.at += 1
                stop = self.text.find(")", self.at)
                if stop < 0:
                    raise Unreadable
                self.at = stop + 1
            elif c == "'":
                stop = self.text.find("'", self.at + 1)
                if stop < 0:
                    raise Unreadable
                out.append(quote(self.text[self.at + 1:stop]))
                self.at = stop + 1
            elif c == '"':
                self.at += 1
                while self.peek() != '"':
                    out.append(self.piece(command, True))
                self.at += 1
            else:
                out.append(self.piece(command, False))
        return "".join(out), array

    def piece(self, command, quoted):
        c = self.peek()
        if not c:
            raise Unreadable
        self.at += 1
        if c == "\\":
            following = self.peek()
            self.at += 1
            if following == "\n":
                return ""
            return ("\\" if quoted and following not in '$`"\\' else "") + quote(following)
        if c == "`":
            stop = self.at
            while self.text[stop:stop + 1] != "`":
                if stop >= len(self.text):
                    raise Unreadable
                stop += 2 if self.text[stop] == "\\" else 1
            command.nested.append(Parser(self.text[self.at:stop].replace("\\`", "`")).script())
            self.at = stop + 1
            return UNKNOWN
        if c != "$":
            return quote(c) if quoted else c
        if self.peek(2) == "((":
            stop = self.text.find("))", self.at)
            if stop < 0:
                raise Unreadable
            self.at = stop + 2
            return UNKNOWN
        if self.peek() == "(":
            self.at += 1
            command.nested.append(self.script(")"))
            return UNKNOWN
        if self.peek() == "{":
            start, level = self.at + 1, 0
            while True:
                here = self.peek()
                if not here:
                    raise Unreadable
                level += (here == "{") - (here == "}")
                self.at += 2 if here == "\\" else 1
                if not level:
                    break
            inside = self.text[start:self.at - 1]
            for match in re.finditer(r"\$\(", inside):
                command.nested.append(Parser(inside[match.end():]).script(")"))
            match = re.fullmatch(r"[=^~]*(?:\([^)]*\))?(\w+)(?:\[[^\]]*\])?", inside)
            return f"\ue002{match[1]}\ue003" if match else UNKNOWN
        if self.peek() == "'" and not quoted:
            stop = self.text.find("'", self.at + 1)
            if stop < 0:
                raise Unreadable
            text = self.text[self.at + 1:stop]
            self.at = stop + 1
            return quote(re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), text).replace("\\n", "\n"))
        match = re.compile(r"[A-Za-z_]\w*|[\d@*#?!$-]").match(self.text, self.at)
        if not match:
            return "$"
        self.at = match.end()
        return f"\ue002{match[0]}\ue003" if match[0][0].isalpha() or match[0][0] == "_" else UNKNOWN


def quote(text):
    return re.sub(r"[*?\[\]{}]", lambda m: chr(QUOTED + ord(m[0])), text)


def plain(text):
    return re.sub("[\ue100-\ue1ff]", lambda m: chr(ord(m[0]) - QUOTED), text)


def braces(text):
    match = re.search(r"\{([^{}]*,[^{}]*)\}", text)
    if not match:
        return [text]
    return [w for part in match[1].split(",")[:50] for w in braces(text[:match.start()] + part + text[match.end():])][:200]


SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
CODE = re.compile(r"(python|node|ruby|perl|php|deno|bun|osascript|swift|lua|tclsh|pypy|ipython|Rscript)[\d.]*$")
SILENT = {"echo", "printf", "print", ":", "true", "false", "exit", "return", "sleep", "kill", "wait", "[", "[[", "test", "alias",
          "set", "shift", "trap", "type", "which", "ssh", "say", "break", "continue", "read", "function", "whence", "setopt"}
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "}", "fi", "done", "esac", "time", "coproc"}
WRAPPERS = {"sudo", "env", "nohup", "nice", "command", "exec", "caffeinate", "stdbuf", "setsid", "doas", "builtin", "noglob",
            "nocorrect", "timeout", "gtimeout", "xargs", "lease", "mise", "parallel", "gtime", "script", "unbuffer", "arch"}
VALUED = {"sudo": "-u -g -C", "env": "-u -C -S", "nice": "-n", "timeout": "-s -k", "gtimeout": "-s -k", "exec": "-a",
          "xargs": "-I -n -P -L -d -E -s -J -R", "caffeinate": "-t -w", "stdbuf": "-i -o -e"}
SEARCH = {"rg", "ag", "ack", "fd", "find", "tree", "du", "tar", "zip", "rsync", "ditto", "tokei", "cloc", "scc", "ctags",
          "gitleaks", "ncdu", "gfind", "code", "cursor", "zed", "trufflehog", "semgrep", "7z", "open",
          "docker", "podman"}
RECURSIVE_FLAG = {"grep": "rR", "egrep": "rR", "fgrep": "rR", "ggrep": "rR", "ls": "R", "gls": "R", "cp": "rRa", "scp": "r",
                  "rm": "rR", "chmod": "R", "chown": "R", "diff": "r", "zgrep": "rR", "wc": "", "eza": "TR"}
PATTERN_FIRST = {"grep", "egrep", "fgrep", "ggrep", "zgrep", "rg", "ag", "ack", "fd", "sed", "gsed", "awk", "gawk", "jq", "yq"}
IN_CWD = {"rg", "ag", "ack", "fd", "tree", "du", "grep", "egrep", "fgrep", "ggrep", "ls", "gls", "find", "gfind", "tokei",
          "cloc", "scc", "ctags"}
WRITES_ALL = {"touch", "mkdir", "rm", "rmdir", "chmod", "chown", "truncate", "tee", "unlink", "mv", "shred", "patch"}
WRITES_LAST = {"cp", "ln", "rsync", "install", "ditto", "scp"}
MESSAGE = {"git": {"-m", "--message", "--trailer", "--author", "--grep", "-S", "-G"},
           "gh": {"-b", "--body", "-t", "--title", "-n", "--notes", "--subject", "-d", "--description", "--comment", "-c"}}
GIT_REMOTE = {"clone", "fetch", "pull", "push", "remote", "ls-remote", "submodule", "archive", "bundle"}
GIT_READS = {"log", "show", "diff", "status", "blame", "grep", "rev-parse", "ls-files", "cat-file", "ls-remote", "describe",
             "merge-base", "rev-list", "shortlog", "ls-tree", "name-rev", "for-each-ref", "check-ignore", "var", "version", "help"}
WALKS = re.compile(r"\bwalk|glob|listdir|scandir|iterdir|readdir|\*\*|subprocess|os\.system|grep|\bfind\b|Dir\[|exec")
WRITING = re.compile(r"['\"][waxr]\+?b?['\"]\s*\)|\bwrite|copy|move|rename|remove|unlink|mkdir|rmtree|symlink|makedirs")
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)(?:\[[^\]]*\])?\+?=(.*)", re.S)


class Shell:
    def __init__(self, session):
        self.session, self.cwd, self.vars, self.depth = session, session.cwd, {"HOME": [session.home]}, 0
        self.config = "same"

    def run_text(self, text):
        if self.depth > 6:
            return
        try:
            items = Parser(text).script()
        except (Unreadable, RecursionError):
            self.code(text)
            return
        self.depth += 1
        self.run(items)
        self.depth -= 1

    def run(self, items):
        scopes = []
        for item in items:
            if item == "(":
                scopes.append((self.cwd, self.config))
            elif item == ")":
                self.cwd, self.config = scopes.pop()
            else:
                self.command(item)

    def inside(self, items):
        cwd, config = self.cwd, self.config
        self.run(items)
        self.cwd, self.config = cwd, config

    def expand(self, text):
        parts = re.split("\ue002(\\w+)\ue003", text)
        choices = []
        for i, part in enumerate(parts):
            if not i % 2:
                choices.append([part])
            elif part == "PWD":
                choices.append([self.cwd or UNKNOWN])
            else:
                known = self.session.env.get(part)
                choices.append(self.vars.get(part) or ([known] if known else [UNKNOWN]))
        words = ["".join(choice) for choice in itertools.islice(itertools.product(*choices), 200)]
        return [w for word in words for w in braces(word)]

    def path(self, path, mode="use", depth=None, cwd=None):
        path = plain(path)
        cwd = cwd or self.cwd
        if not path or path[0] == UNKNOWN or "\n" in path or "\0" in path or len(path) > 1000:
            return
        if path[0] not in "/~":
            if not cwd:
                return
            path = os.path.join(cwd, path)
        if norm(os.path.realpath(re.sub("^~(?=/|$)", self.session.home, path))) == norm(os.path.realpath(self.session.names.path)):
            self.session.refuse_list()
        self.session.path(path, mode, depth, cwd or "/")

    def code(self, text, search=None):
        """Code of another language, or a command that can't be split: only written-out paths and URLs are seen."""
        self.session.owner(text)
        text = plain(text)
        mode = "search" if WALKS.search(text) else "use"
        if mode == "search" and self.cwd and not self.session.folders.around(os.path.realpath(self.cwd)):
            self.path(self.cwd, mode)
        for path in embedded(text):
            self.path(path, "write" if self.session.work and WRITING.search(text) and under(
                re.sub("^~", self.session.home, path), self.session.home) else mode)

    def argument(self, word, mode="use", cwd=None, depth=None):
        self.session.owner(plain(word))
        if word.startswith("file://"):
            word = word[7:]
        elif "://" in word:
            return
        if word.startswith("-"):
            if "=" not in word:
                for path in embedded(word[2:]):
                    self.path(path, mode, depth, cwd)
                return
            word = word.partition("=")[2]
        if re.search(r"\s", word):
            for path in embedded(plain(word)):
                self.path(path, mode, depth, cwd)
            if len(word) > 300 or not self.cwd or not os.path.lexists(os.path.join(self.cwd, plain(word))):
                return
        self.path(word, mode, depth, cwd)
        if "/" in word:
            for piece in re.split(r"[:=,@]", word)[0 if ":" in word else 1:]:
                if "/" in piece and piece != word:
                    self.path(piece, mode, depth, cwd)

    def assign(self, name, text, array):
        values = [w for t in (array if array is not None else [text]) for w in self.expand(t)]
        self.vars[name] = values[:200]
        for value in values:
            if re.match(r"~?/", value):
                self.path(value)
        if name == "GH_REPO":
            self.session.owner(" ".join(values), True)
        return values

    def command(self, command):
        for nested in command.nested:
            self.inside(nested)
        for operator, word in command.redirects:
            for target in self.expand(word):
                self.path(target, "write" if ">" in operator else "use")
        raw = list(command.words)
        while raw and raw[0][0] in KEYWORDS:
            raw.pop(0)
        if not raw:
            return
        first = raw[0][0]
        if first in ("for", "select", "foreach"):
            values = [w for text, _ in raw[3:] for w in self.expand(text)]
            for value in values:
                if "/" in value or GLOB.search(value):
                    self.path(value)
            if len(raw) > 1:
                self.vars[raw[1][0]] = values[:200] or [UNKNOWN]
            return
        if first in ("export", "local", "declare", "typeset", "readonly"):
            for text, array in raw[1:]:
                match = ASSIGNMENT.fullmatch(text)
                if match:
                    values = self.assign(match[1], match[2], array)
                    if match[1] == "CLAUDE_CONFIG_DIR":
                        self.config = values[0]
            return
        config = self.config
        while raw:
            match = ASSIGNMENT.fullmatch(raw[0][0])
            if not match:
                break
            before = self.vars.get(match[1])
            values = self.assign(match[1], match[2], raw[0][1])
            if match[1] == "CLAUDE_CONFIG_DIR":
                config = values[0]
            raw.pop(0)
            if raw and not ASSIGNMENT.fullmatch(raw[0][0]) and before is not None:
                self.vars[match[1]] = before
        if raw:
            self.execute([w for text, _ in raw for w in self.expand(text)], command.heres, config)

    def execute(self, argv, heres, config="same"):
        cwd = self.cwd
        while argv and os.path.basename(argv[0]) in WRAPPERS:
            wrapper = os.path.basename(argv.pop(0))
            if wrapper in ("lease", "mise", "script"):
                if "--" not in argv:
                    argv.insert(0, "wrapped-" + wrapper)
                    break
                argv = argv[argv.index("--") + 1:]
                continue
            valued = VALUED.get(wrapper, "").split()
            while argv:
                if wrapper == "env" and ASSIGNMENT.fullmatch(argv[0]):
                    name, value = ASSIGNMENT.fullmatch(argv.pop(0)).groups()
                    config = value if name == "CLAUDE_CONFIG_DIR" else config
                    self.argument(value) if "/" in value else None
                elif argv[0].startswith("-") and argv[0] != "-":
                    option = argv.pop(0)
                    if option == "--":
                        break
                    value = argv.pop(0) if option in valued and argv else ""
                    if wrapper == "env" and (value == "CLAUDE_CONFIG_DIR" or option in ("-i", "-uCLAUDE_CONFIG_DIR")):
                        config = None
                    elif wrapper == "env" and option == "-C":
                        self.path(value)
                        cwd = os.path.join(self.cwd or "/", value)
                else:
                    if wrapper in ("timeout", "gtimeout") and argv and re.fullmatch(r"[\d.]+[smhd]?", argv[0]):
                        argv.pop(0)
                    break
            if wrapper in ("xargs", "parallel"):
                argv = [a.replace("{}", UNKNOWN) for a in argv]
        if not argv:
            return
        program, args = os.path.basename(plain(argv[0])), argv[1:]
        session = self.session

        if program in ("cd", "pushd", "chdir"):
            target = next((a for a in args if not a.startswith("-")), "~" if not args else UNKNOWN)
            self.path(target)
            if target[0] == UNKNOWN or GLOB.search(target):
                self.cwd = None
            elif target[0] in "/~" or self.cwd:
                self.cwd = os.path.normpath(os.path.join(self.cwd or "/", re.sub("^~(?=/|$)", session.home, plain(target))))
            return
        if program == "unset":
            if "CLAUDE_CONFIG_DIR" in args:
                self.config = None
            return
        if program == "eval":
            self.run_text(plain(" ".join(args)))
            return
        if program in SILENT:
            return
        if cwd:
            self.path(cwd)
        if program == "claude":
            session.claude([plain(a) for a in args], cwd or "/", config and config != "same" and (
                UNKNOWN if UNKNOWN in config else os.path.join(cwd or "/", re.sub("^~(?=/|$)", session.home, config))) or config)
            return
        if program in SHELLS:
            for i, arg in enumerate(args):
                if re.fullmatch(r"-[a-z]*c[a-z]*", arg) and i + 1 < len(args):
                    saved = self.cwd, self.config
                    self.config = config
                    self.run_text(plain(args[i + 1]))
                    self.cwd, self.config = saved
                    return
            for here in heres:
                self.run_text(plain(here))
        elif CODE.match(program):
            for text in heres:
                self.code(text)
            for i, arg in enumerate(args):
                if re.fullmatch(r"-[A-Za-z]*[ceEp]", arg) and i + 1 < len(args):
                    self.code(args[i + 1])
                    args = args[:i] + args[i + 2:]
                    break
        self.arguments(program, args, cwd)

    def arguments(self, program, args, cwd):
        session = self.session
        flags = "".join(a[1:] for a in args if re.fullmatch(r"-[A-Za-z]+", a))
        search = program in SEARCH or any(f in flags for f in RECURSIVE_FLAG.get(program, "")) or "--recursive" in args
        mode, depth, base = "search" if search else "use", None, cwd

        if program in ("mdfind", "mdls", "locate"):
            only = args[args.index("-onlyin") + 1:][:1] if "-onlyin" in args else ["/"]
            for path in only if program != "mdls" and not any("kMDItemCFBundleIdentifier" in a for a in args) else []:
                self.path(path, "search")
            return
        if program in MESSAGE or program in ("glab", "hub"):
            skip, kept = MESSAGE.get(program, MESSAGE["gh"]), []
            i = 0
            while i < len(args):
                name = args[i].partition("=")[0]
                if name in skip or program == "git" and re.fullmatch(r"-[a-z]*m", name):
                    i += 1 if "=" in args[i] else 2
                    continue
                kept.append(args[i])
                i += 1
            args = kept
        if program in ("git", "tar", "make", "gmake", "ninja", "bsdtar") and "-C" in args[:-1]:
            folder = args[args.index("-C") + 1]
            self.path(folder)
            if folder[0] != UNKNOWN and (cwd or folder[0] in "/~"):
                base = os.path.join(cwd or "/", re.sub("^~(?=/|$)", session.home, plain(folder)))
        if program == "git":
            rest = list(args)
            while rest and rest[0].startswith("-"):
                rest = rest[2 if rest[0] in ("-C", "-c", "--git-dir", "--work-tree") else 1:]
            verb = rest[0] if rest else ""
            if verb in GIT_REMOTE:
                for arg in args:
                    session.owner(plain(arg), True)
            if session.work and verb and verb not in GIT_READS and base:
                self.path(base, "write")
        elif program in ("gh", "glab", "hub"):
            for arg in args:
                session.owner(plain(arg), True)

        if program in PATTERN_FIRST and not {"-e", "-f", "--files", "--regexp", "--file"} & set(args):
            index = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
            if program in ("sed", "gsed") and "-i" in args and index is not None and not args[index]:
                index += 1
            if index is not None:
                args = args[:index] + args[index + 1:]
        if program in ("find", "gfind"):
            paths = list(itertools.takewhile(lambda a: not re.match(r"[-(!]", plain(a)), args))
            if "-maxdepth" in args[:-1] and args[args.index("-maxdepth") + 1].isdigit():
                depth = int(args[args.index("-maxdepth") + 1])
            for path in paths:
                self.path(path, "search", depth)
            run = next((i for i, a in enumerate(args) if a.startswith("-exec") or a.startswith("-ok")), None)
            if run is not None:
                tail = [UNKNOWN if a == "{}" else a for a in itertools.takewhile(lambda a: a not in (";", "+"), args[run + 1:])]
                if tail:
                    self.execute(tail, [])
            if not paths and cwd:
                self.path(cwd, "search", depth)
            return

        words = [a for a in args if a]
        plainly = [w for w in words if not w.startswith("-")]
        writes = set()
        if program in WRITES_ALL or program in ("sed", "gsed", "perl") and any(a.startswith("-i") for a in args):
            writes = set(plainly)
        elif program in WRITES_LAST and plainly:
            writes = {plainly[-1]}
        elif program in ("curl", "wget", "unzip"):
            writes = {args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-o", "--output", "-O", "-P", "-d") and
                      (program != "curl" or a in ("-o", "--output"))}
        for word in words:
            if word in writes:
                if search and not session.work:
                    self.argument(word, "search", base)
                self.path(word[1:] if word[:1] == "@" else word, "write", None, base)
            else:
                self.argument(word, mode, base, depth)
        if search and not plainly and program in IN_CWD and cwd:
            self.path(cwd, "search", depth)


# --- the hook ------------------------------------------------------------------------------

def judge(event, env, list_path, home, temps):
    """None if the event may go on, else why not."""
    if not os.path.lexists(list_path) and not os.path.lexists(home + "/.claude-work"):
        return None  # a machine with one account: nothing to separate
    try:
        session = Session(event, env, List(list_path, home), home, temps)
        if event.get("hook_event_name") in ("PreToolUse", "PreSkillShellCommand"):
            session.tool(event.get("tool_name") or "", event.get("tool_input") or {})
            if event.get("tool_name") != "Bash":
                session.allow_cwd()
        else:
            session.prompt(event)
    except Refused as refusal:
        return str(refusal)
    return None


def main(args):
    def late(*_):
        raise Slow

    try:
        signal.signal(signal.SIGALRM, late)
        signal.setitimer(signal.ITIMER_REAL, PATIENCE)
        import pwd
        home = pwd.getpwuid(os.getuid()).pw_dir
        listed = args[1] if args[:1] == ["--list"] else home + "/.local/share/claude-accounts/list"
        answer = judge(json.load(sys.stdin), os.environ, listed, home=home, temps=["/tmp", "/var/tmp", "/var/folders"])
    except Slow:
        answer = "no answer in time, this Mac is busy. Nothing is wrong with the call: try it again."
    except Exception as error:
        answer = (f"it broke ({type(error).__name__}: {str(error)[:200]}), so nothing is let through. "
                  f"Mend {os.path.abspath(__file__)}.")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    if answer is None:
        return 0
    print("account-guard: " + answer, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
