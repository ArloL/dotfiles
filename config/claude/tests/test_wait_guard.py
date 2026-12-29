import contextlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.dont_write_bytecode = True
SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "wait_guard.py"
SETTINGS = SCRIPT.parents[2] / "claude/settings.json"
spec = importlib.util.spec_from_file_location("wait_guard", SCRIPT)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
WAIT = "for i in {1..16}; do grep -q '^done' run.out && break; sleep 10; done; tail -5 run.out"


class Length(unittest.TestCase):
    """How long a call may take."""

    def longest(self, expected, *commands, **options):
        for command in commands:
            with self.subTest(command):
                self.assertEqual(hook.longest({"command": command, **options}), expected)

    def test_no_sign(self):
        self.longest(0, "ls", "npm test", "grep sleep x", "man sleep", "sleep $N", "for i in {1..500}; do ls; done")
        self.longest(0, "npm test", timeout=120_000)

    def test_sleeps_add_up(self):
        self.longest(30, "sleep 30", "sleep 10; ls && sleep 20", "sleep .5m", "timeout 40 sleep 30", "(sleep 30)")

    def test_loops(self):
        self.longest(60, "for i in {1..6}; do a && break; sleep 10; done", "for i in $(seq 6); do sleep 10; done", "for i in `seq 2 7`; do sleep 10; done",
                     "for ((i=0; i<6; i++)); do sleep 10; done", "for ((i = 1; i <= 6; i++)) do sleep 10; done", "for i in a b c d e f; do\n  sleep 10\ndone",
                     "for i in 1 2; do for j in 1 2; do sleep 10; done; sleep 10; done", "for i in {1..5}; do sleep 10; done; sleep 10")
        self.longest(120, "while ! a; do sleep 5; done", "until a; do sleep 1; done", 'for i in "${all[@]}"; do sleep 200; done')

    def test_never_longer_than_its_timeout(self):
        self.longest(120, WAIT)
        self.longest(50, WAIT, timeout=50_000)
        self.longest(170, WAIT, "npm test", "sleep 5", timeout=170_000)
        self.longest(180, WAIT, "npm test", timeout=600_000)

    def test_background(self):
        self.longest(0, WAIT, "npm test", timeout=600_000, run_in_background=True)

    def test_written_not_run(self):
        self.longest(0, "cat > x.sh <<'E'\nsleep 100\nE\nls", "cat <<-E\n\tsleep 100\n\tE")
        self.longest(20, "cat > x.sh <<E && sleep 20\nsleep 100\nE")

    def test_a_long_command_is_quick(self):
        for command in "for i in {1..3}; do sleep 1; done <<E\n" * 5000, "\n" * 20000, "for ((" * 20000:
            with self.subTest(command[:20]):
                begin = time.monotonic()
                hook.slept(command)
                self.assertLess(time.monotonic() - begin, 1)


class Transcript(unittest.TestCase):
    def setUp(self):
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        self.session = folder / "s.jsonl"
        self.transcript = folder / "s/subagents/agent-a1.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.now = time.time()
        self.write(self.text("m0", 900), self.call("m0", "c0", 900), self.result("c0", 200))

    def entry(self, kind, ago, **message):
        stamp = datetime.fromtimestamp(self.now - ago, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return {"type": kind, "timestamp": stamp, "message": message}

    def text(self, message, ago):
        return self.entry("assistant", ago, id=message, content=[{"type": "text", "text": "x"}])

    def call(self, message, call, ago):
        return self.entry("assistant", ago, id=message, content=[{"type": "tool_use", "id": call, "name": "Bash", "input": {}}])

    def result(self, call, ago, text="x"):
        return self.entry("user", ago, content=[{"type": "tool_result", "tool_use_id": call, "content": text}])

    def write(self, *entries):
        with open(self.transcript, "a") as file:
            file.writelines(json.dumps(e, separators=(",", ":")) + "\n" for e in entries)

    def event(self, call, command=WAIT, timeout=170_000, **more):
        return {"session_id": "s", "transcript_path": str(self.session), "agent_id": "a1", "tool_name": "Bash", "tool_use_id": call,
                "tool_input": {"command": command, "timeout": timeout}, **more}

    def judge(self, *args, **more):
        return hook.judge(self.event(*args, **more), self.now)

    def second(self, ago=165, text="x"):
        self.write(self.text("m1", ago), self.call("m1", "c1", ago - 1), self.call("m1", "c2", ago - 1), self.call("m1", "c3", ago - 1), self.result("c1", 1, text))


class Turn(Transcript):
    def test_the_second_wait(self):
        self.second()
        self.assertIn("already run 165 s and this call may take 170 s more", self.judge("c2"))
        self.assertIsNone(self.judge("c2", "ls", None))
        self.assertIsNone(self.judge("c2", "sleep 100", None))
        self.assertIsNone(self.judge("c2", tool_input={"command": WAIT, "timeout": 170_000, "run_in_background": True}))

    def test_a_young_turn(self):
        self.second(ago=109)
        self.assertIsNone(self.judge("c2"))
        self.assertIsNone(self.judge("c2", timeout=600_000))

    def test_sent_again(self):
        self.second()
        self.write(self.result("c2", 0), self.call("m2", "c4", 0))
        self.assertIsNone(self.judge("c4"))

    def test_the_first_call_runs_however_long_the_answer_took(self):
        self.write(self.text("m1", 250), self.call("m1", "c1", 1))
        self.assertIsNone(self.judge("c1"))

    def test_only_in_a_subagent(self):
        self.second()
        event = self.event("c2")
        del event["agent_id"]
        self.assertIsNone(hook.judge(event, self.now))

    def test_not_written_yet(self):
        self.second()
        self.assertIsNone(self.judge("c9"))

    def test_a_turn_longer_than_what_is_read_first(self):
        self.second(text="x" * 5000)
        for size in 100, 1000, 6000:
            with self.subTest(size), mock.patch.object(hook, "CHUNK", size):
                self.assertIn("already run 165 s", self.judge("c2"))

    def main(self, text):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(text)):
            hook.main()
        return out.getvalue()

    def test_its_own_faults_are_silent(self):
        for text in "", "{", "[]", "{}", '{"tool_name": "Bash", "agent_id": "a"}', json.dumps(self.event("c1", transcript_path="/dev/null/x")):
            self.assertEqual(self.main(text), "")
        with open(self.transcript, "a") as file:
            file.write('{"type":"assistant"\n')
        self.assertEqual(self.main(json.dumps(self.event("c0"))), "")


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class Hook(Transcript):
    """The command in settings.json, with the script linked into a made-up $HOME."""

    def setUp(self):
        super().setUp()
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        (self.home / ".config").mkdir()
        (self.home / ".config/claude").symlink_to(SCRIPT.parent)
        [entry] = json.loads(SETTINGS.read_text())["hooks"]["PreToolUse"]
        [self.hook] = [h for h in entry["hooks"] if "wait_guard.py" in h["command"]]
        self.assertEqual(entry["matcher"], "Bash")
        self.assertNotIn("if", self.hook)

    def run_hook(self, event, code=0):
        p = subprocess.run(["/bin/sh", "-c", self.hook["command"]], input=json.dumps(event), env={**os.environ, "HOME": str(self.home)}, capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stderr), (code, ""))
        return p.stdout and json.loads(p.stdout)["hookSpecificOutput"]

    def test_the_answer(self):
        self.second()
        answer = self.run_hook(self.event("c2", "printf 'a\\n'; " + WAIT))
        self.assertEqual((answer["hookEventName"], answer["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertIn("nothing of this command was run", answer["permissionDecisionReason"])
        self.assertEqual(self.run_hook(self.event("c1")), "")
        self.assertEqual(self.run_hook(self.event("c2", "ls", None)), "")

    def test_what_starts_no_python(self):
        """The script would fail here."""
        (self.home / ".config/claude").unlink()
        (self.home / ".config/claude").mkdir()
        (self.home / ".config/claude/wait_guard.py").write_text("raise SystemExit(2)")
        self.run_hook({"tool_input": {"command": WAIT, "timeout": 170_000}})
        self.run_hook({"agent_id": "a", "tool_input": {"command": "ls"}})
        self.run_hook(self.event("c2"), code=1)  # Claude Code takes 2 as a refusal

    def test_not_installed(self):
        (self.home / ".config/claude").unlink()
        self.assertEqual(self.run_hook(self.event("c2")), "")


if __name__ == "__main__":
    unittest.main()
