import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT = Path(__file__).resolve().with_name("workers.py")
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
RERUNS = [use("Bash", command="gh run rerun 123")] * 3


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.log("s.jsonl", [entry("user", "hi")])

    def log(self, name, entries):
        path = self.home / ".claude/projects/p" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(e) + "\n" for e in entries))

    def run_script(self, *args):
        # never the real `lease`, nor its state
        env = {**os.environ, "HOME": str(self.home), "PATH": f"{self.home / 'bin'}:/usr/bin:/bin"}
        for name in ("CLAUDE_CONFIG_DIR", "LEASE_STATE", "LEASE_CONFIG"):
            env.pop(name, None)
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


class Moves(Case):
    def moves(self, first):
        self.log("old.jsonl", first + [{**e, "timestamp": NOW.isoformat()} for e in RERUNS])
        return self.run_script("--session", "s")

    def test_earlier_sessions_are_recognised(self):
        for first in (entry("user", "Use the skill orchestrating. You take over cycle 2."),
                      entry("user", "Read orchestrator/PROMPT.md and follow it.", origin={"kind": "human"}),
                      entry("user", "<command-message>orchestrating</command-message>\n"
                                    "<command-name>/orchestrating</command-name>"),
                      use("Skill", skill="orchestrating")):
            with self.subTest(first=first):
                self.assertIn("3 times: gh run rerun", self.moves([first]))

    def test_mentions_do_not_count(self):
        phrase = "orchestrator/PROMPT.md and follow it. Use the skill orchestrating."
        for first in (entry("user", [{"type": "tool_result", "tool_use_id": "r", "content": phrase}]),
                      entry("user", phrase, isMeta=True),
                      entry("user", phrase, origin={"kind": "task-notification"}),
                      entry("assistant", [{"type": "text", "text": phrase}]),
                      use("Bash", command=f"grep '{phrase}' x")):
            with self.subTest(first=first):
                self.assertNotIn("times:", self.moves([first]))

    def test_message(self):
        out = self.moves([entry("user", "Read orchestrator/PROMPT.md and follow it")])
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
        path = self.home / "bin/lease"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!{sys.executable}\n{body}\n")
        path.chmod(0o755)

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

    def test_running_out_wakes_once(self):
        self.state(lease(left=181))
        self.assertIn("time is up", self.wait())
        self.state(lease(left=180))
        self.assert_woke("! extend or release it")
        self.state(lease(left=-120))
        again = self.wait()
        self.assertIn("overdue by 2 min", again)
        self.assertIn("time is up", again)
        self.state(lease(left=60, until="u2"))
        self.assert_woke("! extend or release it")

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

    def test_waiter_in_the_queue_asks(self):
        self.state(lease(), queue=[{"needs": {"screen": 1}, "why": "a build", "name": None, "session": "o", "since": "t"}])
        self.assert_woke("! o wants screen, for a build")

    def test_broken_lease_is_one_line(self):
        for body, said in ((None, "No such file"), ("raise SystemExit('lease: state is broken')", "state is broken"),
                           ("print('nonsense')", "Expecting value"), ("import time; time.sleep(30)", "timed out")):
            with self.subTest(said=said):
                if body:
                    self.fake(body)
                out = self.wait()
                self.assertEqual(1, sum(x.startswith("lease ") for x in out.splitlines()), out)
                self.assertIn(said, out)
                self.assertIn("time is up", out)


class Help(Case):
    def test_help(self):
        out = " ".join(self.run_script("--help").split())
        self.assertIn("goes quiet without having ended", out)
        self.assertIn("an ended subagent needs none", out)
        self.assertIn("a lease of the session is running out or asked for", out)
        self.assertIn("the same move a third time in one repository", out)


if __name__ == "__main__":
    unittest.main()
