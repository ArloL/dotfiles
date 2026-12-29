"""No signal is sent but to processes started here."""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

sys.dont_write_bytecode = True
SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "kill_guard.py"
SETTINGS = SCRIPT.parents[2] / "claude/settings.json"
spec = importlib.util.spec_from_file_location("kill_guard", SCRIPT)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
SLEEP = "import time; time.sleep(60)"


class Commands(unittest.TestCase):
    """What the parser finds, whoever owns it."""

    def pids(self, *commands, expected=(4242,)):
        for command in commands:
            with self.subTest(command):
                self.assertEqual(hook.look(command), (list(expected), []))

    def nothing(self, *commands):
        self.pids(*commands, expected=())

    def refused(self, text, *commands):
        for command in commands:
            with self.subTest(command):
                self.assertIn(text, " ".join(hook.look(command)[1]))

    def test_signal_forms(self):
        self.pids("kill 4242", "kill -9 4242", "kill -KILL 4242", "kill -SIGTERM 4242", "kill -s TERM 4242", "kill -n 9 4242", "kill -- 4242",
                  "kill -9 -- 4242", "kill -1 4242", "/bin/kill 4242", "\\kill 4242", "kill '4242'", "kill -$S 4242", "kill 4242 $P %1", "kill 4242 2>/dev/null", "kill 4242>/dev/null", "kill 4242>&2")
        self.pids("kill 4242 17", expected=(4242, 17))
        self.pids("kill -- -4242", "kill -TERM -4242", "kill -9 -- -4242", expected=(-4242,))
        self.pids("kill -9 -1", "kill -- -1", expected=(-1,))
        self.pids("kill 0", "kill -9 0", expected=(0,))

    def test_no_signal_or_no_typed_pid(self):
        self.nothing("kill -0 4242", "kill -s 0 4242", "kill -n 0 4242", "kill -l", "kill -l 9", "kill -L", "kill -1", "kill", "kill $P", 'kill "$P"', "kill -9 ${P}",
                     "kill $(cat server.pid)", "kill `cat server.pid`", "kill $!", "kill $$", "kill %1", "kill -9 %server", "echo 4242 | xargs kill")

    def test_where_a_command_may_be(self):
        self.pids("cd x && kill 4242", "true;kill 4242;true", "a || kill 4242", "a & kill 4242", "a |& kill 4242", "a\nkill 4242", "a \\\n && kill \\\n 4242", "(kill 4242)",
                  "{ kill 4242; }", "! kill 4242", "if a; then kill 4242; fi", "if ! kill 4242; then b; fi", "for i in 1 2; do kill 4242; done",
                  "while a; do\n kill 4242\ndone", "f() { kill 4242; }; f", "function f { kill 4242; }", "f () {\nkill 4242\n}", "x=$(kill 4242)", 'echo "a $(kill 4242) b"',
                  "echo `kill 4242`", "A=1 B=$x kill 4242", "sudo kill 4242", "sudo -u me -n kill 4242", "command kill 4242", "env -u X A=b kill 4242", "timeout -k 1 5 kill 4242",
                  "nohup nice -n 5 kill 4242", "echo | xargs -n 1 kill 4242", ">log kill 4242", "case $x in a|b) kill 4242;; esac", "case $x in (a) b;; *) kill 4242; esac",
                  "for x in a; do case $x in a) b;; esac; kill 4242; done", "x=$(case a in a) b;; esac); kill 4242", "if [[ $a =~ ^(b|c)$ && -n $d ]]; then kill 4242; fi",
                  "(( a > 1 )) && kill 4242", "a=(b c) && kill 4242", "echo $((1 << 2)); kill 4242", "echo ${a:-\"}\"} ; kill 4242", "diff <(a) <(b); kill 4242", "a < <(b); kill 4242")

    def test_loops(self):
        self.pids("for p in 4242 4243; do kill $p; done", 'for p in 4242 4243\ndo a; kill -9 "${p}" 2>/dev/null || b; done', "if a; then for p in 4242 $x 4243; do kill $p; done; fi",
                  'for p in 4242 4243; do bash -c "kill $p"; done', expected=(4242, 4243))
        self.pids("for p in 4242; do kill -- -$p; done", expected=(-4242,))
        self.nothing("for p in 4242; do kill -0 $p; done", "for p in 4242; do kill $q; done", "for p in 4242; do kill $(cat $p.pid); done", "for p in 4242; do kill %$p; done",
                     "for p in 4242; do a; done; for p in $(b); do kill $p; done", "for p in a b; do kill $p; done", "for p in 4242; do kill '$p'; done", "for p in 4242; do kill ${p%x}; done")

    def test_commands_in_strings(self):
        self.pids("trap 'kill 4242' EXIT", "trap 'a; kill 4242 $P' EXIT INT", "bash -c 'kill 4242'", 'zsh -lc "a; kill 4242"', "sh -e -c 'kill 4242'", "eval 'kill 4242'", "eval kill 4242",
                  "timeout 5 bash -c 'kill 4242'", "bash <<'E'\nkill 4242\nE", "bash -s <<E\nkill 4242\nE", "bash -c \"bash -c 'kill 4242'\"")

    def test_words_that_are_no_commands(self):
        self.nothing("grep kill 4242", "adb emu kill 4242", "echo kill 4242", "echo 'a; kill 4242'", 'git commit -m "a\nkill 4242\n"', "git commit -m 'x && kill 4242'", "ls kill 4242", "cat kill",
                     "command -v kill 4242", "command -V kill 4242", "man kill", "./run.sh a kill 4242", "launchctl kill 4242", "ssh host 'kill 4242'", "docker exec x kill 4242",
                     "cat <<E\nkill 4242\nE", "cat > a.sh <<'E'\nx=$(kill 4242)\nkill 4242\nE\nls", "python3 - <<'E' && ls\nkill 4242\nE", "cat <<-E\n\tkill 4242\n\tE\n", "# kill 4242",
                     "ls # a; kill 4242", "a=(kill 4242)", "kill_all 4242", "x=kill; y=4242", "[[ $a == b && kill == 4242 ]]", "for kill in 4242; do a; done", "case kill in kill) a;; esac",
                     "perl -e 'kill 15, 4242'", "node -e \"process.kill(4242)\"", "echo a#; echo \\; kill 4242", "cat <<< 'kill 4242'", "ls > kill 4242", "trap - EXIT")
        self.pids("cat <<E\n$(kill 4242)\nE", "cat <<A <<'B'\nx\nA\nkill 1\nB\nkill 4242")

    def test_pgrep(self):
        text = "options before the pattern"
        self.refused(text, "kill $(pgrep -f a)", "kill -9 $(pgrep a)", 'kill "$(pgrep a)"', "kill `pgrep a`", "kill $(/usr/bin/pgrep a | head -1)", "pgrep a | xargs kill", "pgrep a | grep -v b | xargs -n1 kill -9",
                     "pgrep a |\n xargs -I{} kill {}", "bash -c 'kill $(pgrep a)'", 'bash -c "kill $(pgrep a)"', "trap 'kill $(pgrep -P $$)' EXIT", "kill $P $(pgrep a)")
        self.nothing("pgrep a", "kill -0 $(pgrep a)", "pgrep a | xargs kill -0", "pgrep a; echo $P | xargs kill", "pgrep a | xargs ps", "echo 'kill $(pgrep a)'", "echo \"kill \\$(pgrep a)\"", "pgrep -f kill")

    def test_around_the_wrapper(self):
        for tool in "pkill", "killall":
            self.refused(f"plain `{tool}`", f"/usr/bin/{tool} a", f"sudo {tool} a", f"a; sudo -n {tool} -f a", f"sudo /usr/bin/{tool} a", f"echo | xargs /usr/bin/{tool}")
            self.nothing(f"{tool} a", f"command {tool} a", f"grep /usr/bin/{tool} a", f"ls /usr/bin/{tool}", f"echo 'sudo {tool}'")

    def test_unclear_commands_run(self):
        for command in "kill 4242 'a", "kill 4242 $(a", "kill 4242)", 'kill 4242 "', "kill 4242 ${a", "case a in b", "[[ a", "a=(b", "$((1", "kill 4242; " + "$(" * 5000:
            with self.subTest(command[:20]):
                self.assertIsNone(hook.judge({"tool_name": "Bash", "session_id": "x", "tool_input": {"command": command}}, load=self.fail))

    def test_too_long_commands_run(self):
        event = {"tool_name": "Bash", "session_id": "x", "tool_input": {"command": "kill 1 " + "#" * hook.LONGEST}}
        with mock.patch.object(hook, "look", self.fail):
            self.assertIsNone(hook.judge(event, load=self.fail))

    def test_a_long_command_is_quick(self):
        begin = time.monotonic()
        hook.look("echo 'a b' \"$c\" $(d) `e` ${f}\n" * 6500 + "kill 4242")
        hook.look("cat <<E\n" + "some text, $x and \\$y\n" * 8500 + "E")
        self.assertLess(time.monotonic() - begin, 5)


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class Ownership(unittest.TestCase):
    def setUp(self):
        self.folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.session = str(uuid.uuid4())
        # the other session's Claude is this test
        for patch in (mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="wrong", CLAUDE_PID=str(os.getpid())), mock.patch.object(hook, "FOLDER", str(self.folder / "state/kill-guard"))):
            patch.start()
            self.addCleanup(patch.stop)
        self.guard = hook.load_guard()
        real = self.guard.Processes.chain

        def chain(processes, pid):
            """Ends at this test: above it may be a Claude, or the app whose terminal it runs in."""
            for p in real(processes, pid):
                yield p
                if p == os.getpid():
                    return
        patch = mock.patch.object(self.guard.Processes, "chain", chain)
        patch.start()
        self.addCleanup(patch.stop)
        self.processes = self.guard.Processes

    def start(self, session, *args, **options):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")} | ({"CLAUDE_CODE_SESSION_ID": session, "CLAUDE_PID": str(os.getpid())} if session else {})
        p = subprocess.Popen([sys.executable, "-c", *(args or [SLEEP])], env=env, **options)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdout and p.stdout.close()))
        end = time.monotonic() + 10
        while "-c" not in self.guard.arguments(p.pid)[1]:
            self.assertLess(time.monotonic(), end, "didn't start")
            time.sleep(0.02)
        return p.pid

    def orphan(self):
        """A /bin/sleep without its parent and without a session, as only some Macs hide its environment."""
        code = "import subprocess; print(subprocess.Popen(['/bin/sleep', '60'], stdout=subprocess.DEVNULL).pid)"
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        pid = int(subprocess.run([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, check=True).stdout)
        self.addCleanup(lambda: self.alive(pid) and os.kill(pid, signal.SIGKILL))
        return pid

    def alive(self, pid):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 0)
            return True

    def judge(self, command, session=None, claudes=(), **more):
        guard = self.guard
        with mock.patch.object(self.processes, "is_claude", lambda _, pid: pid in claudes), mock.patch.dict(os.environ), mock.patch.object(guard, "send", self.fail):
            return hook.judge({"tool_name": "Bash", "session_id": session or self.session, "tool_input": {"command": command}, **more}, load=lambda: guard)

    def test_ours(self):
        a, b = self.start(self.session), self.start(self.session)
        for command in f"kill {a}", f"kill -9 {a} {b}", f"cd /; kill {b} && wait":
            self.assertIsNone(self.judge(command))
            self.assertIsNone(self.judge(command, agent_id="a1", agent_type="worker"))

    def test_another_session(self):
        ours, other = self.start(self.session), self.start("other")
        for _ in range(2):  # not only once
            reason = self.judge(f"kill {ours} {other}")
            self.assertIn(f"{other} (", reason)
            self.assertIn("another session", reason)
            self.assertTrue(reason.endswith("Leave it running; if the owner wants it ended, ask them to do it (`! kill PID`)"), reason)
            self.assertNotIn(f"{ours} (", reason)

    def test_leftover_of_an_ended_session(self):
        left = self.start("other")
        with mock.patch.object(self.guard.Processes, "ended", return_value=True):
            self.assertIsNone(self.judge(f"kill {left}"))

    def test_groups(self):
        ours, other = self.start(self.session, start_new_session=True), self.start("other", start_new_session=True)
        self.assertIsNone(self.judge(f"kill -- -{ours}"))
        self.assertIn(f"{other} (", self.judge(f"kill -TERM -{other}"))
        self.assertIsNone(self.judge("kill -- -99999999"))

    def test_the_system_and_what_runs_the_session(self):
        root = next(pid for pid, row in self.guard.Processes().all.items() if row[1] == 0 and row[0] == 1)
        self.assertIn("of the system", self.judge(f"kill {root}"))
        self.assertIn("what runs this session", self.judge(f"kill {os.getpid()}"))
        for command in "kill 1", "kill -9 -1":
            self.assertRegex(self.judge(command), "hits .*Leave it running")
        for command in "kill 0", "trap 'kill 0' EXIT; a":
            self.assertIsNone(self.judge(command))

    @contextlib.contextmanager
    def disguised(self, pid, program, session="", parent=1, user=None):
        """`pid` as another program, whose environment names `session`, with another parent and user."""
        real = self.guard.arguments

        def snapshot():
            p = self.processes()
            p.all[pid] = (parent, user or p.all[pid][1], *p.all[pid][2:])
            return p

        def arguments(p):
            return (program, [], [f"CLAUDE_CODE_SESSION_ID={session}"] * bool(session)) if p == pid else real(p)
        with mock.patch.multiple(self.guard, arguments=arguments, Processes=snapshot):
            yield

    def test_an_app(self):
        pid = self.start(None)
        for session in "", "other":
            with self.disguised(pid, "/Applications/Some.app/Contents/MacOS/Some", session):
                self.assertIn("installed app", self.judge(f"kill {pid}"))
        with self.disguised(pid, "/Applications/Some.app/Contents/MacOS/Some", self.session):
            self.assertIn("run the same command again", self.judge(f"kill {pid}"))
            self.assertIsNone(self.judge(f"kill {pid}"))

    def test_xcode(self):
        xcode, tool = self.start(None), self.start(None)
        program = "/Applications/Xcode.app/Contents/Developer/usr/bin/python3"
        with self.disguised(tool, program):
            self.assertIn("run the same command again", self.judge(f"kill {tool}"))
        with self.disguised(xcode, "/Applications/Xcode.app/Contents/MacOS/Xcode"):
            snapshot = self.guard.Processes

            def below():
                p = snapshot()
                p.all[tool] = (xcode, *p.all[tool][1:])
                return p
            with mock.patch.object(self.guard, "Processes", below):
                self.assertIn("installed app", self.judge(f"kill {tool}"))

    def test_the_systems_programs_of_the_own_user(self):
        for program in "/usr/sbin/iostat", "/usr/libexec/x", "/System/Library/x", "/Library/Apple/x":
            orphan, service = self.start(None), self.start(None, start_new_session=True)
            with self.subTest(program):
                with self.disguised(orphan, program):
                    self.assertIn("run the same command again", self.judge(f"kill {orphan}"))
                    self.assertIsNone(self.judge(f"kill {orphan}"))
                with self.disguised(service, program):
                    self.assertIn("of the system", self.judge(f"kill {service}"))
        with self.disguised(service, "/opt/x"):
            self.assertIn("run the same command again", self.judge(f"kill {service}"))

    def test_another_user(self):
        pid = self.start(None)
        with self.disguised(pid, "", user=777):
            self.assertIn("of user 777", self.judge(f"kill {pid}"))

    def test_a_claude(self):
        ours, other = self.start(self.session), self.start("other")
        self.assertIn("Claude itself", self.judge(f"kill {other}", claudes=[ours, other]))
        self.assertIn("run the same command again", self.judge(f"kill {ours}", claudes=[ours, other]))

    def test_unknown_is_refused_once(self):
        pid = self.orphan()
        command = f"kill {pid}"
        reason = self.judge(command)
        self.assertIn(f"ps -o pid,ppid,lstart,command -p {pid}; if it is yours, run the same command again", reason)
        self.assertIsNone(self.judge(command))
        self.assertTrue(self.judge(command + " "), "another command")
        self.assertTrue(self.judge(command, session="another"))
        self.assertTrue(self.alive(pid))
        real = self.guard.run
        with mock.patch.object(self.guard, "run", lambda *c: subprocess.CompletedProcess(c, 0, "another time", "") if "lstart=" in c else real(*c)):
            self.assertTrue(self.judge(command), "the pid was used again")
        for file in os.scandir(hook.FOLDER):
            os.utime(file, (0, 0))
        self.assertTrue(self.judge(command), "long ago")
        self.assertEqual(len(os.listdir(hook.FOLDER)), 1)

    def test_several_unknown(self):
        a, b = self.orphan(), self.orphan()
        reason = self.judge(f"kill {a} {b}")
        self.assertIn(f"{a} (sleep 60); {b} (sleep 60)", reason)
        self.assertIn(f"-p {a},{b};", reason)
        self.assertEqual(len(os.listdir(hook.FOLDER)), 2)
        self.assertIsNone(self.judge(f"kill {a} {b}"))
        command, real = f"kill {b} {a}", self.guard.run
        self.assertTrue(self.judge(command))
        with mock.patch.object(self.guard, "run", lambda *c: subprocess.CompletedProcess(c, 0, "another time", "") if c[-1] == str(a) else real(*c)):
            reason = self.judge(command)
        self.assertIn(f"{a} (", reason)
        self.assertNotIn(f"{b} (", reason)

    def test_two_hooks_clean_at_once(self):
        pid = self.orphan()
        os.makedirs(hook.FOLDER)
        for name, broken in (("a", "stat"), ("b", "unlink")):
            file = os.path.join(hook.FOLDER, name)
            pathlib.Path(file).touch()
            os.utime(file, (0, 0))
            [entry] = [e for e in os.scandir(hook.FOLDER) if e.name == name]
            if broken == "stat":
                os.unlink(file)
            with self.subTest(broken), mock.patch.object(os, "scandir", return_value=[entry]), mock.patch.object(os, "unlink", side_effect=FileNotFoundError):
                self.assertFalse(hook.seen({"session_id": name, "tool_input": {"command": ""}}, pid, ""))

    def test_no_such_process(self):
        self.assertIsNone(self.judge("kill 99999999"))

    def test_ordinary_commands_look_at_no_process(self):
        for command in "ls", "kill $P", "echo skill", "grep kill 5", "kill -0 5":
            self.assertIsNone(hook.judge({"tool_name": "Bash", "session_id": "x", "tool_input": {"command": command}}, load=self.fail))

    def test_whatever_breaks_lets_it_run(self):
        def main(text):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(text)):
                hook.main()
            return json.loads(out.getvalue())
        for text in "", "{", "[]", "{}", '{"tool_input": {}}':
            self.assertEqual(list(main(text)), ["systemMessage"])
        event = json.dumps({"tool_name": "Bash", "session_id": "x", "tool_input": {"command": f"kill {self.orphan()}"}})
        with mock.patch.object(hook, "FOLDER", "/dev/null/x"), mock.patch.dict(os.environ):
            self.assertEqual(list(main(event)), ["systemMessage"])
        with mock.patch.object(hook, "load_guard", side_effect=OSError), mock.patch.object(hook.judge, "__defaults__", (mock.Mock(side_effect=OSError),)):
            self.assertEqual(list(main(event)), ["systemMessage"])


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class Hook(unittest.TestCase):
    """The command in settings.json, with the script linked into a made-up $HOME."""

    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        (self.home / ".config").mkdir()
        (self.home / ".config/claude").symlink_to(SCRIPT.parent)
        [entry] = json.loads(SETTINGS.read_text())["hooks"]["PreToolUse"]
        [self.hook] = [h for h in entry["hooks"] if "kill_guard.py" in h["command"]]
        self.assertEqual((entry["matcher"], self.hook["if"]), ("Bash", "Bash(*kill*)"))

    def run_hook(self, command, **env):
        text = json.dumps({"tool_name": "Bash", "session_id": "x", "tool_input": {"command": command}})
        p = subprocess.run(["/bin/sh", "-c", self.hook["command"]], input=text, env={**os.environ, "HOME": str(self.home), **env}, capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        return p.stdout and json.loads(p.stdout)["hookSpecificOutput"]

    def test_the_answer(self):
        self.assertEqual(self.run_hook("ls"), "")
        self.assertEqual(self.run_hook("echo 'skill\\n'"), "")
        answer = self.run_hook("printf 'a\\n' && kill 1")
        self.assertEqual((answer["hookEventName"], answer["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertIn("nothing of this command was run", answer["permissionDecisionReason"])

    def test_ownership_is_asked(self):
        self.assertIn(f"{os.getpid()} (", self.run_hook(f"kill {os.getpid()}")["permissionDecisionReason"])

    def test_a_failing_script_never_blocks(self):
        """Claude Code takes exit code 2 as a refusal."""
        (self.home / ".config/claude").unlink()
        (self.home / ".config/claude").mkdir()
        (self.home / ".config/claude/kill_guard.py").write_text("raise SystemExit(2)")
        text = json.dumps({"tool_input": {"command": "kill 1"}})
        p = subprocess.run(["/bin/sh", "-c", self.hook["command"]], input=text, env={**os.environ, "HOME": str(self.home)}, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)

    def test_not_installed(self):
        (self.home / ".config/claude").unlink()
        self.assertEqual(self.run_hook("kill 1"), "")


if __name__ == "__main__":
    unittest.main()
