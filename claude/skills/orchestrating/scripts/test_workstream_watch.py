import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().with_name("workstream_watch.py")
NOW = datetime.now(timezone.utc)


def entry(kind, content, minutes=60, stop=None, **more):
    message = {"id": "m", "content": content, "stop_reason": stop}
    return {"type": kind, "timestamp": (NOW - timedelta(minutes=minutes)).isoformat(), "message": message, **more}


def use(name, ident="t1", **given):
    return entry("assistant", [{"type": "tool_use", "id": ident, "name": name, "input": given}], stop="tool_use")


def result(ident="t1", error=None, **more):
    return entry("user", [{"type": "tool_result", "tool_use_id": ident, "is_error": error, "content": "x"}], **more)


HANDBACK = [use("SubagentHandback"), result()]
DONE = entry("assistant", [{"type": "text", "text": "done"}], stop="end_turn")
BACKGROUND = [use("Bash"), result(toolUseResult={"backgroundTaskId": "b1"})]
NOTICE = entry("user", "<task-notification><task-id>b1</task-id><status>completed</status></task-notification>",
               origin={"kind": "task-notification"})


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.log("s.jsonl", [entry("user", "hi")])

    def log(self, name, entries, account=".claude"):
        path = self.home / account / "projects/p" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(e) + "\n" for e in entries))

    def program(self, name, body, folder="bin"):
        path = self.home / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!{sys.executable}\n{body}\n")
        path.chmod(0o755)

    def run_script(self, *args, account=None):
        # never the real `resource-lease`, nor its state
        env = {**os.environ, "HOME": str(self.home), "PATH": f"{self.home / 'bin'}:/usr/bin:/bin"}
        for name in ("CLAUDE_CONFIG_DIR", "LEASE_STATE", "LEASE_CONFIG"):
            env.pop(name, None)
        if account:
            env["CLAUDE_CONFIG_DIR"] = str(self.home / account)
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=env, capture_output=True,
                              text=True, timeout=60, check=True).stdout


class Ended(Case):
    def worker(self, entries, *args):
        self.log("s/subagents/agent-w.jsonl", entries)
        return next(x for x in self.run_script("--session", "s", *args).splitlines() if x.startswith("w "))

    def assert_ended(self, entries, *args):
        line = self.worker(entries, *args)
        self.assertTrue(line.endswith("ended"), line)

    def assert_flagged(self, entries):
        line = self.worker(entries)
        self.assertIn("! quiet", line)

    def test_handback(self):
        self.assert_ended(HANDBACK)

    def test_handback_with_background_task_left(self):
        self.assert_ended(BACKGROUND + HANDBACK)

    def test_end_turn(self):
        self.assert_ended([DONE])

    def test_end_turn_after_its_task_reported(self):
        self.assert_ended(BACKGROUND + [NOTICE, DONE])

    def test_no_flag_for_calls_or_compactions(self):
        compacted = entry("user", "This session is being continued")
        self.assert_ended([compacted, use("Read"), result(), DONE], "--calls", "0")

    def test_attachment_after_the_end(self):
        self.assert_ended(HANDBACK + [{"type": "attachment"}])

    def test_stuck_and_cut_off_are_flagged(self):
        for entries in ([use("Bash")], [use("Bash"), result()], [use("SubagentHandback"), result(error=True)],
                        HANDBACK + [entry("user", "one more thing")], [DONE, entry("user", "go on")],
                        BACKGROUND + [DONE], [entry("assistant", [], stop="stop_sequence", isApiErrorMessage=True)],
                        [entry("user", "[Request interrupted by user]")]):
            with self.subTest(entries=entries):
                self.assert_flagged(entries)


def named(name, kind="custom-title", key="customTitle"):
    return {"type": kind, key: name}


def takes_over(name, minutes=60, **more):
    return entry("user", f'Use the skill orchestrating. You take over cycle 02 from the session named "{name}"; '
                         "now.md has the state.", minutes, **more)


def reruns(*minutes):
    return [{**use("Bash", command="gh run rerun 123"), "timestamp": (NOW - timedelta(minutes=m)).isoformat()}
            for m in minutes]


class Moves(Case):
    """Session `s` is the orchestrator that asks."""
    def moves(self):
        return self.run_script("--session", "s")

    def test_another_direction_does_not_count(self):
        self.log("s.jsonl", [named("a-01"), entry("user", "Use the skill orchestrating. New workstream: a.")])
        self.log("b1.jsonl", [named("b-01"), entry("user", "Use the skill orchestrating. New workstream: b.", 90),
                              use("Skill", skill="orchestrating"), *reruns(50, 40)])
        self.log("b2.jsonl", [named("b-02"), takes_over("b-01", 30), *reruns(20, 10)])
        self.assertNotIn("times:", self.moves())

    def test_own_moves_count_without_a_predecessor(self):
        self.log("s.jsonl", [entry("user", "Read orchestrator/PROMPT.md and follow it"), *reruns(3, 2, 1)])
        self.assertIn("3 times: gh run rerun", self.moves())

    def test_handover_chain_counts_together(self):
        self.log("one.jsonl", [named("a-01"), entry("user", "Use the skill orchestrating.", 90), *reruns(80)])
        self.log("two.jsonl", [named("a-02"), takes_over("a-01", 70), *reruns(60)])
        self.log("s.jsonl", [named("a-03"), takes_over("a-02", 50), *reruns(40)])
        self.assertIn("3 times: gh run rerun", self.moves())

    def test_name_changes_at_the_handover(self):
        for name in (named("old-45"), named("old-45", "agent-name", "agentName"), named("old-45", "ai-title", "aiTitle")):
            with self.subTest(name=name):
                self.log("old.jsonl", [name, entry("user", "Read the draft.", 90), *reruns(80, 70)])
                self.log("s.jsonl", [named("new-01"), entry(
                    "user", 'Use the skill orchestrating. You take over cycle 01 of the workstream "x; y" from the session '
                            'named "old-45".', 60, origin={"kind": "human"}), *reruns(50)])
                self.assertIn("3 times: gh run rerun", self.moves())

    def test_wordings_of_a_handover(self):
        self.log("old.jsonl", [named("a's 01"), entry("user", "hi", 90), *reruns(80, 70, 65)])
        for text in ('Use the skill orchestrating. You start cycle 03 from the session named "a\'s 01"; now.md has the state.',
                     'You take over cycle 02\nfrom the session named "a\'s 01".', 'Take over from the session\n  named "a\'s 01".',
                     "You take over from the session named 'a's 01'.", "You take over from the session named “a's 01”."):
            with self.subTest(text=text):
                self.log("s.jsonl", [entry("user", text)])
                self.assertIn("3 times: gh run rerun", self.moves())

    def test_reused_name_is_the_last_one_started_before(self):
        self.log("s.jsonl", [named("a-02"), takes_over("a-01", 60)])
        self.log("older.jsonl", [named("a-01"), entry("user", "hi", 200), *reruns(9, 8, 7)])
        self.log("later.jsonl", [named("a-01"), entry("user", "hi", 50), *reruns(9, 8, 7)])
        self.log("right.jsonl", [named("a-01"), entry("user", "hi", 90), *reruns(80, 70)])
        self.assertNotIn("times:", self.moves())
        self.log("right.jsonl", [named("a-01"), entry("user", "hi", 90), *reruns(80, 70, 65)])
        self.assertIn("3 times: gh run rerun", self.moves())

    def test_mentions_do_not_hand_over(self):
        self.log("old.jsonl", [named("a-01"), entry("user", "hi", 90), *reruns(80, 70, 65)])
        phrase = takes_over("a-01")["message"]["content"]
        for first in (entry("user", [{"type": "tool_result", "tool_use_id": "r", "content": phrase}]),
                      takes_over("a-01", isMeta=True), takes_over("a-01", isCompactSummary=True),
                      takes_over("a-01", origin={"kind": "task-notification"}),
                      entry("assistant", [{"type": "text", "text": phrase}]),
                      use("Bash", command=f"claude --bg '{phrase}'")):
            with self.subTest(first=first):
                self.log("s.jsonl", [first])
                self.assertNotIn("times:", self.moves())

    def test_message(self):
        self.log("s.jsonl", reruns(3, 2, 1))
        out = self.moves()
        self.assertNotIn("wiki", out)
        self.assertIn("what do the tries share? Answer in the cycle's log, then --answered", out)


class Repositories(Case):
    def checkout(self, name, url):
        path = self.home / name
        subprocess.run(["git", "init", "--quiet", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", url], check=True)
        return str(path)

    def moves(self, *calls):
        """Each call is (command, cwd)."""
        self.log("s.jsonl", [entry("user", "Use the skill orchestrating.")]
                 + [{**use("Bash", command=c), "timestamp": NOW.isoformat(), "cwd": d} for c, d in calls])
        return self.run_script("--session", "s")

    def test_apart_by_flag(self):
        for command in ("gh pr merge 12 --repo o/{}", "gh run rerun 123 -R o/{}", "gh -R o/{} pr merge 12"):
            with self.subTest(command=command):
                self.assertNotIn("times:", self.moves(*((command.format(n), "/x") for n in "abc")))

    def test_apart_by_cwd(self):
        dirs = [self.checkout(n, f"https://github.com/o/{n}.git") for n in "abc"]
        self.assertNotIn("times:", self.moves(*(("gh pr merge 12", d) for d in dirs)))

    def test_job_by_its_checkout(self):
        a, b, c = (self.checkout(n, f"https://github.com/o/{n}.git") for n in "abc")
        run = "python3 cloud.py run --repo {} --brief fix.md"
        self.assertNotIn("times:", self.moves(*((run.format(d), "/x") for d in (a, b, c))))
        out = self.moves((run.format(a), "/x"), (run.format("."), a), (run.format("../a"), b))
        self.assertIn("3 times: job fix in o/a", out)

    def test_flag_and_checkout_count_together(self):
        here = self.checkout("a", "git@github.com:O/a.git")
        out = self.moves(("gh pr merge 12", here), ("gh pr merge 12 --repo o/a", "/x"),
                         ("gh pr merge 12 -R https://github.com/o/a", here))
        self.assertIn("3 times: gh pr merge 12 in o/a", out)


def lease(resource="screen", left=1200, session="s", **more):
    return {"resource": resource, "session": session, "worker": None, "name": "me", "why": "the tests",
            "until": "u1", "seconds_left": left, **more}


class Leases(Case):
    def fake(self, body):
        self.program("resource-lease", body)

    def state(self, *leases, requests=(), queue=()):
        self.fake(f"print({json.dumps({'leases': leases, 'requests': requests, 'queue': queue})!r})")

    def wait(self):
        return self.run_script("--session", "s", "--wait", "--deadline", "0")

    def assert_woke(self, text):
        out = self.wait()
        self.assertIn(text, out)
        self.assertNotIn("time is up", out)

    def test_lines(self):
        self.state(lease(), lease("xcode", session="other"), lease("simulator", worker="w1"))
        out = self.run_script("--session", "s")
        self.assertIn("screen, 20 min left, for the tests  ok", out)
        self.assertIn("simulator (worker w1)", out)
        self.assertNotIn("xcode", out)

    def test_short_lease_does_not_wake(self):
        for left in (180, 60, 0):
            with self.subTest(left=left):
                self.state(lease(left=left, seconds_quiet=5))
                out = self.wait()
                self.assertIn(f"screen, {left // 60} min left, for the tests  ok", out)
                self.assertIn("time is up", out)

    def test_overdue_wakes_once(self):
        self.state(lease(left=-1, seconds_quiet=5))
        self.assert_woke("! extend or release it")
        self.state(lease(left=-120, seconds_quiet=5))
        again = self.wait()
        self.assertIn("overdue by 2 min", again)
        self.assertIn("time is up", again)
        self.state(lease(left=-60, until="u2"))
        self.assert_woke("! extend or release it")

    def test_wakes_before_the_end_if_it_would_be_lost_there(self):
        for left, quiet, wakes in ((180, 300, True), (180, 299, False), (181, 900, False), (60, None, False)):
            with self.subTest(left=left, quiet=quiet):
                self.state(lease(left=left, seconds_quiet=quiet, until=f"{left} {quiet}"))
                self.assertEqual(wakes, "time is up" not in self.wait())

    def test_about_to_be_lost_and_overdue_wake_once_each(self):
        for left, wakes in ((120, True), (60, False), (-60, True), (-960, False)):
            with self.subTest(left=left):
                self.state(lease(left=left, seconds_quiet=500))
                self.assertEqual(wakes, "time is up" not in self.wait())

    def test_looking_is_not_waking(self):
        self.state(lease(left=-60))
        self.run_script("--session", "s")
        self.assert_woke("! extend or release it")

    def test_request_wakes_once(self):
        ask = {"resource": "screen", "why": "a demo", "by": {"name": "other", "session": "o"}, "since": "t1"}
        self.state(lease(), requests=[ask, {**ask, "resource": "xcode"}])
        self.assert_woke("! other wants screen, for a demo: finish the step and release, move to the cloud, "
                         "or answer with a new time")
        self.assertIn("time is up", self.wait())
        self.state(lease(), requests=[{**ask, "since": "t2", "by": None}])
        self.assert_woke("! the owner wants screen")

    def test_waiter_in_the_queue_does_not_wake(self):
        waiter = {"needs": {"screen": 1}, "why": "a build", "name": None, "session": "o"}
        for since in ("t1", "t2"):
            self.state(lease(), queue=[{**waiter, "since": since}])
            out = self.wait()
            self.assertIn("lease     o waits for screen, for a build: release it when your step ends\n", out)
            self.assertIn("time is up", out)
        ask = {"resource": "screen", "why": "a demo", "by": {"name": "other", "session": "o"}, "since": "t3"}
        self.state(lease(), requests=[ask], queue=[{**waiter, "since": "t2"}])
        self.assert_woke("! other wants screen, for a demo")
        self.state(lease(left=-60), queue=[{**waiter, "since": "t2"}])
        self.assert_woke("! extend or release it")

    def test_broken_lease_is_one_line(self):
        for body, said in ((None, "No such file"), ("raise SystemExit('lease: state is broken')", "state is broken"),
                           ("print('nonsense')", "Expecting value")):
            with self.subTest(said=said):
                if body:
                    self.fake(body)
                out = self.wait()
                self.assertEqual(1, sum(x.startswith("lease ") for x in out.splitlines()), out)
                self.assertIn(said, out)
                self.assertIn("time is up", out)

    def test_slow_lease(self):
        self.fake(f"import time; time.sleep(6); print({json.dumps({'leases': [lease()], 'requests': [], 'queue': []})!r})")
        self.assertIn("screen, 20 min left", self.run_script("--session", "s"))

    def test_without_an_answer(self):
        spec = importlib.util.spec_from_file_location("workers", SCRIPT)
        workers = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(workers)
        with mock.patch.object(workers, "program", lambda _: __file__), \
                mock.patch.object(workers.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 30)):
            [(line, key)] = workers.leases("s")
            self.assertIn("! claude-account pick failed", workers.next_account())
        self.assertIn("! resource-lease status failed", line)
        self.assertIsNone(key)


class Accounts(Case):
    """Session `w` runs on another config folder than ~/.claude."""
    def setUp(self):
        super().setUp()
        self.log("w.jsonl", [named("a-02"), takes_over("a-01", 50), *reruns(40, 30)], "other")

    def limits(self, used, account="other"):
        (self.home / account / "statusline-latest.json").write_text(json.dumps(
            {"rate_limits": {"five_hour": {"used_percentage": used, "resets_at": NOW.timestamp() + 3600}}}))

    def look(self, *args):
        return self.run_script("--session", "w", *args, account="other")

    def pick(self, body):
        self.program("claude-account", body)

    def test_logs_of_its_own_account(self):
        self.log("w/subagents/agent-x.jsonl", [use("Bash")], "other")
        self.log("w/subagents/agent-y.jsonl", [use("Bash")])
        out = self.look()
        self.assertIn("\nx ", out)
        self.assertNotIn("\ny ", out)

    def test_predecessor_on_the_other_account(self):
        self.log("old.jsonl", [named("a-01"), entry("user", "hi", 90), *reruns(80)])
        self.assertNotIn("times:", self.look())
        self.log("w.jsonl", [named("a-02"), takes_over("a-01", 50), *reruns(40, 30, 20)], "other")
        self.assertIn("3 times: gh run rerun", self.look())

    def test_account_at_the_limit(self):
        self.pick("import sys; assert sys.argv[1] == 'pick'; print('private'); print('room: in ' + sys.argv[2])")
        self.limits(96)
        self.assertIn(f"account   private, room: in {os.getcwd()}\n", self.look("--usage", "95"))
        self.assertNotIn("account ", self.look("--usage", "97"))

    def test_account_off_the_path(self):
        self.program("claude-account", "print('private')", ".dotfiles/bin")
        self.limits(96)
        self.assertIn("account   private\n", self.look("--usage", "95"))

    def test_account_that_can_not_be_told(self):
        self.limits(96)
        self.assertNotIn("account ", self.look("--usage", "95"))  # no such command
        for body, said in (("import sys; print('no account: used up, wait until 18:40'); sys.exit(75)", "no account: used up, wait until 18:40"),
                           ("import sys; sys.exit('claude-account: no folder')", "claude-account: no folder"),
                           ("import sys; sys.exit(2)", "! claude-account pick failed: exit 2")):
            with self.subTest(said=said):
                self.pick(body)
                self.assertIn(f"account   {said}\n", self.look("--usage", "95"))


class Usage(Case):
    def readings(self, h5, d7=10, resets=None):
        """What `claude-account` says; the status file always says 1 %."""
        resets = resets or (int(time.time()) // 600 + 12) * 600
        (self.home / ".claude/statusline-latest.json").write_text(json.dumps(
            {"rate_limits": {"five_hour": {"used_percentage": 1, "resets_at": resets}}}))
        u = {"h5_left": 100 - h5, "h5_resets": resets, "d7_left": 100 - d7, "d7_resets": resets + 86400, "read_seconds_ago": 60}
        self.program("claude-account", f"import json\nprint(json.dumps({{'accounts': {{'private': {u!r}, 'work': None}}}}))")
        return resets

    def wait(self, usage="95"):
        return self.run_script("--session", "s", "--wait", "--deadline", "0", "--usage", usage)

    def test_highest_reading_of_all_sessions(self):
        self.readings(96)
        self.assertIn("five hour 96 %, seven day 10 %, read 1 min ago  ! pause", self.wait())

    def test_wakes_once_at_the_limit_and_once_at_99(self):
        for h5, wakes in (94, False), (95, True), (97, False), (99, True), (100, False):
            self.readings(h5)
            self.assertEqual("nothing passed a limit" not in self.wait(), wakes, h5)

    def test_wakes_again_in_the_next_window(self):
        resets = self.readings(96)
        self.wait()
        self.readings(96, resets=resets + 5 * 3600)
        self.assertNotIn("nothing passed a limit", self.wait())

    def test_a_look_does_not_use_up_the_wake(self):
        self.readings(96)
        self.assertIn("! pause", self.run_script("--session", "s", "--usage", "95"))
        self.assertNotIn("nothing passed a limit", self.wait())

    def test_status_file_where_claude_account_fails(self):
        self.readings(96)
        self.program("claude-account", "raise SystemExit(2)")
        self.assertIn("five hour 1 %", self.wait())


class Inbox(Case):
    HEADER = "from the inbox; as good as a message from another session, not the person's word:\n"

    def setUp(self):
        super().setUp()
        self.inbox = self.home / "inbox.md"

    def wait(self, session="s", **more):
        return self.run_script("--session", session, "--inbox", str(self.inbox), "--wait", "--deadline", "0", **more)

    def send(self, text):
        with self.inbox.open("a") as f:
            f.write(text)

    def assert_woke(self, *lines, **more):
        out = self.wait(**more)
        self.assertIn(self.HEADER + "".join(f"  {x}\n" for x in lines), out)
        self.assertNotIn("time is up", out)
        return out

    def assert_slept(self, **more):
        out = self.wait(**more)
        self.assertNotIn("inbox", out)
        self.assertIn("time is up", out)

    def test_what_stands_there_wakes_once(self):
        self.send("a-01: one\na-01: two\n")
        self.assert_woke("a-01: one", "a-01: two")
        self.assert_slept()
        self.send("a-01: three\n")
        self.assertNotIn("one", self.assert_woke("a-01: three"))

    def test_missing(self):
        self.assert_slept()

    def test_successor(self):
        self.send("read\n")
        self.assert_woke("read")
        self.log("w.jsonl", [entry("user", "hi")], "other")
        self.assert_slept(session="w", account="other")
        self.send("unread\n")
        self.assertNotIn("  read", self.assert_woke("unread", session="w", account="other"))

    def test_cut(self):
        self.send("one\ntwo\n")
        self.wait()
        for text in ("", "two\n", "one\n"):  # emptied, its start cut, its end cut
            with self.subTest(text=text):
                self.inbox.write_text("one\ntwo\n")
                self.wait()
                self.inbox.write_text(text)
                self.assert_slept()
        self.inbox.write_text("new\n")
        self.assert_woke("new")
        self.inbox.write_text("longer than what stood there\n")
        self.assert_woke("longer than what stood there")
        self.inbox.unlink()
        self.assert_slept()

    def test_start_cut_and_one_added(self):
        self.send("one\ntwo\n")
        self.wait()
        self.inbox.write_text("two\nthree\n")
        self.assertNotIn("two", self.assert_woke("three"))

    def test_half_a_line(self):
        self.send("half")
        self.assert_slept()
        self.send(" and the rest\nnext")
        self.assertNotIn("next", self.assert_woke("half and the rest"))

    def test_over_4_kb(self):
        lines = [f"{i:02}" + "x" * 997 for i in range(6)]  # 1000 bytes each
        self.send("".join(f"{x}\n" for x in lines))
        self.assertIn("2000 bytes left", self.assert_woke(*lines[:4]))
        self.assertNotIn("bytes left", self.assert_woke(*lines[4:]))
        self.assert_slept()

    def test_a_line_over_4_kb(self):
        self.send("x" + "é" * 3000 + "\n")
        self.assertIn("1907 bytes left", self.assert_woke("x" + "é" * 2047))
        self.assert_woke("é" * 953)

    def test_rewritten_while_a_line_is_half_read(self):
        self.send("x" * 5000 + "\n")
        self.wait()
        self.inbox.write_text("new\n")
        self.assert_woke("new")

    def test_a_look_reads_nothing(self):
        self.send("one\n")
        self.assertIn("  one\n", self.run_script("--session", "s", "--inbox", str(self.inbox)))
        self.assert_woke("one")

    def test_not_read_unless_printed(self):
        self.send("one\n")
        gone, out = os.pipe()
        os.close(gone)
        self.addCleanup(os.close, out)
        subprocess.run([sys.executable, "-I", str(SCRIPT), "--session", "s", "--inbox", str(self.inbox), "--wait", "--deadline", "0"],
                       env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"}, stdout=out, stderr=subprocess.DEVNULL, timeout=60)
        self.assert_woke("one")

    def test_without_the_option(self):
        self.send("one\n")
        out = self.run_script("--session", "s", "--wait", "--deadline", "0")
        self.assertNotIn("inbox", out)
        self.assertIn("time is up", out)
        self.assertEqual(sorted(x.name for x in self.home.glob("inbox*")), ["inbox.md"])


class SkillLine(Case):
    """The skill's line for a step with a lease, stopped by a signal to the whole process group, as TaskStop does."""
    def test_a_stopped_step_releases(self):
        line = re.search(r"`(resource-lease take .*; STEP\))`", (SCRIPT.parent.parent / "SKILL.md").read_text())[1]
        self.program("resource-lease", f"import sys; print(sys.argv[1], file=open({str(self.home / 'calls')!r}, 'a'))")
        for shell in filter(shutil.which, ("zsh", "bash")):
            for sent in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                with self.subTest(shell=shell, sent=sent.name):
                    (self.home / "calls").unlink(missing_ok=True)
                    step = subprocess.Popen([shell, "-c", line.replace("STEP", "echo; sleep 30")], stdout=subprocess.PIPE, start_new_session=True,
                                            env={"HOME": str(self.home), "PATH": f"{self.home / 'bin'}:/usr/bin:/bin"})
                    step.stdout.readline()
                    time.sleep(0.2)  # until `sleep` runs
                    os.killpg(step.pid, sent)
                    step.communicate(timeout=10)  # the end of the output: the trap has run too
                    self.assertEqual((self.home / "calls").read_text().split(), ["take", "release"])


class Help(Case):
    def test_help(self):
        out = " ".join(self.run_script("--help").split())
        self.assertIn("goes quiet without having ended", out)
        self.assertIn("an ended subagent needs none", out)
        self.assertIn("a lease of the session is overdue, about to be lost or asked for", out)
        self.assertIn("the same move a third time in one repository", out)
        self.assertIn("a new line stands in the inbox", out)


if __name__ == "__main__":
    unittest.main()
