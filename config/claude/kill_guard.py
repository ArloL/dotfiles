"""Claude Code hook: refuses a Bash command whose `kill` would hit an app, the system or another session.

claude/bin/pkill decides whose a process is. Only typed pids can be checked, `kill $pid` runs. In doubt about the shell's
grammar, and whenever something breaks here, the command runs. This never sends a signal.
"""

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import time

FOLDER = os.path.expanduser("~/.local/state/kill-guard")
KEPT = 86400
LONGEST = 200_000  # parsing takes quadratic time
SAY_PKILL = "keep the pid at the start (`cmd & pid=$!`) and end it with `kill $pid`. Without it, use plain `pkill`, options before the pattern (`pkill -f PATTERN`, `pkill -P PID`): it checks whose the processes are"
LEAVE_IT = "Leave it running; if the owner wants it ended, ask them to do it (`! kill PID`)"

KEYWORDS = {"if", "then", "elif", "else", "do", "while", "until", "!", "{", "coproc"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
# what runs the command in its arguments, and its options that take a value
WRAPPERS = {
    "command": "", "builtin": "", "exec": "a", "nohup": "", "time": "", "noglob": "", "nocorrect": "", "setsid": "", "env": "uSPC",
    "nice": "n", "timeout": "sk", "gtimeout": "sk", "caffeinate": "tw", "stdbuf": "ioe", "sudo": "ugpCDhRTU", "doas": "uC",
    "xargs": "IJLnPRSsEda",
}
ASSIGNMENT = re.compile(r"\w+(\[[^]]*\])?\+?=")


class Unclear(Exception):
    pass


class Word:
    def __init__(self):
        self.text = ""  # without quotes; expansions stay as written
        self.fixed = True  # no expansions
        self.inner = []  # the pipelines of its $(…)


class Command(list):
    stdin = None


class Shell:
    """Just enough of the grammar of bash and zsh to tell commands from other words."""

    def __init__(self, text):
        self.s, self.i, self.pipelines, self.heredocs = text, 0, [], []

    def match(self, pattern):
        found = re.compile(pattern, re.S).match(self.s, self.i)
        if found:
            self.i = found.end()
        return found

    def need(self, pattern):
        return self.match(pattern) or self.fail()

    def fail(self):
        raise Unclear(self.s[self.i:self.i + 20])

    def read(self, closed=False):
        """Commands to the end, or to the `)` of a `$(`."""
        line, command, depth, cases = [], Command(), 0, 0

        def end(pipe=False):
            nonlocal line, command
            if command:
                line.append(command)
            command = Command()
            if line and not pipe:
                self.pipelines.append(line)
                line = []

        while True:
            self.match(r"(?:[ \t\r]|\\\n)+")
            begins = all(w.text in KEYWORDS for w in command)
            if self.i >= len(self.s):
                if closed:
                    self.fail()
                return end()
            if self.match(r"\n"):
                if command:
                    end()
                self.read_heredocs()
            elif self.match("#[^\n]*"):
                pass
            elif self.match(r";;&?|;[&|]"):
                end()
                cases -= bool(cases) and self.case_pattern()
            elif self.match(r"\|\||&&|;"):
                end()
            elif self.match(r"\|&?"):
                end(pipe=True)
            elif self.match(r"[<>]\("):
                word = Word()
                self.substitution(word, self.i - 2)
                command.append(word)
            elif operator := self.match(r"\d?(<<<|<<-?|<>|<&|>>\|?|>&|>\||[<>])|&>>?"):
                self.redirection(operator[1], command)
            elif self.match("&"):
                end()
            elif self.match(r"\)"):
                end()
                if depth:
                    depth -= 1
                elif closed:
                    return None
                else:
                    self.fail()
            elif begins and self.match(r"\(\("):
                self.arithmetic()
            elif not begins and self.match(r"\(\s*\)"):
                command = Command()  # it was the name of a function
            elif begins and self.match(r"\("):
                depth += 1
            elif begins and self.match(r"\[\[(?=\s)"):
                while not self.match(r"\s*\]\]"):
                    self.match(r"[\s()&|<>;]+") or self.word(True)
            else:
                command.append(self.word(not begins))
                if [w.text for w in command[-3::2]] == ["case", "in"]:
                    command = Command()
                    cases += 1 - self.case_pattern()

    def case_pattern(self):
        """Skips one. True at the end of the case."""
        self.match(r"(?:\s|#[^\n]*\n)+")
        if self.match(r"esac(?![^\s;&|)])"):
            return True
        self.match(r"\(")
        while not self.match(r"\s*\)"):
            self.match(r"[\s|]+") or self.word(True)
        return False

    def redirection(self, operator, command):
        self.match(r"[ \t]+")
        if self.match("-(?=[\\s;&|)]|$)"):
            return
        begin = self.i
        if self.match(r"[<>]\("):
            return self.substitution(Word(), begin)
        target = self.word(True)
        if operator in ("<<", "<<-"):
            quoted = re.search(r"['\"\\]", self.s[begin:self.i]) is not None
            self.heredocs.append((target.text, operator == "<<-", quoted, command))

    def read_heredocs(self):
        waiting, self.heredocs = self.heredocs, []
        for name, tabs, quoted, command in waiting:
            lines = []
            while self.i < len(self.s):
                line = self.need(r"([^\n]*)(?:\n|\Z)")[1]
                if (line.lstrip("\t") if tabs else line) == name:
                    break
                lines.append(line)
            command.stdin = "\n".join(lines)
            if not quoted:
                inner = Shell(command.stdin)
                while inner.match(r"(?:[^\\$`]|\\.|\$(?!\())+") or inner.i < len(inner.s):
                    if inner.i < len(inner.s):
                        inner.expansion(Word())
                self.pipelines += inner.pipelines

    def word(self, argument):
        """One, which must not be empty. `argument`: a `(` belongs to it."""
        word, begin = Word(), self.i
        while True:
            if plain := self.match(r"[^\s\\'\"`$();&|<>]+"):
                word.text += plain[0]
            elif escaped := self.match(r"\\(.?)"):
                word.text += escaped[1].strip("\n")
            elif quoted := self.match(r"'([^']*)'") or self.match(r"\$'((?:[^\\']|\\.)*)'"):
                word.text += quoted[1]
            elif self.match(r'\$?"'):
                while not self.match('"'):
                    if part := self.match(r'[^"\\$`]+'):
                        word.text += part[0]
                    elif escaped := self.match(r"\\(.)"):
                        word.text += escaped[1] if escaped[1] in '"\\$`' else escaped[0].replace("\\\n", "")
                    else:
                        self.expansion(word)
            elif self.i < len(self.s) and self.s[self.i] in "$`":
                self.expansion(word)
            elif ASSIGNMENT.fullmatch(word.text) and self.match(r"\("):
                while not self.match(r"(?:\s|#[^\n]*\n)*\)"):
                    self.match(r"\s+") or self.word(True)
            elif (argument or word.text) and re.compile(r"\((?!\s*\))").match(self.s, self.i):
                self.glob()
                word.fixed = False
            else:
                if self.i == begin:
                    self.fail()
                return word

    def glob(self):
        self.need(r"\(")
        while not self.match(r"\)"):
            self.match(r"[\s;&|<>]+") or (self.glob() if self.s[self.i:self.i + 1] == "(" else self.word(False))

    def expansion(self, word):
        begin = self.i
        if ticks := self.match(r"`((?:[^\\`]|\\.)*)`"):
            inner = Shell(re.sub(r"\\([\\`$])", r"\1", ticks[1]))
            inner.read()
            self.pipelines += inner.pipelines
            word.inner += inner.pipelines
        elif self.match(r"\$\(\("):
            self.arithmetic()
        elif self.match(r"\$\("):
            return self.substitution(word, begin)
        elif self.match(r"\$\{"):
            while not self.match(r"\}"):
                self.match(r"[^\\'\"`$}]+|\\.|'[^']*'|\"(?:[^\\\"]|\\.)*\"|\"|'") or self.expansion(Word())
        elif not self.match(r"\$(?:\w+|[-?$!#@*])"):
            self.need(r"\$")
            word.text += "$"
            return None
        word.text += self.s[begin:self.i]
        word.fixed = False
        return None

    def substitution(self, word, begin):
        outer, self.pipelines = self.pipelines, []
        self.read(closed=True)
        word.inner += self.pipelines
        word.text += self.s[begin:self.i]
        word.fixed = False
        self.pipelines = outer + self.pipelines

    def arithmetic(self):
        depth = 2
        while depth:
            depth += {"(": 1, ")": -1}.get(self.need(r"[^()]*([()])")[1], 0)


def unwrap(command):
    """The command proper as name, arguments, and what it is wrapped in."""
    words, wrappers = list(command), set()
    while words:
        text = words[0].text
        if ASSIGNMENT.match(text) or text in KEYWORDS:
            words = words[1:]
            continue
        name = os.path.basename(text)
        if text == "function":
            words = words[2:]
            continue
        if not words[0].fixed or name not in WRAPPERS:
            return text, words[1:], wrappers
        wrappers.add(name)
        words = words[1:]
        while words and words[0].text.startswith("-"):
            option = words[0].text
            if name == "command" and re.match("-[vV]", option):
                return "", [], wrappers
            words = words[2 if len(option) == 2 and option[1] in WRAPPERS[name] else 1:]
        if name in ("timeout", "gtimeout"):
            words = words[1:]
    return "", [], wrappers


def asks_pgrep(pipelines):
    return any(os.path.basename(unwrap(command)[0]) == "pgrep" for line in pipelines for command in line)


def targets(words):
    """The words after the signal; none if nothing is signalled."""
    words = list(words)
    if words and words[0].text.startswith("-"):
        first = words.pop(0).text
        if re.match("-[lL]", first):
            return []
        if first in ("-s", "-n"):
            first += words.pop(0).text if words else ""
        if re.fullmatch("-[sn]?0+", first):
            return []
        if first != "--" and words and words[0].text == "--":
            words.pop(0)
    return words


def look(text, depth=0, loops=None):
    """What `text` would signal: the pids typed, also in a `for`, and what is refused whatever it hits."""
    pids, refused = [], []
    loops = {} if loops is None else loops

    def also(text):
        if depth < 5:
            more = look(text, depth + 1, loops)
            pids.extend(more[0])
            refused.extend(more[1])

    shell = Shell(text)
    shell.read()
    for line in shell.pipelines:
        for position, command in enumerate(line):
            path, words, wrappers = unwrap(command)
            name = os.path.basename(path)
            if name == "kill":
                hit = targets(words)
                for w in hit:
                    variable = not w.fixed and re.fullmatch(r"(-?)\$(?:(\w+)|\{(\w+)\})", w.text)
                    typed = [variable[1] + value for value in loops.get(variable[2] or variable[3], [])] if variable else [w.text] * w.fixed
                    pids += [int(value) for value in typed if re.fullmatch("-?[0-9]+", value)]
                if any(asks_pgrep(w.inner) for w in hit) or ("xargs" in wrappers and asks_pgrep([line[:position]]) and targets([*words, Word()])):
                    refused.append(f"`kill` on what pgrep finds isn't checked; {SAY_PKILL}")
            elif name in ("pkill", "killall") and (path == f"/usr/bin/{name}" or wrappers & {"sudo", "doas"}):
                refused.append(f"this goes around the check of whose the processes are; call it as plain `{name}`, without a path or sudo")
            elif name == "for" and len(words) > 1 and words[1].text == "in":
                loops[words[0].text] = [w.text for w in words[2:] if w.fixed]
            elif name == "eval":
                also(" ".join(w.text for w in words))
            elif name == "trap" and len(words) > 1:
                also(words[0].text)
            elif name in SHELLS:
                option = next((i for i, w in enumerate(words) if re.fullmatch(r"-\w*c", w.text)), None)
                if option is not None and len(words) > option + 1:
                    also(words[option + 1].text)
                elif command.stdin and not [w for w in words if not w.text.startswith("-")]:
                    also(command.stdin)
    return pids, refused


def load_guard():
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "../../claude/bin/pkill")
    loader = importlib.machinery.SourceFileLoader("pkill", path)
    guard = importlib.util.module_from_spec(importlib.util.spec_from_loader("pkill", loader))
    sys.dont_write_bytecode = True
    loader.exec_module(guard)
    return guard


def whose(guard, processes, pid):
    """Whose a process is that can't be signalled. None if this session may have started it."""
    owner, (_, user, *_) = processes.owner(pid), processes.all[pid]
    program, _, environment = guard.arguments(pid)
    if owner in (guard.APP, guard.CLAUDE):
        return None if f"CLAUDE_CODE_SESSION_ID={processes.session}" in environment else owner
    if owner != guard.UNKNOWN:
        return owner
    if user != os.getuid():
        return "of the system" if user < 500 else f"of user {user}"
    *_, top = processes.chain(pid)
    # launchd makes each service lead a process group; what a Bash call left behind is in the group of its shell
    if program.startswith(("/System/", "/Library/Apple/", "/usr/libexec/", "/usr/sbin/")) and group(top) == top:
        return "of the system"
    return None


def seen(event, pid, start):
    """Whether this command was refused for this process before. Notes that it now is."""
    os.makedirs(FOLDER, mode=0o700, exist_ok=True)
    for entry in os.scandir(FOLDER):
        with contextlib.suppress(FileNotFoundError):  # another hook cleans too
            if entry.stat().st_mtime < time.time() - KEPT:
                os.unlink(entry.path)
    key = json.dumps([event["session_id"], event["tool_input"]["command"], pid, start])
    try:
        os.close(os.open(os.path.join(FOLDER, hashlib.sha256(key.encode()).hexdigest()), os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return True
    return False


def judge(event, load=load_guard):
    """None if the command may run, else why not."""
    text = event["tool_input"]["command"]
    if event.get("tool_name") != "Bash" or len(text) > LONGEST or not re.search(r"\b(kill|pkill|killall)\b", text):
        return None
    try:
        pids, refused = look(text)
    except (Unclear, RecursionError):
        return None
    refused = list(dict.fromkeys(refused))
    foreign = [f"`kill {pid}` hits {what}" for pid, what in ((-1, "every process"), (1, "launchd")) if pid in pids]
    pids = [pid for pid in dict.fromkeys(pids) if pid not in (-1, 0, 1)]  # 0 is the group of the Bash call's own shell
    unknown = []
    if pids:
        os.environ["CLAUDE_CODE_SESSION_ID"] = event["session_id"]  # a Claude started by another one inherits that one's
        guard = load()
        processes = guard.Processes()
        for pid in pids:
            for p in [pid] if pid > 0 else [p for p in processes.all if group(p) == -pid]:
                if p not in processes.all or p not in processes.callers and processes.ours(p):
                    continue
                program, *words = guard.arguments(p)[1] or [processes.all[p][3]]
                short = f"{p} ({' '.join([program.rpartition('/')[2], *words])[:80]})"
                owner = "what runs this session" if p in processes.callers else whose(guard, processes, p)
                if owner:
                    foreign.append(f"{short} is {owner}")
                else:
                    unknown.append((p, short))
    if refused or foreign:
        return "; ".join(refused + foreign) + f". {LEAVE_IT}" * bool(foreign)
    starts = {p: guard.run("/bin/ps", "-o", "lstart=", "-p", str(p)).stdout.strip() for p, _ in unknown}
    new = [(p, short) for p, short in unknown if starts[p] and not seen(event, p, starts[p])]
    if new:
        return (f"can't tell whose this is: {'; '.join(short for _, short in new)}. Look at this process first: "
                f"ps -o pid,ppid,lstart,command -p {','.join(str(p) for p, _ in new)}; if it is yours, run the same command again")
    return None


def group(pid):
    try:
        return os.getpgid(pid)
    except OSError:
        return None


def main():
    """The answer is JSON and the exit code 0: 2 would block."""
    try:
        refused = judge(json.load(sys.stdin))
        answer = refused and {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": f"kill-guard: refused, nothing of this command was run: {refused}."}}
    except Exception as error:
        answer = {"systemMessage": f"kill-guard: it broke ({type(error).__name__}: {error}), so this command was not checked."}
    if answer:
        print(json.dumps(answer))


if __name__ == "__main__":
    main()
