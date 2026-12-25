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
        env = {**os.environ, "HOME": str(self.home)}
        env.pop("CLAUDE_CONFIG_DIR", None)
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


class Help(Case):
    def test_help(self):
        out = " ".join(self.run_script("--help").split())
        self.assertIn("goes quiet without having ended", out)
        self.assertIn("an ended subagent needs none", out)


if __name__ == "__main__":
    unittest.main()
