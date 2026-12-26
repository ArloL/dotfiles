"""Claude Code hook: keeps "work only" repositories away from every session not started for one.

Runs at UserPromptSubmit and PreToolUse, and where those don't fire: PreCompact (/compact of a
resumed session) and PreSkillShellCommand (commands a skill injects). Exit code 2 refuses and stderr says why.
The list names folders and owners, so it lives outside this public repository:

    work-only folder ~/some/folder       everything below it
    work-only owner github.com/employer  or a host alone
    either owner github.com/me
    either folder ~/some/repository      also what lies below it, if it has no remote
    either clones ~/some/folder          the repositories below it whose remotes are all on github.com
    neither folder ~/another/folder      no account, for everything below it
    either unnamed                       whatever no line names; without this line no account may open it
    may-read owner github.com/employer from ~/some/repository
                                         sessions of that folder: this work-only owner's settings and lists, by `gh api` GET;
                                         a command that does so may call gh or git for no owner it doesn't write out

The stricter line wins. Only the hook's own command line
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
TEMPS = ("/tmp", "/var/tmp", "/var/folders")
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


def read_ends(path, size=1 << 20):
    """The beginning and the end of a file."""
    try:
        with open(path, "rb") as file:
            start = file.read(size)
            file.seek(max(size, os.path.getsize(path) - size))
            return (start + file.read()).decode("utf-8", "replace")
    except OSError:
        return ""


def read_record(path):
    """A JSON object from a file, empty if there is none."""
    try:
        record = json.loads(read(path))
    except ValueError:
        record = None
    return record if isinstance(record, dict) else {}


def first_cwd(transcript):
    """The folder a session began in, from its log."""
    match = re.search(r'"cwd":\s*("(?:[^"\\]|\\.)*")', read(transcript, 1 << 16))
    return json.loads(match[1]) if match else None


# --- the list and the classes of folders ---------------------------------------------------

class List:
    def __init__(self, path, home):
        self.path, self.spelled = path, {}
        self.folders, self.owners = {"neither": [], "work-only": [], "either": [], "clones": []}, {"work-only": [], "either": []}
        self.unnamed_open, self.readers = False, []
        try:
            with open(path, encoding="utf-8") as file:
                lines = file.read().splitlines()
        except (OSError, UnicodeDecodeError) as error:
            raise Refused(f"the list {path} can't be read ({type(error).__name__}). Tell the user; until it is back nothing runs.")
        for number, line in enumerate(lines, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if re.fullmatch(r"either\s+unnamed", line):
                self.unnamed_open = True
                continue
            match = re.fullmatch(r"may-read\s+owner\s+([\w-]+(?:\.[\w-]+)+/[\w.-]+)\s+from\s+(~?/.*)", line)
            if match:
                self.readers.append((match[1].casefold(), norm(os.path.realpath(re.sub("^~(?=/|$)", home, match[2])))))
                continue
            match = re.fullmatch(r"(neither|work-only|either)\s+(folder|owner)\s+(\S.*)|either\s+(clones)\s+(\S.*)", line)
            value = match and (match[3] or match[5])
            if match and match[2] != "owner" and re.match(r"~?/", value):
                folder = os.path.realpath(home + value[1:] if value[0] == "~" else value)
                self.folders[match[1] or match[4]].append(norm(folder))
                self.spelled[norm(folder)] = folder
            elif match and match[2] == "owner" and match[1] != "neither" and re.fullmatch(r"[\w-]+(\.[\w-]+)+(/[\w.-]+)*", value):
                self.owners[match[1]].append(value.casefold())
            else:
                raise Refused(f"line {number} of the list {path} is broken. Tell the user; until it is mended nothing runs.")
        for owner, _ in self.readers:
            if not self.owner("work-only", owner):
                raise Refused(f"a may-read line of the list {path} is broken: {owner} is not a work-only owner. Tell the user; until it is "
                              "mended nothing runs.")
        if not self.folders["work-only"] and not self.owners["work-only"]:
            raise Refused(f"the list {path} names nothing work-only. Tell the user; until it is back nothing runs.")
        names = [re.escape(owner.partition("/")[2] or owner) for owner in self.owners["work-only"]]
        self.owner_word = re.compile(r"(?<![\w.-])(?:" + "|".join(names) + r")(?![\w-])", re.I) if names else None

    def owner(self, kind, key):
        return any(under(key, owner) for owner in self.owners[kind])

    def names_owner(self, text):
        return bool(self.owner_word and self.owner_word.search(text.replace("%2F", "/").replace("%2f", "/")))

    def names_url(self, text):
        """A URL, or host/path or host:path, with a work-only host or owner in it."""
        text = text.replace("%2F", "/").replace("%2f", "/")
        # The look behind keeps it linear: 40 KB of hex took 6 s when every letter could begin a host.
        for match in re.finditer(r"(?<![\w-])(?<![\w-]\.)((?:[\w-]+\.)+[a-z][\w-]*)(?::\d+)?([/:][^\s'\"<>`]*)?", text, re.I):
            host = match[1].casefold()
            if not match[2] and not text[max(0, match.start() - 3):match.start()].endswith(("://", "@")):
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
        self.folder, self.gitdir = folder, gitdir
        common = read(os.path.join(gitdir, "commondir"), 4096).strip()
        common = os.path.normpath(os.path.join(gitdir, common)) if common else gitdir
        self.main = os.path.dirname(common) if os.path.basename(common) == ".git" else folder
        self.remotes = []
        section = ""
        self.known = os.path.isfile(os.path.join(common, "config"))
        self.config = read(os.path.join(common, "config")) + "\n" + read(os.path.join(gitdir, "config.worktree"))
        for line in self.config.splitlines():
            line = line.strip()
            if line.startswith("["):
                section = line.lower()
                line = line.partition("]")[2].strip()
            match = re.match(r"(?:push)?url\s*=\s*(.*)", line, re.I)
            if match and section.startswith("[remote"):
                self.remotes.append(match[1].strip().strip('"'))


class Folders:
    # What is in the work account's folder: OPEN to every session, or BY_SESSION, or else for work-only sessions alone
    OPEN = re.compile(r"(settings.*\.json|\.claude\.json.*|CLAUDE\.md|skills|plugins|rules|agents|commands|usage|sessions|daemon|cache"
                      r"|backups|policy-limits.*|remote-settings.*|statusline-latest\.json)$", re.I)
    BY_SESSION = {"projects", "jobs", "plans", "file-history", "session-env", "tasks", "todos", "debug", "image-cache"}

    def __init__(self, names, home, temps=TEMPS, session="", transcript=""):
        self.session, self.transcript, self.left = session, transcript, {}
        self.names, self.home, self.temps = names, home, [norm(os.path.realpath(t)) for t in temps]
        self.repositories, self.classes, self.inner, self.tasks = {}, {}, {}, {}
        self.visiting = []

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
        if match:
            return self.work_slug(match[1])
        match = re.match(r"(?:/private)?/tmp/claude-\d+/([^/]+)(?:/([^/]+))?", path)
        # Output of background tasks. Only a path that names it is refused: sessions read their own as claude-501/*/*/tasks/ID.output.
        return bool(match) and (self.work_slug(match[1]) or self.task_of_work(match[1], match[2]))

    def task_of_work(self, name, session):
        if (name, session) not in self.tasks:
            cwd = first_cwd(f"{self.home}/.claude-work/projects/{name}/{session}.jsonl")
            self.tasks[name, session] = bool(cwd) and self.of(cwd)[0] == "work"
        return self.tasks[name, session]

    def work_slug(self, name):
        return any((name.casefold() + "-").startswith(slug(folder) + "-") for folder in self.names.folders["work-only"])

    def left_by_work(self, path):
        """Whether a work-only session left this in ~/.claude-work, or nobody can tell who did."""
        config = self.home + "/.claude-work"
        if not under(norm(path), norm(config)) or norm(path) == norm(config):
            return False
        parts = (path if under(path, config) else norm(path))[len(config) + 1:].split("/")
        if self.OPEN.match(parts[0]) or parts[0] in self.BY_SESSION and len(parts) == 1:
            return False
        if parts[0] not in self.BY_SESSION:
            return True
        key = tuple(parts[:3 if parts[0] == "projects" else 2])
        if key not in self.left:
            self.left[key] = self.left_under(config, *key)
        return self.left[key]

    @staticmethod
    def job_folders(config, name):
        state = read_record(f"{config}/jobs/{name}/state.json")
        return [state[k] for k in ("cwd", "originCwd") if isinstance(state.get(k), str) and state[k]]

    def folders_of_session(self, config, wanted):
        """Where the sessions of an account began that `claude logs` or --resume could mean by an id or a part of a name."""
        found = []
        for job in self.children(config + "/jobs"):
            name = read_record(f"{config}/jobs/{job}/state.json").get("name")
            if job.startswith(wanted[:8]) or wanted.casefold() in str(name or "").casefold():
                found += self.job_folders(config, job)
        if re.fullmatch(r"[\w-]+", wanted):
            logs = [first_cwd(f"{config}/projects/{project}/{wanted}.jsonl") for project in self.children(config + "/projects")]
            found += [cwd for cwd in logs if cwd]
        return found

    def left_under(self, config, kind, name, entry=""):
        def closed(places):
            return not places or any(self.of(place)[0] not in ("either", "ordinary") for place in places)

        projects = config + "/projects"
        if kind == "projects":
            if self.work_slug(name):
                return True
            cwd = first_cwd(f"{projects}/{name}/{re.sub('[.]jsonl$', '', entry)}.jsonl") if entry else None
            if cwd or norm(os.path.dirname(self.transcript)) == norm(f"{projects}/{name}"):
                return bool(cwd) and closed([cwd])
            logs = [first_cwd(f"{projects}/{name}/{log}") for log in self.children(f"{projects}/{name}") if log.endswith(".jsonl")]
            return closed([cwd for cwd in logs if cwd])
        if kind == "plans":
            own = read_ends(self.transcript) if self.transcript else ""
            return not any(name.startswith(plan) for plan in re.findall(r'"slug":\s*"([^"]+)"', own))
        if self.session and (name == self.session[:8] if kind == "jobs" else name.startswith(self.session)):
            return False
        if kind == "jobs":
            return closed(self.job_folders(config, name))
        match = re.match(r"[0-9a-f-]{12,36}", name)
        logs = [first_cwd(f"{projects}/{project}/{match[0]}.jsonl") for project in self.children(projects)] if match else []
        return closed([cwd for cwd in logs if cwd])

    def roots(self, near, work):
        """The closed places a search or a pattern from the folder near may get into: compared form, path, class."""
        found = [(f, self.names.spelled[f], "neither") for f in self.names.folders["neither"]]
        if work:
            return found
        found += [(f, self.names.spelled[f], "work") for f in self.names.folders["work-only"]]
        config = self.home + "/.claude-work"
        if under(norm(config), near) or under(near, norm(config)):
            for name in self.children(config):
                inner = [f"{config}/{name}/{child}" for child in self.children(f"{config}/{name}")] if name in self.BY_SESSION else []
                found += [(norm(p), p, "work") for p in inner or [f"{config}/{name}"] if self.left_by_work(p)]
        return found

    def of_repository(self, repository, depth=0):
        """neither, work, either, ordinary (temporary, no remote) or unnamed, and for unnamed the line that would name it."""
        places = {norm(os.path.realpath(p)) for p in (repository.folder, repository.main)}
        if any(under(p, f) for p in places for f in self.names.folders["neither"]):
            return "neither", None
        if any(self.work_folder(p) for p in places):
            return "work", None
        if self.names.unnamed_open and self.work_folder(os.path.realpath(repository.gitdir)):
            return "work", None  # the worktree of a repository that is gone
        strangers, main = [], norm(os.path.realpath(repository.main))
        clone = any(under(main, f) and main != f for f in self.names.folders["clones"])
        for url in repository.remotes:
            key, path = remote_key(url)
            clone = clone and path is None and key.startswith("github.com/")
            if path is not None:
                path = os.path.realpath(os.path.join(repository.main, os.path.expanduser(path)))
                kind = self.of(path)[0] if depth < 3 else "unnamed"
                line = f"either folder {self.tilde(repository.main)}"
            else:
                kind = "work" if self.names.owner("work-only", key) else "either" if self.names.owner("either", key) else "unnamed"
                line = "either owner " + "/".join(key.split("/")[:2])
            if kind == "work" or kind == "neither" and self.names.unnamed_open:
                return kind, None
            if kind != "either":
                strangers.append(line)
        if clone and repository.remotes or any(p in self.names.folders["either"] for p in places):
            return "either", None
        if strangers and self.names.unnamed_open and repository.known:
            return self.unnamed(repository)
        if strangers:
            return "unnamed", strangers[0]
        if repository.remotes or any(under(p, f) for p in places for f in self.names.folders["either"]):
            return "either", None
        if self.names.unnamed_open and repository.known:
            return self.unnamed(repository)
        if all(self.temporary(p) for p in places):
            return "ordinary", None
        return "unnamed", f"either folder {self.tilde(repository.main)}"

    def unnamed(self, repository):
        """What no line names is open, unless its git settings name a work-only owner in another way: an alias, insteadOf, a branch."""
        if self.names.names_owner(repository.config) or self.names.names_url(repository.config):
            return "work", None
        return "either", None

    def of(self, path):
        """Class of a path, the repository's folder, and the line that would name it."""
        real = os.path.realpath(path)
        for folder in self.names.folders["neither"]:
            if under(norm(path), folder) or under(norm(real), folder):
                return "neither", self.names.spelled[folder], None
        if self.work_folder(path) or self.work_folder(real) or self.left_by_work(path) or self.left_by_work(real):
            return "work", real, None
        folder = real if os.path.isdir(real) else os.path.dirname(real)
        if folder not in self.classes:
            around = self.around(folder)
            answer = ("ordinary", folder, None)
            if folder in self.visiting:  # two repositories that are each other's remote
                return "either", folder, None
            self.visiting.append(folder)
            for i, repository in enumerate(around):
                kind, line = self.of_repository(repository)
                if kind in ("work", "neither") or not i:
                    answer = kind, repository.main, line
                if kind in ("work", "neither"):
                    break
            self.visiting.pop()
            if self.visiting:
                return answer
            self.classes[folder] = answer
        return self.classes[folder]

    def private_matter(self, folder):
        """Unnamed repositories tools must keep out of: not caches, plugins, package managers or temporary clones."""
        inner = folder[len(self.home):]
        return under(folder, self.home) and "/." not in inner and not inner.startswith("/Library/") and not self.temporary(folder)

    def below(self, folder, depth=None, work=False, left_out=None):
        """The first closed place a search from this folder gets into; work: for a work-only session.
        left_out tells whether the search surely leaves out a folder below, given relative to this one."""
        real = os.path.realpath(folder)
        here = norm(real)

        def out(path):
            return bool(left_out) and left_out(real, path[len(real):].strip("/"))

        for root, spelled, kind in self.roots(here, work):
            if under(root, here) and root != here and (
                    depth is None or depth > root[len(here):].strip("/").count("/") + 1) and not out(spelled):
                return kind, spelled, None
        if work:
            return None
        projects = os.path.join(self.home, ".claude/projects")
        if under(norm(projects), here) and depth is None:
            for name in self.children(projects):
                if self.work_slug(name) and not out(os.path.join(os.path.realpath(projects), name)):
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
                    if (depth is None or depth > level) and self.closed(kind, root) and not out(child):
                        return kind, root, line
                elif level < 2 and not name.startswith(".") and os.path.isdir(child):
                    todo.append((child, level + 1))
        return None

    def closed_children(self, folder):
        """The closed repositories directly in a folder."""
        if folder not in self.inner:
            repositories = [name for name in self.children(folder)[:500] if os.path.lexists(os.path.join(folder, name, ".git"))]
            classes = [(name, self.of(os.path.join(folder, name))) for name in repositories]
            self.inner[folder] = [(name, found) for name, found in classes if self.closed(found[0], found[1])]
        return self.inner[folder]

    def closed(self, kind, root):
        return kind in ("work", "neither") or kind == "unnamed" and self.private_matter(root)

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
        transcript = event.get("transcript_path") or ""
        self.folders = Folders(names, home, temps, event.get("session_id") or "", transcript)
        self.cwd, self.left_out = event.get("cwd") or "/", None
        self.account = self.account_of(env.get("CLAUDE_CONFIG_DIR"))
        if not self.account:
            raise Refused(f"{env.get('CLAUDE_CONFIG_DIR')!r} is no known account. "
                          "Start with CLAUDE_CONFIG_DIR unset (private) or ~/.claude-work (work).")
        starts = [env.get("CLAUDE_PROJECT_DIR") or self.cwd]
        starts += [cwd for cwd in [first_cwd(transcript) if transcript else None] if cwd]
        kinds = [self.folders.of(start) for start in starts]
        self.start = next((k for wanted in ("neither", "work", "unnamed") for k in kinds if k[0] == wanted), kinds[0])
        self.work = self.start[0] == "work"
        places = [{norm(os.path.realpath(p)) for p in [s] + [r.main for r in self.folders.around(os.path.realpath(s))[:1]]} for s in starts]
        self.may_read = [] if self.work else [owner for owner, folder in names.readers if all(
            any(under(p, folder) for p in place) for place in places)]
        self.settings_read = self.stranger = False  # in this command: a may-read line used; an owner only known at run time
        self.program_written, self.programs = None, []  # the refusal spared to a text that went into a program; what this command runs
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
        if kind == "neither":
            self.refuse_neither(root)
        if kind == "unnamed":
            self.refuse_unnamed(root, line)
        if kind == "work" and self.account != "work":
            raise Refused(f"{self.folders.tilde(root)} is work only and this is the private account. Start it on work: "
                          f"cd FOLDER && CLAUDE_CONFIG_DIR=~/.claude-work claude --bg 'Read PATH'")

    def refuse_neither(self, root):
        raise Refused(f"{self.folders.tilde(root)} is for neither account, says {self.names.path}. Leave it out "
                      "(name the folders to search); only the user may change that.")

    def refuse_unnamed(self, root, line):
        raise Refused(f"{self.folders.tilde(root)} is not named in {self.names.path}, so no account may open it. "
                      f"Leave it out (name the folders to search). Only the user may add a line there, for example: {line}")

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
            if place[0] != "neither" and mode == "search" and (self.work or not self.folders.closed(place[0], place[1])):
                place = self.folders.below(path, depth, self.work, self.left_out) or place
        if place[0] == "neither":
            self.refuse_neither(place[1])
        plan = mode == "write" and under(path, self.home + "/.claude-work/plans")
        if plan and (not os.path.lexists(path) or not self.folders.left_by_work(path)):
            return
        if place[0] == "unnamed" and self.folders.closed(place[0], place[1]):
            self.refuse_unnamed(place[1], place[2])
        if place[0] == "work" and not self.work:
            self.refuse_work(self.folders.tilde(place[1]))
        if self.work and mode == "write" and (place[0] != "work" or plan) and not self.folders.temporary(os.path.realpath(path)) \
                and not path.startswith("/dev/"):
            raise Refused(f"{self.folders.tilde(path)} lies outside the work-only folders, and a work-only session writes "
                          "nowhere else. Write it below its own folder or to a temporary file.")

    def glob(self, path, mode):
        parts = path.split("/")
        cut = next(i for i, part in enumerate(parts) if GLOB.search(part))
        base = os.path.realpath("/".join(parts[:cut]) or "/")
        rest = [norm(part.replace(UNKNOWN, "*")) for part in parts[cut:]]
        place = self.folders.of(base)
        if self.folders.closed(place[0], place[1]) and not (self.work and place[0] == "work"):
            return place
        wanted = [p for p in norm(base).split("/") if p] + rest
        for root, spelled, kind in self.folders.roots(norm(base), self.work):
            for i, part in enumerate(root.strip("/").split("/")):
                if i >= len(wanted):
                    if mode != "search":
                        break
                    return kind, spelled, None
                if wanted[i] == "**":
                    return kind, spelled, None
                if not fnmatch.fnmatchcase(part, wanted[i]):
                    break
            else:
                return kind, spelled, None
        if not self.work and not self.folders.around(base):
            for name, found in self.folders.closed_children(base):
                if fnmatch.fnmatchcase(norm(name), rest[0]):
                    return found
        return place

    def owner(self, text, anywhere=False):
        """anywhere: a bare owner name counts too, not only one in a URL."""
        if not self.work and (self.names.names_url(text) or anywhere and self.names.names_owner(text)):
            self.refuse_work("an owner named here" + bool(self.may_read) * (
                f" ({', '.join(self.may_read)}: only settings and lists may be read from here, by `gh api` GET)"))

    def reads_settings(self, args, unknown=False):
        """Whether this `gh` call only reads settings or lists of an owner that a may-read line opens to this session;
        unknown: or would, if the owner that is only known at run time were that one."""
        endpoint, method, fields, rest = None, None, False, [plain(a) for a in args]
        if not self.may_read or rest[:1] != ["api"]:
            return False
        rest.pop(0)
        while rest:
            arg = rest.pop(0)
            match = re.fullmatch(r"(-[A-Za-z])=?(.+)|(--[a-z-]+)=(.*)", arg, re.S)
            name, value = (match[1] or match[3], match[2] if match[1] else match[4]) if match else (arg, None)
            if name in GH_VALUES:
                value = value if value is not None else rest.pop(0) if rest else ""
                if name in ("-X", "--method"):
                    if value.upper() != "GET":
                        return False
                    method = "GET"
                elif name in ("-f", "--raw-field", "-F", "--field"):
                    fields = True
                    if name in ("-F", "--field") and value.partition("=")[2].startswith("@"):
                        return False
                elif name in ("-H", "--header") and not re.match(r"(accept|x-github-api-version)\s*:[^\r\n]*$", value, re.I):
                    return False
            elif arg not in GH_FLAGS and (arg.startswith("-") or endpoint):
                return False
            elif arg not in GH_FLAGS:
                endpoint = arg
        if not endpoint or fields and not method:
            return False
        path = re.sub(r"^https://api\.github\.com/|^/", "", endpoint).partition("?")[0].casefold().rstrip("/")
        if re.search(r"[%#\\\s]|(^|/)\.{0,2}(/|$)", path):
            return False
        if unknown:
            match = re.match(f"(repos|orgs|users|user/memberships/orgs)/{UNKNOWN}(?=/|$)", path)
            if not match:
                return False
            after = path[match.end():]
            owner = next((o.partition("/")[2] for o in self.may_read if o.startswith("github.com/")), "")
            # repos/$r/hooks: $r is owner/name, or else repos/$r/contents would pass as a repository of that name
            name = "/x" if match[1] == "repos" and UNKNOWN not in "".join(after.split("/")[1:2]) else ""
            path = f"{match[1]}/{owner}{name}{after}"
        return any(host == "github.com" and form.fullmatch(path) for owner in self.may_read for host, _, name in [owner.partition("/")]
                   for form in [re.compile(SETTINGS.replace("OWNER", re.escape(name)), re.X)])

    # tools

    TEXT = {"message", "prompt", "content", "old_string", "new_string", "summary", "description", "questions", "query",
            "pattern", "args", "caption", "reason", "plan", "title", "name", "text"}

    def tool(self, name, given):
        if name.lower() in ("bash", "monitor", "powershell"):
            command = given.get("command")
            if isinstance(command, str) and not (not self.work and self.clean_start(command)):
                Shell(self).run_text(command)
            if self.program_written and any(text is None or files_of_text_edit(plain(text)) is None for text in self.programs):
                raise self.program_written
            if self.settings_read and self.stranger:
                raise Refused(f"this command reads settings or lists of a work-only owner ({', '.join(self.may_read)}) and also calls gh or git "
                              "for an owner only known when it runs. Write that owner out, or leave the call out; only settings may be "
                              "read that way, by `gh api` GET.")
            return
        if name in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit"):
            mode = "use" if name == "Read" else "write"
            for key in "file_path", "notebook_path":
                if given.get(key):
                    self.path(str(given[key]), mode)
            return
        if name in ("Glob", "Grep"):
            path = given.get("path") or self.cwd
            if name == "Grep":
                self.path(path, "search")
            else:
                self.path(path)
                self.path(os.path.join(path, os.path.expanduser(given.get("pattern") or "*")), "glob")
            return
        if name == "SendMessage" and self.work:
            self.addressee(str(given.get("to")))
        everything = json.dumps(given, ensure_ascii=False)
        if name == "RemoteTrigger" or given.get("isolation") == "remote":
            self.owner(everything, True)
            for path in embedded(everything):
                self.path(path)
        self.walk(given)

    def addressee(self, to):
        """What a work-only session knows goes only to its own agents and to sessions of work-only repositories."""
        name = re.sub(r"\s*\[\w+\]$", "", to)
        if name == "main":
            return
        folders = []
        for config in "/.claude", "/.claude-work":
            sessions = self.home + config + "/sessions"
            for file in self.folders.children(sessions):
                record = read_record(f"{sessions}/{file}")
                if name and name in (record.get("name"), record.get("sessionId"), f"uds:{record.get('messagingSocketPath')}"):
                    folders.append(record.get("cwd") or "/")
        own = re.sub(r"(\.jsonl|/subagents/.*)$", "", self.folders.transcript)
        if all(self.folders.of(folder)[0] == "work" for folder in folders) if folders else (
                own and re.fullmatch(r"[\w-]+", name) and os.path.exists(f"{own}/subagents/agent-{name}.jsonl")):
            return
        raise Refused("a work-only session sends a message only to its own agents (by the id from their start), to main and to "
                      "sessions of work-only repositories. This addressee is none of them, or not known.")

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
        kind, root, _ = self.folders.of(self.cwd)
        if kind == "neither":
            self.refuse_neither(root)
        if not self.work and kind == "work":
            self.refuse_work(self.folders.tilde(self.cwd))

    # starting sessions

    def other_session(self, wanted, account):
        """claude logs, attach and --resume show what a session knows, so it counts like its files."""
        if self.work or not wanted or self.folders.session[:8] and wanted.startswith(self.folders.session[:8]):
            return
        found = self.folders.folders_of_session(self.home + (self.CONFIG[account]), wanted)
        if any(self.folders.of(folder)[0] not in ("either", "ordinary") for folder in found) or account == "work" and not found:
            raise Refused("this session is work only or not known, and this one wasn't started for work-only repositories. "
                          "Leave it out, or give the whole id of another.")

    CONFIG = {"private": "/.claude", "work": "/.claude-work"}
    MODEL = r"(?:opus|sonnet|haiku|fable|claude-(?:opus|sonnet|haiku|fable)-[\d-]{1,15})(?:\[1m\])?"
    OPTIONS = (r"(?:\s+(?:--model[ =]['\"]?" + MODEL + r"['\"]?|--effort[ =](?:low|medium|high|xhigh|max)"
               r"|--permission-mode[ =](?:auto|plan|manual|acceptEdits|dontAsk)))*")
    CLEAN = re.compile(
        r"cd\s+(['\"]?)(?P<folder>[\w@%+.,/~-]+)\1\s*&&\s*CLAUDE_CONFIG_DIR=(?P<account>[\w./~-]+)\s+claude\s+(?:--bg|--background)"
        + OPTIONS + r"(?:\s+--name[ =](?P<name>[\w.-]+))?" + OPTIONS + r"(?:\s+--)?"
        r"\s+(['\"]?)(?P<prompt>(?:Read )?[\w@%+.,/~-]+)\5\s*(?:>\s*/dev/null\s*)?(?:2>&1\s*)?")

    def full(self, path, cwd):
        return os.path.normpath(os.path.join(cwd, self.home + path[1:] if re.match("~(/|$)", path) else path))

    def clean_start(self, command):
        """The one way from another session into a work-only folder: on work, in the background, told only a path."""
        match = self.CLEAN.fullmatch(command.replace("\\\n", " ").strip())
        if not match:
            return False
        return self.account_of(self.full(match["account"], self.cwd)) == "work" and self.carries_nothing(
            self.full(match["folder"], self.cwd), match["prompt"], match["name"])

    def carries_nothing(self, folder, prompt, name=None, model=None):
        """The prompt is a file in a work-only folder, the name a word of the folder's path or "work", with a number."""
        match = re.fullmatch(r"(?:Read )?([\w@%+.,/~-]+)", prompt)
        if not match or self.folders.of(folder)[0] != "work" or model and not re.fullmatch(self.MODEL, model):
            return False
        words = {"work", "session", *norm(self.folders.tilde(folder)).split("/")}
        if name and not {norm(name), re.sub(r"-\d{1,3}$", "", norm(name))} & words:
            return False
        path = self.full(match[1], folder)
        return self.folders.of(path)[0] == "work" and os.path.exists(path)

    def chooser(self, args, cwd):
        """claude-account: pick and status only tell; start is judged as the `claude --bg` it will run."""
        before = args[:args.index("--")] if "--" in args else args
        if not args or args[0] in ("pick", "status") or set(before) & {"-h", "--help"}:
            return
        options, words, rest = {}, [], list(args[1:])
        while args[0] == "start" and rest:
            arg = rest.pop(0)
            if arg == "--":
                words += rest
                break
            name, equal, value = arg.partition("=")
            if name in ("--name", "--model", "--account") and (equal or rest):
                options[name] = value if equal else rest.pop(0)
            else:
                words.append(arg)
        if len(words) != 2 or UNKNOWN in words[0] or words[0].startswith("-"):
            raise Refused("this start can't be read. Write it out: "
                          "claude-account start FOLDER --name NAME [--model M] [--account A] -- 'PROMPT'.")
        folder, account = self.full(words[0], cwd), options.get("--account")
        place = self.folders.of(folder)
        if place[0] != "work":
            self.allow(place)
            if self.work:
                self.refuse_carrying()
        elif account == "private":
            raise Refused(f"{self.folders.tilde(folder)} is work only and this would start it on the private account.")
        elif not self.work and not self.carries_nothing(folder, words[1], options.get("--name"), options.get("--model")):
            raise Refused("into a work-only folder goes only a path: claude-account start FOLDER --name work-NN -- 'Read PATH', "
                          "PATH being a file there, the name a word of the folder's path or work, with a number.")

    def refuse_carrying(self):
        raise Refused("a work-only session starts no session outside the work-only folders: the prompt would carry work out.")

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
            self.other_session(next((a for a in args[1:] if not a.startswith("-")), ""), account)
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
        for value in options.get("--resume", []) + [args[i + 1] for i, a in enumerate(args[:-1]) if a == "-r"]:
            if not value.startswith("-") and "/" not in value:
                self.other_session(value, account)
        for value in [a.partition("=")[2] if a.startswith("-") else a for a in args]:
            if "/" in value and "://" not in value and not re.search(r"\s", value):
                self.path(value, cwd=cwd)
        work = self.folders.of(cwd)[0] == "work"
        if work and account != "work":
            raise Refused(f"{self.folders.tilde(cwd)} is work only and this would start it on the private account.")
        if work and not self.work:
            raise Refused("a work-only session is started from here only as: "
                          "cd FOLDER && CLAUDE_CONFIG_DIR=~/.claude-work claude --bg 'Read PATH', PATH being a file in FOLDER.")
        if self.work and not work:
            self.refuse_carrying()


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


class Expanded(str):
    """A here document in which the shell itself still replaces $x and $(...)."""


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
        begin = self.at
        word = self.word(command)[0]
        if operator in ("<<", "<<-"):
            self.waiting.append((command, plain(word), operator == "<<-", bool(re.search(r"['\"\\]", self.text[begin:self.at]))))
        elif operator == "<<<":
            command.heres.append(word)
        elif not (operator.endswith("&") and re.fullmatch(r"[\d-]+", word)):
            command.redirects.append((operator, word))

    def here_documents(self):
        for command, stop, indented, quoted in self.waiting:
            lines = []
            while True:
                if self.at >= len(self.text):
                    break
                end = self.text.find("\n", self.at)
                line = self.text[self.at:end if end >= 0 else len(self.text)]
                self.at += len(line) + 1
                if (line.lstrip("\t") if indented else line) == stop:
                    break
                lines.append(line)
            text = "\n".join(lines)
            command.heres.append(text if quoted or not re.search(r"[$`]", text) else Expanded(text))
            if isinstance(command.heres[-1], Expanded):
                inner = Parser(text)
                while inner.peek():
                    inner.piece(command, True)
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
                out.append("/dev/fd/9")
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
            return output(command.nested[-1])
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
            return output(command.nested[-1])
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


def output(items):
    """What $(...) becomes: known roughly for the two commands that often name a folder."""
    words = [w for w, _ in items[0].words] if len(items) == 1 and isinstance(items[0], Command) else []
    if words == ["pwd"]:
        return "\ue002PWD\ue003"
    if words[:1] == ["mktemp"] and "-p" not in words and all(w.startswith(("-", "/tmp/")) or "/" not in w for w in words):
        return "/tmp/" + UNKNOWN
    return UNKNOWN


def quote(text):
    return re.sub(r"[*?\[\]{}~]", lambda m: chr(QUOTED + ord(m[0])), text)


def plain(text):
    return re.sub("[\ue100-\ue1ff]", lambda m: chr(ord(m[0]) - QUOTED), text)


TEXT_CALLS = {"print", "len", "str", "int", "sorted", "min", "max", "sum", "enumerate", "zip", "range", "repr", "list", "set", "dict",
              "tuple", "any", "all", "True", "False", "None"}
TEXT_METHODS = {"read", "write", "readline", "readlines", "writelines", "close", "read_text", "write_text", "replace", "index", "rindex", "find",
                "rfind", "count", "split", "rsplit", "splitlines", "partition", "rpartition", "join", "strip", "lstrip", "rstrip", "startswith",
                "endswith", "removeprefix", "removesuffix", "lower", "upper", "title", "format", "encode", "decode", "append", "extend", "insert",
                "pop", "items", "keys", "values", "get", "sort", "reverse", "sub", "subn", "search", "match", "fullmatch", "findall", "finditer",
                "compile", "escape", "load", "loads", "dump", "dumps", "group", "groups", "start", "end", "span", "S", "M", "I", "X", "DOTALL", "MULTILINE", "Path"}


def files_of_text_edit(code):
    """The files that Python opens, as [(path, writes)], if it surely does nothing but edit text in files it names outright;
    else None. So a note may speak of a closed folder. Every name, attribute and import has to be a known harmless one."""
    import ast
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    nodes, files, openers = list(ast.walk(tree)), [], set()
    on_file = {id(n.value) for n in nodes if isinstance(n, ast.Attribute) and n.attr in ("read_text", "write_text")}
    stored = [n.id for n in nodes if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)] + [
        n.arg for n in nodes if isinstance(n, ast.arg)] + [n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.ExceptHandler)) and n.name]
    texts = {}  # what a name can stand for, if nothing but written-out values are ever put into it
    for n in nodes:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Constant):
            texts.setdefault(n.targets[0].id, []).append(n.value.value)
    texts = {name: values for name, values in texts.items() if len(values) == stored.count(name)}
    known = TEXT_CALLS | set(stored)
    if known & {"open", "Path", "pathlib"} or any(isinstance(n, (ast.ClassDef, ast.AsyncFunctionDef, ast.Nonlocal, ast.Starred))
                                                 or getattr(n, "decorator_list", None) or isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)
                                                 or type(n).__name__.startswith("Match") for n in nodes):
        return None
    for node in nodes:
        if isinstance(node, ast.Import):
            if any(a.name not in ("re", "json", "pathlib") or a.asname for a in node.names):
                return None
            known |= {a.name for a in node.names} - {"pathlib"}
        elif isinstance(node, ast.ImportFrom):
            if node.module != "pathlib" or node.level or any(a.name != "Path" or a.asname for a in node.names):
                return None
        elif isinstance(node, ast.Call):
            called = node.func
            if isinstance(called, ast.Attribute) and called.attr == "Path" and isinstance(called.value, ast.Name) and called.value.id == "pathlib":
                openers.add(id(called.value))
            elif not (isinstance(called, ast.Name) and called.id in ("open", "Path")):
                if not isinstance(called, (ast.Name, ast.Attribute)) or isinstance(called, ast.Attribute) and called.attr == "Path":
                    return None
                continue
            openers.add(id(called))
            first = node.args[0] if node.args else None
            paths = [first.value] if isinstance(first, ast.Constant) else texts.get(first.id, []) if isinstance(first, ast.Name) else []
            modes = node.args[1:2] + [k.value for k in node.keywords if k.arg == "mode"]
            is_open = isinstance(called, ast.Name) and called.id == "open"
            if not is_open and (len(node.args) != 1 or id(node) not in on_file):
                return None  # Path.replace moves a file, Path(a, b) joins
            if not paths or not all(isinstance(path, str) for path in paths) or any(k.arg not in ("mode", "encoding", "errors", "newline") for k in node.keywords):
                return None
            reads = is_open and all(
                isinstance(m, ast.Constant) and not set(str(m.value)) & set("wax+") for m in modes)
            files += [(path, not reads) for path in paths]
    for node in nodes:
        if isinstance(node, ast.Attribute) and node.attr not in TEXT_METHODS or isinstance(node, ast.Name) and isinstance(
                node.ctx, ast.Load) and node.id not in known and id(node) not in openers:
            return None
    return files


def fill(word, stands, value):
    return plain(word).replace(stands, value) if stands in plain(word) else word


def braces(text):
    words, done = [text], []
    while words:
        text = words.pop(0)
        match = next((m for m in re.finditer(r"\{([^{}]*)\}", text) if "," in m[1]), None)
        if match and len(words) + len(done) < 200:
            words[:0] = [text[:match.start()] + part + text[match.end():] for part in match[1].split(",")[:50]]
        else:
            done.append(text)
    return done


LEAVES_OUT = {**dict.fromkeys(("grep", "egrep", "fgrep", "ggrep", "zgrep"), ("--exclude-dir",)), "rg": ("-g", "--glob"),
              "fd": ("-E", "--exclude"), "ag": ("--ignore-dir",), "ack": ("--ignore-dir",)}


def left_out_by_name(program, args, cwd):
    """For grep --exclude-dir=x, rg -g '!x', fd -E x: whether a folder below the start is surely left out; the last glob wins."""
    given, options = [], LEAVES_OUT.get(program, ())
    for i, arg in enumerate(args):
        for option in options:
            if arg == option and i + 1 < len(args):
                given.append(plain(args[i + 1]))
            elif arg.startswith(option + "=") or len(option) == 2 and arg.startswith(option) and arg != option:
                given.append(plain(arg[len(option):].lstrip("=")))
    if program in ("rg", "fd"):
        given = [glob for value in given for glob in braces(value)]

    def left_out(start, folder):
        parts, out = folder.split("/"), False
        for glob in given:
            leaves = program != "rg" or glob.startswith("!")
            name = glob[1:] if program == "rg" and leaves else glob
            if not leaves:
                out = out and "/" not in name and UNKNOWN not in name and not any(fnmatch.fnmatchcase(p, name) for p in parts)
                continue
            floating = "/" not in name.rstrip("/") or name.startswith("**/")
            if program in ("rg", "fd"):
                name = re.sub(r"^\*\*/", "", re.sub(r"/(\*\*?)?$", "", name))
            if UNKNOWN in name or not name:
                continue
            if "/" not in name and floating:
                out = out or any(fnmatch.fnmatchcase(p, name) for p in parts)
            elif program == "rg" and cwd and not floating and not GLOB.search(name):
                out = out or under(os.path.join(start, folder), os.path.normpath(os.path.join(os.path.realpath(cwd), name.lstrip("/"))))
        return out

    return left_out if given else None


FIND_ACTIONS = re.compile(r"-(exec|execdir|ok|okdir|print|print0|printf|fprint|fprint0|fprintf|ls|fls|prune|quit|exit|rm)$")


def left_out_by_find(words, start, folder, home):
    """Whether find surely keeps out of a folder below the start. Two forms count, one after the other:
    TEST -prune -o ... at the beginning, and later -not -path 'X*' with no -o beside it and no action before it."""
    words = [UNKNOWN if GLOB.search(w) else plain(re.sub("^~(?=/|$)", home, w)) for w in words]
    if {"-depth", "-d", "-delete", "-mindepth"} & set(words):
        return False
    above = list(itertools.accumulate(folder.split("/"), "{}/{}".format))
    ways = [[f"{begin}/{part}" for part in above] for begin in {start, start.rstrip("/")}]  # find /a/ may say /a//b
    either, at = ("-o", "-or"), 0

    def tests(at):
        """[(option, pattern)] joined by -o, in brackets or a single one, and where they end."""
        found, bracket = [], words[at:at + 1] == ["("]
        at += bracket
        while words[at:at + 1] and words[at] in ("-path", "-wholename", "-name") and at + 1 < len(words):
            found.append((words[at], words[at + 1]))
            at += 2
            if not bracket or words[at:at + 1] == [")"]:
                return found, at + bracket
            if words[at:at + 1] not in (["-o"], ["-or"]):
                break
            at += 1
        return [], at

    def matches(test, path, below=False):
        option, pattern = test
        if UNKNOWN in pattern or below and (option == "-name" or not pattern.endswith("*")):
            return False
        return fnmatch.fnmatchcase(os.path.basename(path) if option == "-name" else path + "/" * below, pattern)

    while words[at:at + 1] == ["-maxdepth"]:
        at += 2
    while True:
        folders = 2 * (words[at:at + 2] == ["-type", "d"])
        found, end = tests(at + folders)
        end += 2 * (words[end:end + 2] == ["-type", "d"])
        if not found or words[end:end + 1] != ["-prune"] or words[end + 1:end + 2] not in (["-o"], ["-or"]):
            break
        if all(any(matches(test, path) for test in found for path in paths) for paths in ways):
            return True
        at = end + 2

    level, acted, files, out, runs = 0, False, False, False, False
    while at < len(words):
        word = words[at]
        level += (word == "(") - (word == ")")
        if not level and word in (*either, ","):
            return False
        if FIND_ACTIONS.match(word):
            acted, runs = True, runs or word in ("-exec", "-execdir", "-ok", "-okdir")
            if word in ("-exec", "-execdir", "-ok", "-okdir"):
                while at < len(words) and words[at] not in (";", "+"):
                    at += 1
        elif not level and not acted and words[at:at + 2] == ["-type", "f"]:
            files = True
        elif not level and not acted and word in ("!", "-not"):
            found, end = tests(at + 1)
            if found:
                out = out or all(any(matches(test, path, True) for test in found for path in paths) for paths in ways)
                at = end
                continue
        at += 1
    return out and (files or not runs)


def hides_owner(word):
    """Whether the owner in a repository's name, URL or path is only known at run time."""
    before, unknown, _ = re.sub(r"^--?[\w-]+=", "", plain(word)).partition(UNKNOWN)
    before = re.sub(r"^(?:[a-z+]+://[^/]*/|[^/:]+:(?!//)|github\.com/)", "", before, flags=re.I)
    return bool(unknown) and not re.match(r"[~/]|[\w.-]+/", before)


def without_values(args, valued):
    """The words of a command that are neither an option nor the value of one of these options."""
    return [a for i, a in enumerate(args) if not a.startswith("-") and (not i or args[i - 1] not in valued)]


def git_words(args):
    """The options before git's verb, the verb, and what follows it."""
    at = 0
    while at < len(args) and args[at].startswith("-"):
        at += 2 if args[at] in ("-C", "-c", "--git-dir", "--work-tree") else 1
    return args[:at], "".join(args[at:at + 1]), args[at + 1:]


def git_hides_owner(args, cwd):
    """Whether this git call goes over the network to an owner only known at run time."""
    before, verb, rest = git_words(args)
    somewhere = not cwd or any(UNKNOWN in a for a in before)
    if verb in ("submodule", "archive", "remote"):
        local = verb == "archive" and not any(a.startswith("--remote") for a in rest) or verb == "remote" and rest[:1] not in (
            ["add"], ["set-url"], ["update"], ["show"], ["prune"])
        return not local and (somewhere or any(hides_owner(a) for a in rest))
    if verb not in ("clone", "fetch", "pull", "push", "ls-remote"):
        return False
    place = "".join(without_values(rest, GIT_VALUES)[:1] or [a for a in rest if a.startswith("--repo=")])
    return hides_owner(place) or somewhere and not re.search("[/:]", place)


def gh_hides_owner(args, cwd):
    """The same for gh, which without a repository in its words takes that of the folder."""
    if args[:1] != ["api"]:
        words = [a for i, a in enumerate(args) if args[i - 1] not in ("-q", "--jq", "-T", "--template")]
        named = args[:1] == ["repo"] and any("/" in a for a in words) or any(re.match("(-R|--repo)", a) or "://" in a for a in words)
        return any(hides_owner(a) for a in words) or not cwd and not named and args[:1] not in (
            ["auth"], ["config"], ["extension"], ["status"], ["search"], ["org"], ["gist"], ["--version"])
    for endpoint in without_values(args[1:], GH_VALUES):
        parts = re.sub(r"^https://api\.github\.com/|^/", "", plain(endpoint)).partition("?")[0].split("/")
        if parts[0] == "graphql":
            hidden = any(UNKNOWN in a for a in args)
        elif parts[0] in ("repos", "orgs", "users") and len(parts) > 1:
            hidden = UNKNOWN in parts[1] or not cwd and parts[1] in ("{owner}", ":owner")
        else:
            hidden = UNKNOWN in endpoint or parts[0] in ("repositories", "organizations", "teams")
        if hidden:
            return True
    return False


GIT_VALUES = {"--depth", "--deepen", "-b", "--branch", "-o", "--origin", "--push-option", "--upload-pack", "--receive-pack", "--exec",
              "-c", "--config", "-j", "--jobs", "--reference", "--separate-git-dir", "--template", "--shallow-since", "--shallow-exclude",
              "--refmap", "--server-option", "-s", "--strategy", "-X", "--strategy-option", "--filter"}
GH_VALUES = {"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header", "-q", "--jq", "-t", "--template", "--cache"}
GH_FLAGS = {"--paginate", "--slurp", "-i", "--include", "--silent"}
# What a may-read line opens, as GitHub's API names it: settings and lists, never contents, history, issues, alerts, logs or payloads
SETTINGS = r"""
orgs/OWNER(/(members|memberships|public_members|outside_collaborators|blocks|invitations|failed_invitations)(/[^/]+)?
 |/teams(/[^/]+(/(members|memberships/[^/]+|repos(/[^/]+/[^/]+)?|teams|invitations|external-groups))?)?
 |/(repos|installations|security-managers|issue-types|custom-repository-roles|organization-fine-grained-permissions)
 |/organization-roles(/[^/]+(/(teams|users))?)?|/settings/.+|/hooks(/[^/]+(/config)?)?|/rulesets(/\d+)?|/properties/.+
 |/actions/(permissions|variables|secrets|oidc|cache|policies|runners|runner-groups|hosted-runners)(/.+)?
 |/(dependabot|codespaces)/(secrets|repository-access)(/.+)?|/agents/(variables|secrets)(/.+)?|/private-registries(/.+)?
 |/interaction-limits(/.+)?|/copilot/(policies|coding-agent|code-review)/.+|/code-security/configurations(/.+)?
 |/code-scanning/ai-scan|/secret-scanning/pattern-configurations)?
|repos/OWNER/[^/]+(/(branches|teams|topics|labels|keys|autolinks|pages|invitations|installation|vulnerability-alerts|automated-security-fixes
   |private-vulnerability-reporting|immutable-releases|code-security-configuration|properties/values)
 |/branches/[^/]+/protection(/.+)?|/rulesets(/\d+)?|/rules/branches/[^/]+|/hooks(/[^/]+(/config)?)?|/collaborators(/[^/]+(/permission)?)?
 |/actions/(permissions|variables|secrets|organization-secrets|organization-variables|oidc|policies)(/.+)?
 |/actions/cache/(storage|retention)-limit|/environments(/[^/]+(/(variables|secrets|deployment-branch-policies|deployment_protection_rules)(/.+)?)?)?
 |/dependabot/(secrets(/.+)?|runner-settings)|/codespaces/secrets(/.+)?|/agents/(variables|secrets)(/.+)?|/interaction-limits(/.+)?
 |/code-scanning/default-setup|/code-quality/setup|/copilot/code-review/settings)?
|users/OWNER(/repos)?|user/memberships/orgs/OWNER"""


SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
CODE = re.compile(r"(python|node|ruby|perl|php|deno|bun|osascript|swift|lua|tclsh|pypy|ipython|Rscript)[\d.]*$")
SILENT = {"echo", "printf", "print", ":", "true", "false", "exit", "return", "sleep", "kill", "wait", "[", "[[", "test", "alias",
          "set", "shift", "trap", "type", "which", "ssh", "say", "break", "continue", "read", "function", "whence", "setopt"}
RUNS_NOTHING = SILENT - {"alias", "trap", "function"} | {
    "cd", "pushd", "popd", "git", "gh", "cat", "head", "tail", "wc", "grep", "rg", "ls", "diff", "sed", "sort", "uniq", "cut", "tr", "stat", "date",
    "jq", "find", "cp", "mv", "rm", "mkdir", "touch", "chmod", "shasum", "pwd", "basename", "dirname"}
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
# Options whose value is the next word, in every grep here: not --color and --context, which need a "="
GREP_VALUES = {"-A", "-B", "-C", "-m", "-d", "-D", "--include", "--exclude", "--exclude-dir", "--after-context", "--before-context",
               "--max-count", "--directories", "--devices", "--binary-files", "--label"}
TAKES_VALUE = {**dict.fromkeys(("grep", "egrep", "fgrep", "ggrep", "zgrep"), GREP_VALUES),
               "rg": {"-g", "--glob", "--iglob", "-t", "--type", "-T", "--type-not", "-A", "-B", "-C", "-m", "--max-count", "-j", "--sort",
                      "--sortr", "-d", "--max-depth", "-M", "--max-columns", "-r", "--replace", "--color", "-E", "--context",
                      "--after-context", "--before-context", "--threads", "--encoding", "--colors", "--engine", "--max-filesize",
                      "--type-add", "--type-clear", "--context-separator", "--path-separator"},
               "fd": {"-E", "--exclude", "-e", "--extension", "-t", "--type", "-d", "--max-depth", "-j"}}
FIND_FLAGS = re.compile(r"-([HLPEXxs]+|O\d|print0?|ls|prune|delete|empty|quit|true|false|depth|d|xdev|mount|o|or|a|and|not|follow|daystart"
                        r"|executable|readable|writable|nouser|nogroup|noleaf|hidden|nohidden|unique|warn|nowarn|status|exclude|-)$")


def takes_next(program, arg):
    """Whether the next word is this option's value, also for the last of several letters: -rnA 3."""
    valued = TAKES_VALUE.get(program, ())
    if arg in valued or not re.fullmatch(r"-[A-Za-z]{2,}", arg):
        return arg in valued
    first = next((i for i, letter in enumerate(arg) if "-" + letter in valued or letter in "ef"), None)
    return first == len(arg) - 1 and arg[-1] not in "ef"


def find_words(args):
    """The folders and the expression of a find command. Claude Code's find takes folders anywhere, BSD's also after -f."""
    paths, rest, at = [], [], 0
    while at < len(args):
        word, start = plain(args[at]), at
        at += 1
        if word in ("-exec", "-execdir", "-ok", "-okdir"):
            while at < len(args) and args[at] not in (";", "+"):
                at += 1
            at += 1
        elif word == "-f":
            paths += args[at:at + 1]
            at += 1
            continue
        elif not word.startswith("-") and word not in ("(", ")", "!", ","):
            paths.append(args[start])
            continue
        elif word.startswith("-") and not FIND_FLAGS.match(word):
            at += 1
        rest += args[start:at]
    return paths, rest


IN_CWD = {"rg", "ag", "ack", "fd", "tree", "du", "grep", "egrep", "fgrep", "ggrep", "ls", "gls", "find", "gfind", "tokei",
          "cloc", "scc", "ctags"}
WRITES_ALL = {"touch", "mkdir", "rm", "rmdir", "chmod", "chown", "truncate", "tee", "unlink", "mv", "shred", "patch"}
WRITES_LAST = {"cp", "ln", "rsync", "install", "ditto", "scp"}
MESSAGE = {"git": {"-m", "--message", "--trailer", "--author", "--grep", "-S", "-G"},
           "gh": {"-b", "--body", "-t", "--title", "-n", "--notes", "--subject", "-d", "--description", "--comment", "-c"}}
GIT_REMOTE = {"clone", "fetch", "pull", "push", "remote", "ls-remote", "submodule", "archive", "bundle"}
GIT_READS = {"log", "show", "diff", "status", "blame", "grep", "rev-parse", "ls-files", "cat-file", "ls-remote", "describe",
             "merge-base", "rev-list", "shortlog", "ls-tree", "name-rev", "for-each-ref", "check-ignore", "var", "version", "help"}
GIT_RUNS_NOTHING = GIT_READS | {"add", "commit", "push", "fetch", "pull", "switch", "checkout", "restore", "stash", "branch", "tag", "rm", "mv", "worktree"}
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
        path = plain(path).partition("\0")[0]
        cwd = cwd or self.cwd
        if not path or "\n" in path or len(path) > 1000:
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
        self.session.left_out = None
        self.session.owner(text)
        text = plain(text)
        mode = "search" if WALKS.search(text) else "use"
        if mode == "search" and self.cwd and not self.session.folders.around(os.path.realpath(self.cwd)):
            self.path(self.cwd, mode)
        for path in embedded(text):
            self.path(path, "write" if self.session.work and WRITING.search(text) and under(
                re.sub("^~", self.session.home, path), self.session.home) else mode)

    def python(self, text):
        """As code, but what only edits text in named files is judged by these files and not by what the text says;
        unless the text goes into a program and the same command runs one."""
        try:
            self.code(text)
        except Refused as refusal:
            files = None if isinstance(text, Expanded) or UNKNOWN in text else files_of_text_edit(plain(text))
            if files is None:
                raise
            for path, writes in files:
                self.path(path, "write" if writes else "use")
                if writes and not path.endswith((".md", ".txt")):
                    self.session.program_written = refusal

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
            self.session.stranger |= any(hides_owner(value) for value in values)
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
                if value[:1] != UNKNOWN and ("/" in value or GLOB.search(value)):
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
                        self.config = (values or [UNKNOWN])[0]
            return
        config = self.config
        while raw:
            match = ASSIGNMENT.fullmatch(raw[0][0])
            if not match:
                break
            before = self.vars.get(match[1])
            values = self.assign(match[1], match[2], raw[0][1])
            if match[1] == "CLAUDE_CONFIG_DIR":
                config = (values or [UNKNOWN])[0]
            raw.pop(0)
            if raw and not ASSIGNMENT.fullmatch(raw[0][0]) and before is not None:
                self.vars[match[1]] = before
        if raw:
            self.execute([w for text, _ in raw for w in self.expand(text)], command.heres, config)

    def execute(self, argv, heres, config="same"):
        cwd, session = self.cwd, self.session
        while argv and os.path.basename(argv[0]) in WRAPPERS:
            wrapper = os.path.basename(argv.pop(0))
            if wrapper in ("lease", "mise", "script"):
                if "--" not in argv:
                    argv.insert(0, "wrapped-" + wrapper)
                    break
                argv = argv[argv.index("--") + 1:]
                continue
            valued, stands = VALUED.get(wrapper, "").split(), None
            while argv:
                if wrapper == "env" and ASSIGNMENT.fullmatch(argv[0]):
                    name, value = ASSIGNMENT.fullmatch(argv.pop(0)).groups()
                    config = value if name == "CLAUDE_CONFIG_DIR" else config
                    session.stranger |= name == "GH_REPO" and hides_owner(value)
                    self.argument(value) if "/" in value else None
                elif argv[0].startswith("-") and argv[0] != "-":
                    option = argv.pop(0)
                    if option == "--":
                        break
                    value = argv.pop(0) if option in valued and argv else ""
                    if wrapper == "xargs" and option[:2] in ("-I", "-J", "-i"):
                        stands = value or option[2:] or "{}"
                    if wrapper == "env" and (value == "CLAUDE_CONFIG_DIR" or option in ("-i", "-uCLAUDE_CONFIG_DIR")):
                        config = None
                    elif wrapper == "env" and option == "-C":
                        self.path(value)
                        cwd = os.path.join(self.cwd or "/", value)
                else:
                    if wrapper in ("timeout", "gtimeout") and argv and re.fullmatch(r"[\d.]+[smhd]?", argv[0]):
                        argv.pop(0)
                    break
            if wrapper in ("xargs", "parallel") and argv:
                stands = stands or ("{}" if wrapper == "parallel" else None)
                argv = [fill(a, plain(stands), UNKNOWN) for a in argv] if stands else argv + [UNKNOWN]
        if not argv:
            return
        program, args = os.path.basename(plain(argv[0])), argv[1:]

        self.note_program(argv, program, args, heres)
        if program in ("cd", "pushd", "chdir"):
            target = next((a for a in args if not a.startswith("-")), "~" if not args else UNKNOWN)
            if not target:
                return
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
        if program == "read" and session.may_read:
            self.vars.update((name, [UNKNOWN]) for name in args if not name.startswith("-"))
        if program in SILENT:
            return
        if cwd:
            self.path(cwd)
        if program == "claude":
            session.claude([plain(a) for a in args], cwd or "/", config and config != "same" and (
                UNKNOWN if UNKNOWN in config else os.path.join(cwd or "/", re.sub("^~(?=/|$)", session.home, config))) or config)
            return
        script = next((i for i, a in enumerate(args) if not a.startswith("-")), None) if CODE.match(program) else None
        if script is not None and os.path.basename(args[script]) == "claude-account":
            program, args = "claude-account", args[script + 1:]
        if program == "claude-account":
            session.chooser([plain(a) for a in args], cwd or "/")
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
            code = self.python if program.startswith("python") else self.code
            for text in heres:
                code(text)
            for i, arg in enumerate(args):
                if re.fullmatch(r"-[A-Za-z]*[ceEp]", arg) and i + 1 < len(args):
                    code(args[i + 1])
                    args = args[:i] + args[i + 2:]
                    break
        self.arguments(program, args, cwd)

    def note_program(self, argv, program, args, heres):
        """Remembers what may run a file that this command has written: None, or the code given to Python here."""
        if program.startswith("python") and CODE.match(program):
            code = args[-1:] if args[-2:-1] == ["-c"] else heres
            options = args[:-2] if code is not heres else args
            known = code and all(re.fullmatch("-[ISuBEsP]*", a) for a in options) and not any(
                isinstance(text, Expanded) or UNKNOWN in text for text in code)
            self.session.programs += code if known else [None]
        elif "/" in argv[0] or program not in RUNS_NOTHING or program == "git" and (
                git_words(args)[1] not in GIT_RUNS_NOTHING or "-c" in git_words(args)[0]):
            self.session.programs.append(None)

    def arguments(self, program, args, cwd):
        session = self.session
        by_name = left_out_by_name(program, args, cwd)
        session.left_out = by_name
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
            if folder and folder[0] != UNKNOWN and (cwd or folder[0] in "/~"):
                base = os.path.join(cwd or "/", re.sub("^~(?=/|$)", session.home, plain(folder)))
        if program == "git":
            rest = list(args)
            while rest and rest[0].startswith("-"):
                rest = rest[2 if rest[0] in ("-C", "-c", "--git-dir", "--work-tree") else 1:]
            verb = rest[0] if rest else ""
            session.stranger |= git_hides_owner(args, cwd)
            if verb in GIT_REMOTE:
                for arg in args:
                    session.owner(plain(arg), True)
            if session.work and verb and verb not in GIT_READS and base:
                self.path(base, "write")
        elif program == "gh" and session.reads_settings(args):
            session.settings_read = True
            return
        elif program in ("gh", "glab", "hub"):
            for arg in args:
                session.owner(plain(arg), True)
            session.stranger |= program == "gh" and gh_hides_owner(args, cwd) and not session.reads_settings(args, True)

        valued, kept = TAKES_VALUE.get(program, ()), []
        for i, arg in enumerate(args if valued else ()):
            if not takes_next(program, arg) and (not i or not takes_next(program, args[i - 1])):
                kept.append(arg)
        args = kept if valued else args
        if program in PATTERN_FIRST and not {"-e", "-f", "--files", "--regexp", "--file"} & set(args):
            index = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
            if program in ("sed", "gsed") and "-i" in args and index is not None and not args[index]:
                index += 1
            if index is not None:
                args = args[:index] + args[index + 1:]
        if program in ("find", "gfind"):
            paths, args = find_words(args)
            while args and re.fullmatch(r"-([HLPEXxs]+|O\d|-)", args[0]):
                args = args[1:]
            if "-maxdepth" in args[:-1] and args[args.index("-maxdepth") + 1].isdigit():
                depth = int(args[args.index("-maxdepth") + 1])
            for path in paths or ["."] if cwd else paths:
                start = re.sub("^~(?=/|$)", session.home, plain(path))
                session.left_out = lambda _, folder, start=start: left_out_by_find(args, start, folder, session.home)
                self.path(path, "search", depth)
            session.left_out = None
            run = next((i for i, a in enumerate(args) if a.startswith("-exec") or a.startswith("-ok")), None)
            if run is not None:
                tail = list(itertools.takewhile(lambda a: a not in (";", "+"), args[run + 1:]))
                for path in (paths or ["."]) if tail else []:
                    found = path if depth is None else path + "/" + UNKNOWN  # with no depth all below it was judged above
                    self.execute([fill(a, "{}", found) for a in tail], [])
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

def clean(value):
    """Without what no file name can hold: NUL and half a surrogate pair."""
    if isinstance(value, str):
        return re.sub("[\ud800-\udfff\0]", "\ufffd", value)
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    return [clean(v) for v in value] if isinstance(value, list) else value


def judge(event, env, list_path, home, temps=TEMPS):
    """None if the event may go on, else why not."""
    if not os.path.lexists(list_path) and not os.path.lexists(home + "/.claude-work"):
        return None  # a machine with one account: nothing to separate
    try:
        event = clean(event)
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
        answer = judge(json.load(sys.stdin), os.environ, listed, home=home)
    except Slow:
        answer = "no answer in time, this Mac is busy. Nothing is wrong with the call: try it again."
    except Exception as error:
        answer = (f"it broke ({type(error).__name__}: {str(error)[:200]}), so this wasn't let through. "
                  f"Tell the user, and don't change {os.path.abspath(__file__)} or its settings.")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    if answer is None:
        return 0
    print("account-guard: " + answer, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
