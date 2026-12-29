"""No test signals through a broad pattern: `send` is replaced, or the pattern is a random marker of a process started here."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "claude/bin/pkill"
loader = importlib.machinery.SourceFileLoader("pkill", str(SCRIPT))
spec = importlib.util.spec_from_loader("pkill", loader)
guard = importlib.util.module_from_spec(spec)
loader.exec_module(guard)
macos = unittest.skipUnless(sys.platform == "darwin", "macOS only")
linux = unittest.skipUnless(sys.platform == "linux", "Linux only")
SLEEP = "import time; print(flush=True); time.sleep(60)"
# starts one of Apple's programs, whose environment is hidden, under the name given
PARENT = "import subprocess, sys, time; print(subprocess.Popen([sys.argv[1], '60'], executable='/bin/sleep').pid, flush=True); time.sleep(60)"


def named(name):
    """Selects by argv[0]. Linux's pgrep looks at the program's file name instead, except with -f."""
    return ("-f", f"^{name}( |$)") if guard.LINUX else ("-x", name)


class KillGuard(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.session, self.marker = str(uuid.uuid4()), f"mark-{uuid.uuid4().hex}"
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": self.session, "CLAUDE_PID": ""}
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(guard, "send"), mock.patch.object(os, "execv")):
            patch.start()
            self.addCleanup(patch.stop)
        real = guard.Processes.chain

        def chain(processes, pid):
            """Ends at this test: above it may be a Claude, or the app whose terminal it runs in."""
            for p in real(processes, pid):
                yield p
                if p == os.getpid():
                    return
        real_arguments = guard.arguments

        def arguments(pid):
            """Without the environment of Apple's programs, which not every Mac hides: GitHub's runners show it, as does Linux."""
            program, words, environment = real_arguments(pid)
            return program, words, [] if os.path.basename(program) == "sleep" else environment
        for patch in mock.patch.object(guard.Processes, "chain", chain), mock.patch.object(guard, "arguments", arguments):
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, *args, session=None, executable=None, **options):
        p = subprocess.Popen(args, executable=executable, env={**os.environ, "CLAUDE_CODE_SESSION_ID": session or self.session}, **options)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdout and p.stdout.close()))
        end = time.monotonic() + 10
        while args[-1] not in guard.arguments(p.pid)[1]:
            self.assertLess(time.monotonic(), end, "didn't start")
            time.sleep(0.02)
        return p

    def python(self, *args, **options):
        p = self.start(sys.executable, "-c", SLEEP, *args, stdout=subprocess.PIPE, **options)
        p.stdout.readline()  # a Python may start another in its place, and in between pgrep misses it
        return p

    def orphan(self, name):
        """A /bin/sleep of this name, without its parent and without a session."""
        code = "import subprocess, sys; print(subprocess.Popen([sys.argv[1], '60'], executable='/bin/sleep', stdout=subprocess.DEVNULL).pid)"
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        pid = int(subprocess.run([sys.executable, "-c", code, name], env=env, stdout=subprocess.PIPE, check=True).stdout)
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        while guard.arguments(pid)[1][:1] != [name]:
            time.sleep(0.02)
        return pid, name

    def hidden(self, session=None):
        """The pid of a /bin/sleep named by the marker, below a process that shows its session."""
        name = f"{self.marker}-child"
        p = self.start(sys.executable, "-c", PARENT, name, session=session, stdout=subprocess.PIPE)
        pid = int(p.stdout.readline())
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        while guard.arguments(pid)[1][:1] != [name]:
            time.sleep(0.02)
        self.assertFalse(any(guard.arguments(pid)[2]), "its environment shows")
        return pid, name

    def renamed(self, name, program):
        """A process called `name` that runs a copy of a system program. Linux's sleep may refuse to run under another name."""
        shutil.copy("/bin/bash" if guard.LINUX else "/bin/sleep", program)
        if guard.LINUX:
            p = self.start(name, "-c", "read -r", executable=program, stdin=subprocess.PIPE)
            self.addCleanup(p.stdin.close)
            return p
        subprocess.run(["codesign", "--force", "--sign", "-", program], check=True, capture_output=True)  # shows its environment
        return self.start(name, "60", executable=program)

    def call(self, tool, *args):
        """Exit code, what would be signalled, stdout, stderr."""
        guard.send.reset_mock()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = guard.main(tool, list(args))
        os.execv.assert_not_called()
        return code, [c.args for c in guard.send.call_args_list], out.getvalue(), err.getvalue()

    def assertRefused(self, result, *texts):
        self.assertEqual(result[:2], (77, []), result)
        for text in ("nothing was signalled", *texts):
            self.assertIn(text, result[3])

    @macos
    def test_the_command_of_28_december(self):
        self.assertRefused(self.call("pkill", "-TERM", "-f", "world.ts", "-u", "aokeeffe", "-n"), "-u comes after the pattern 'world.ts'")

    @macos
    def test_further_patterns_are_checked_too(self):
        ours, foreign = self.python(self.marker), self.python(f"{self.marker}-b", session="other")
        self.assertRefused(self.call("pkill", "-f", f"{self.marker}$", f"{self.marker}-b"), f"of another session that runs, or may:\n  {foreign.pid} ", f"ours:\n  {ours.pid} ", "kill PID")

    def test_ours(self):
        a, b = self.python(self.marker), self.python(self.marker)
        code, sent, out, err = self.call("pkill", "-f", self.marker)
        self.assertEqual((code, sorted(sent), out, err), (0, sorted([(a.pid, 15), (b.pid, 15)]), "", ""))
        self.assertEqual(self.call("pkill", "-n", "-f", self.marker)[1], [(b.pid, 15)])

    def test_another_session(self):
        p = self.python(self.marker, session=str(uuid.uuid4()))
        self.assertRefused(self.call("pkill", "-f", self.marker), f"{p.pid} ")

    @contextlib.contextmanager
    def world(self, claudes=(), sessions=(), roster=None):
        """Only these processes are Claudes, only these sessions are noted."""
        config = self.folder / "config"
        shutil.rmtree(config, ignore_errors=True)
        (config / "sessions").mkdir(parents=True)
        for pid, session in sessions:
            (config / f"sessions/{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": session}) if session else "{")
        if roster:
            (config / "daemon").mkdir()
            (config / "daemon/roster.json").write_text(json.dumps({"workers": {"x": {"pid": roster[0], "sessionId": roster[1]}}}))
        with mock.patch.object(guard, "CONFIGS", {str(config)}), mock.patch.object(guard.Processes, "is_claude", lambda _, pid: pid in claudes):
            yield

    def gone(self):
        p = subprocess.Popen(["/usr/bin/true"])
        p.wait()
        return str(p.pid)

    def test_leftover_of_an_ended_session(self):
        old, living = str(uuid.uuid4()), self.python(f"{self.marker}-claude")
        with mock.patch.dict(os.environ, CLAUDE_PID=self.gone()):
            left = self.python(f"{self.marker}-left", session=old)
            child, name = self.hidden(session=old)
        with mock.patch.dict(os.environ, CLAUDE_PID=str(living.pid)):
            cleared = self.python(f"{self.marker}-cleared", session=old)
        unknown = self.python(f"{self.marker}-unknown", session=old)  # doesn't say which Claude
        pattern, dead = f"{self.marker}-left$", int(self.gone())
        for sessions in ([], [(living.pid, "new")], [(dead, old)], [(dead, None)]):
            with self.subTest(sessions), self.world([living.pid] if sessions[:1] == [(living.pid, "new")] else [], sessions):
                self.assertEqual(self.call("pkill", "-f", pattern)[:2], (0, [(left.pid, 15)]))
                self.assertEqual(self.call("killall", name)[:2], (0, [(child, 15)]))
                for p, end in ((cleared, "cleared"), (unknown, "unknown")):
                    self.assertRefused(self.call("pkill", "-f", f"{self.marker}-{end}$"), f"of another session that runs, or may:\n  {p.pid} ")
        for case in (
            {"claudes": [living.pid], "sessions": [(living.pid, old)]},  # runs, or was resumed
            {"sessions": [(living.pid, old)]},
            {"roster": (living.pid, old)},
            {"roster": (dead, old)},  # its daemon is down and will start it again
            {"claudes": [living.pid]},  # started a moment ago, or keeps its notes elsewhere
            {"sessions": [(living.pid, None)]},  # unreadable
        ):
            with self.subTest(case), self.world(**case):
                self.assertRefused(self.call("pkill", "-f", pattern), f"of another session that runs, or may:\n  {left.pid} ")
                self.assertRefused(self.call("killall", name), f"{child} ")
        with self.world([living.pid], [(living.pid, "new")]):  # below a living Claude, whatever it names
            p = guard.Processes()
            p.all[left.pid] = (living.pid, *p.all[left.pid][1:])
            self.assertEqual(p.owner(left.pid), guard.RUNNING)
        with self.world([living.pid]), mock.patch.object(guard, "HELPER", guard.re.compile("")):
            self.assertEqual(self.call("pkill", "-f", pattern)[0], 0)

    def test_which_claudes_have_no_session(self):
        for command in ("claude bg-spare --bg-spare /tmp/x", "claude bg-pty-host --bg-pty-host /tmp/x", "/a/2.1/claude daemon run", "claude agents", "ugrep -r x"):
            self.assertTrue(guard.HELPER.match(command), command)
        for command in ("claude", "claude -p agents", "/a/claude --resume x", "claude --name daemon"):
            self.assertFalse(guard.HELPER.match(command), command)

    def test_the_command_of_28_december_with_the_options_first(self):
        user = guard.pwd.getpwuid(os.getuid()).pw_name
        with mock.patch.dict(os.environ, CLAUDE_PID=str(os.getpid())):
            p = self.python(f"world.ts {self.marker} {user}", session="other")
        self.assertRefused(self.call("pkill", "-TERM", "-u", user, "-n", "-f", f"world.ts {self.marker}"), f"{p.pid} ")
        pid, name = self.orphan(f"{self.marker} {user}")
        self.assertRefused(self.call("pkill", "-TERM", "-f", name), f"of no known session:\n  {pid} ")
        self.assertRefused(self.call("pkill", "-TERM", "-f", user), "of no known session:\n")

    def test_our_session_in_the_arguments_only(self):
        self.python(self.marker, f"CLAUDE_CODE_SESSION_ID={self.session}", session="other")
        self.assertRefused(self.call("pkill", "-f", self.marker))

    def test_no_session_id(self):
        self.python(self.marker, session="other")
        del os.environ["CLAUDE_CODE_SESSION_ID"]
        self.assertRefused(self.call("pkill", "-f", self.marker))

    def test_hidden_environment(self):
        pid, name = self.hidden()
        self.assertEqual(self.call("pkill", *named(name))[:2], (0, [(pid, 15)]))
        self.assertEqual(self.call("killall", name)[:2], (0, [(pid, 15)]))

    def test_hidden_environment_of_another_session(self):
        _, name = self.hidden(session="other")
        self.assertRefused(self.call("pkill", *named(name)))
        self.assertRefused(self.call("killall", name))

    def test_hidden_environment_without_a_parent_that_shows_it(self):
        self.start(self.marker, "60", executable="/bin/sleep")
        with mock.patch.object(guard.Processes, "is_claude", return_value=False):  # one may have started this test
            self.assertRefused(self.call("pkill", *named(self.marker)))

    def test_child_of_the_sessions_claude(self):
        p = self.start(self.marker, "60", executable="/bin/sleep")
        with mock.patch.object(guard.Processes, "is_claude", lambda _, pid: pid == os.getpid()):
            self.assertEqual(self.call("pkill", *named(self.marker))[:2], (0, [(p.pid, 15)]))

    def test_child_of_another_claude(self):
        p = self.start(sys.executable, "-c", PARENT, self.marker, session="", stdout=subprocess.PIPE)
        child = int(p.stdout.readline())
        self.addCleanup(os.kill, child, signal.SIGKILL)
        with mock.patch.object(guard.Processes, "is_claude", lambda _, pid: pid in (p.pid, os.getpid())):
            self.assertRefused(self.call("pkill", *named(self.marker)), f"{child} ")

    def test_below_an_app(self):
        """`open` leaves an app to launchd, with the session's environment."""
        app = self.python(f"{self.marker}-app")
        child = self.python(self.marker)
        real, processes = guard.arguments, guard.Processes

        def opened(program):
            def arguments(pid):
                return (program, *real(pid)[1:]) if pid == app.pid else real(pid)

            def snapshot():
                p = processes()
                p.all[app.pid] = (1, *p.all[app.pid][1:])
                p.all[child.pid] = (app.pid, *p.all[child.pid][1:])
                return p
            return mock.patch.multiple(guard, arguments=arguments, Processes=snapshot)

        home = guard.pwd.getpwuid(os.getuid()).pw_dir
        for folder in ("/Applications", "/Applications/Utilities", f"{home}/Applications", "/System/Applications/Utilities"):
            with self.subTest(folder), opened(f"{folder}/Some App.app/Contents/MacOS/Some App"):
                self.assertRefused(self.call("pkill", "-f", f"{self.marker}-app"), f"{app.pid} ")
                self.assertRefused(self.call("pkill", "-f", f"{self.marker}$"), f"{child.pid} ")
        for folder in (f"{home}/Developer/some/build", "/private/tmp/Applications"):
            with self.subTest(folder), opened(f"{folder}/Some App.app/Contents/MacOS/Some App"):
                code, sent, _, err = self.call("pkill", "-f", self.marker)
                self.assertEqual((code, sorted(sent)), (0, sorted([(app.pid, 15), (child.pid, 15)])), err)

    def test_tools_in_xcode_are_no_apps(self):
        developer = "Contents/Developer"
        tools = (
            f"{developer}/Library/Frameworks/Python3.framework/Versions/3.9/Resources/Python.app/Contents/MacOS/Python",
            f"{developer}/Platforms/MacOSX.platform/Developer/Library/Xcode/Agents/xctest",
            f"{developer}/Toolchains/XcodeDefault.xctoolchain/usr/libexec/swift/pm/swiftpm-testing-helper",
            f"{developer}/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift-test",
        )
        apps = (f"{developer}/Applications/Simulator.app/Contents/MacOS/Simulator", "Contents/MacOS/Xcode", "Contents/Applications/Instruments.app/Contents/MacOS/Instruments")
        p, real = self.python(self.marker), guard.arguments
        processes = guard.Processes()
        processes.all[p.pid] = (1, *processes.all[p.pid][1:])
        for xcode in ("/Applications/Xcode.app", "/Applications/Xcode-beta.app", f"{guard.HOME}/Applications/old/Xcode_26.1.app"):
            for path in (*tools, *apps):
                program = f"{xcode}/{path}"
                with self.subTest(program), mock.patch.object(guard, "arguments", lambda pid: (program, *real(pid)[1:])):
                    self.assertEqual(processes.owner(p.pid), guard.OURS if path in tools else guard.APP)

    def test_our_session_below_another_claude(self):
        """As an MCP server of a nested `claude -p`."""
        p = self.python(self.marker)
        processes, other = guard.Processes(), self.python(f"{self.marker}-claude")
        processes.all[p.pid] = (other.pid, *processes.all[p.pid][1:])
        processes.all[other.pid] = (1, *processes.all[p.pid][1:])
        with mock.patch.object(guard.Processes, "is_claude", lambda _, pid: pid == other.pid):
            self.assertEqual(processes.owner(p.pid), guard.RUNNING)
            processes.claude = other.pid
            self.assertEqual(processes.owner(p.pid), guard.OURS)

    def test_no_known_session(self):
        """Left to launchd, so that a Claude above this test doesn't count."""
        start = f'"$0" -c "{SLEEP}" "$1" >"$2" 2>&1 & echo $!'
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        pid = int(subprocess.run(["/bin/sh", "-c", start, sys.executable, self.marker, self.folder / "out"], env=env, stdout=subprocess.PIPE).stdout)
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        while not (self.folder / "out").stat().st_size:
            time.sleep(0.02)
        self.assertRefused(self.call("pkill", "-f", self.marker), f"of no known session:\n  {pid} ")

    def test_line_separator_in_a_command(self):
        os.environ["LC_ALL"] = "en_US.UTF-8"  # else ps escapes it
        self.python("a\u2028b\rc\nd", session="other")
        p = self.python(self.marker)
        self.assertEqual(self.call("pkill", "-f", self.marker), (0, [(p.pid, 15)], "", ""))

    def test_never_a_claude(self):
        for i, name in enumerate(("bin/claude", "claude/versions/2.1.354")):
            claude = self.folder / name
            claude.parent.mkdir(parents=True)
            self.renamed(f"{self.marker}-{i}", claude)
            with self.subTest(name):
                self.assertRefused(self.call("pkill", *named(f"{self.marker}-{i}")))

    @macos
    def test_never_its_callers(self):
        code = "import subprocess, sys; sys.exit(subprocess.run([sys.argv[1], '-a', '-f', sys.argv[2]]).returncode)"
        p = subprocess.run([sys.executable, "-c", code, SCRIPT, self.marker], capture_output=True, text=True)
        self.assertEqual(p.returncode, 77, p)
        self.assertIn("running this command:", p.stderr)

    @linux
    def test_linux_leaves_out_its_callers(self):
        """Linux's pgrep finds the shell that runs it, too."""
        for options in "-f", "-n -f", "-o -f":
            with self.subTest(options):
                p = self.python(self.marker)
                q = subprocess.run(["/bin/bash", "-c", f"'{SCRIPT}' {options} {self.marker}; exit $?"], capture_output=True, text=True)
                self.assertEqual((q.returncode, q.stderr), (0, ""))
                self.assertEqual(p.wait(10), -signal.SIGTERM)

    @linux
    def test_linux_options_may_follow_the_pattern(self):
        p, foreign = self.python(self.marker), self.python(f"{self.marker}-b", session="other")
        self.assertEqual(self.call("pkill", "-f", f"{self.marker}$", "-u", str(os.getuid()), "-9")[:2], (0, [(p.pid, 9)]))
        self.assertRefused(self.call("pkill", self.marker, "-f"), f"of another session that runs, or may:\n  {foreign.pid} ", f"ours:\n  {p.pid} ")

    @linux
    def test_linux_newest_and_oldest(self):
        a, b = self.python(self.marker), self.python(self.marker)
        for option, p in ("-o", a), ("-n", b):
            self.assertEqual(self.call("pkill", option, "-f", self.marker)[:2], (0, [(p.pid, 15)]))
        self.assertEqual(self.call("pkill", "-n", "-o", "-f", self.marker)[:2], (2, []))

    @linux
    def test_linux_killall(self):
        pid, name = self.hidden()
        self.assertEqual(self.call("killall", "-s", "KILL", name)[:2], (0, [(pid, 9)]))
        self.assertEqual(self.call("killall", "-s", "NONE", name)[:2], (1, []))
        self.assertRefused(self.call("killall", "-r", name), "-r isn't supported")
        script = self.folder / f"s{self.marker[5:15]}"
        script.write_text("#!/bin/bash\nread -r\n")
        script.chmod(0o755)
        p = self.start(str(script), stdin=subprocess.PIPE)
        self.addCleanup(p.stdin.close)
        self.assertEqual(self.call("killall", script.name)[:2], (0, [(p.pid, 15)]))
        self.assertEqual(self.call("pkill", "-x", script.name)[:2], (0, [(p.pid, 15)]))

    @linux
    def test_linux_a_program_deleted_by_an_update(self):
        claude = self.folder / "claude"
        p = self.renamed(self.marker, claude)
        claude.unlink()
        self.assertEqual(guard.arguments(p.pid)[0], str(claude))

    def test_no_match(self):
        self.assertEqual(self.call("pkill", "-f", self.marker), (1, [], "", ""))
        self.assertEqual(self.call("killall", self.marker), (1, [], "", "No matching processes belonging to you were found\n"))
        self.assertEqual(self.call("killall", "-q", self.marker), (1, [], "", ""))

    def test_the_patterns_of_breezy(self):
        path = self.folder / self.marker / "server.js"
        for number, args, command in (
            (9, ("-KILL", "-f", f"qemu-system-.* -avd {self.marker}"), ("qemu-system-aarch64-headless", "-avd", self.marker)),
            (15, ("-f", f"wrangler dev --port {self.marker}"), ("wrangler", "dev", "--port", self.marker)),
            (9, ("-9", "-f", str(path)), (str(path),)),
            (15, ("-f", f"idb_companion --udid {self.marker}"), ("idb_companion", "--udid", self.marker)),
        ):
            with self.subTest(args):
                p = self.python(*command)
                self.assertEqual(self.call("pkill", *args)[:2], (0, [(p.pid, number)]))
                p.kill()
                p.wait()
                self.assertEqual(self.call("pkill", *args)[:2], (1, []))

    def test_signals_and_options(self):
        pid, name = self.hidden()
        parent = str(guard.Processes().all[pid][0])
        for args, number in (("-SIGSTOP",), signal.SIGSTOP), (("-int",), 2), (("-P", parent), 15), (("-u", str(os.getuid())), 15):
            self.assertEqual(self.call("pkill", *args, *named(name))[:2], (0, [(pid, number)]), args)
        self.assertEqual(self.call("pkill", "-1", "-e" if guard.LINUX else "-l", *named(name)), (0, [(pid, 1)], f"kill -1 {pid}\n", ""))
        self.assertEqual(self.call("killall", "-v", name, "-HUP"), (0, [(pid, 1)], f"kill -HUP {pid}\n", ""))
        self.assertEqual(self.call("killall", "-u", str(os.getuid()), "-9", name)[:2], (0, [(pid, 9)]))
        if not guard.LINUX:
            self.assertRefused(self.call("killall", name, "-v"), "after the pattern")
        self.assertEqual(self.call("pkill", "-f", "--", f"-{self.marker}")[0], 1)

    @macos
    def test_the_selection_is_passed_on(self):
        options = ["-P", "1", "-g", "2", "-t", "ttys001", "-F", "file", "-x", "-v"]
        real, asked = guard.run, []

        def run(*command):
            if command[0] != "/usr/bin/pgrep":
                return real(*command)
            asked.append(command)
            return subprocess.CompletedProcess(command, 1, "", "")
        with mock.patch.object(guard, "run", run):
            self.assertEqual(self.call("pkill", "-9", *options, "-l", self.marker)[0], 1)
        self.assertEqual(asked, [("/usr/bin/pgrep", *options, "--", self.marker)])

    def test_only_listing_works_on_any(self):
        pid, name = self.hidden(session="other")
        if not guard.LINUX:
            self.assertEqual(self.call("killall", "-s", name), (0, [], f"kill -TERM {pid}\n", ""))
            self.assertEqual(self.call("killall", "-d", name)[:2], (0, []))
        self.assertEqual(self.call("pkill", "-0", *named(name))[:2], (0, [(pid, 0)]))

    def test_usage(self):
        for args in ((), ("-q", "x"), ("-u",), ("-99", self.marker), ("-f", "(")):
            self.assertEqual(self.call("pkill", *args)[:2], (2, []), args)
        for args in ((), ("-Q", "x"), ("-u", "nobody-of-this-name")):
            self.assertEqual(self.call("killall", *args)[:2], (1, []), args)

    def test_a_failing_check_refuses(self):
        self.python(self.marker)
        real = guard.run
        for broken in ("/usr/bin/pgrep", "/bin/ps"):
            for effect in (subprocess.TimeoutExpired(broken, 10), OSError("gone"), None):
                def run(*command):
                    if command[0] != broken:
                        return real(*command)
                    if effect:
                        raise effect
                    return subprocess.CompletedProcess(command, 3, "", "")
                with self.subTest((broken, effect)), mock.patch.object(guard, "run", run):
                    self.assertRefused(self.call("pkill", "-f", self.marker))

    def test_for_real(self):
        pid = self.python(self.marker)
        other = self.python(f"{self.marker}-other", session="other")
        self.assertEqual(subprocess.run([SCRIPT, "-f", self.marker], capture_output=True).returncode, 77)
        self.assertIsNone(pid.poll())
        begin = time.monotonic()
        self.assertEqual(subprocess.run([SCRIPT, "-f", f"{self.marker}$"], capture_output=True).returncode, 0)
        self.assertLess(time.monotonic() - begin, 5)
        self.assertEqual(pid.wait(10), -signal.SIGTERM)
        self.assertIsNone(other.poll())

    def test_outside_a_session_the_real_ones_run(self):
        # a copy whose /usr/bin is a folder of fakes
        for tool in ("pkill", "killall"):
            fake, copy = self.folder / "real" / tool, self.folder / tool
            fake.parent.mkdir(exist_ok=True)
            fake.write_text('#!/bin/sh\nprintf "%s|" "${0##*/}" "$@"\nexit 5\n')
            copy.write_text(SCRIPT.read_text().replace("/usr/bin/", f"{fake.parent}/"))
            fake.chmod(0o755)
            copy.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
            p = subprocess.run([copy, "-f", "a b", "-u", ""], env=env, capture_output=True, text=True)
            self.assertEqual((p.returncode, p.stdout), (5, f"{tool}|-f|a b|-u||"))

    def test_the_hook_puts_both_first_in_the_path(self):
        settings = json.loads((ROOT / "claude/settings.json").read_text())
        command, = (h["command"] for entry in settings["hooks"]["SessionStart"] for h in entry["hooks"] if "claude/bin" in h["command"])
        file, home = self.folder / "env file.sh", self.folder / "home"
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}

        def hook(**more):
            p = subprocess.run(["/bin/sh", "-c", command], env={**env, **more}, capture_output=True, text=True)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))

        home.mkdir()
        hook(CLAUDE_ENV_FILE=str(file))
        self.assertFalse(file.exists(), "without the folder")
        (home / ".dotfiles").symlink_to(ROOT)
        hook()
        hook(CLAUDE_ENV_FILE="")
        file.write_text("export OTHER=1\n")
        hook(CLAUDE_ENV_FILE=str(file))
        hook(CLAUDE_ENV_FILE=str(file))
        self.assertEqual(file.read_text(), 'export OTHER=1\nexport PATH="$HOME/.dotfiles/claude/bin:$PATH"\n')
        look = '. "$0"; command -v pkill killall; echo "$PATH"'
        p = subprocess.run([*(["/bin/bash", "--norc"] if guard.LINUX else ["/bin/zsh", "-f"]), "-c", look, file], env=env, capture_output=True, text=True)
        folder = f"{home}/.dotfiles/claude/bin"
        self.assertEqual(p.stdout.splitlines(), [f"{folder}/pkill", f"{folder}/killall", f"{folder}:/usr/bin:/bin"])

    def test_not_in_the_owners_bin(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertEqual(os.readlink(SCRIPT.parent / "killall"), "pkill")
        self.assertNotRegex((ROOT / "install-macos.sh").read_text(), "pkill|killall")


if __name__ == "__main__":
    unittest.main()
