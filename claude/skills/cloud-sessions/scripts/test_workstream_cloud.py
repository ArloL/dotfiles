"""A made-up `claude`, a repository on disk as GitHub, and made-up time."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import workstream_cloud

BRANCH = "claude/report-x"


class Clock:
    def __init__(self, events=()):
        self.now, self.events = 0, dict(events)

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        for at in sorted(t for t in self.events if t <= self.now):
            self.events.pop(at)()

    def strftime(self, _):
        return "0101000000"


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.origin, self.repo, self.cloud = (self.home / n for n in ("origin.git", "repo", "cloud"))
        env = {"HOME": str(self.home), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               **{f"GIT_{who}_{what}": "x@example.org" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.git(self.home, "init", "--quiet", "--bare", "--initial-branch=main", str(self.origin))
        self.git(self.home, "clone", "--quiet", str(self.origin), str(self.repo))
        self.git(self.repo, "checkout", "--quiet", "-B", "main")
        self.git(self.repo, "commit", "--quiet", "--allow-empty", "--message", "first")
        self.git(self.repo, "push", "--quiet", "origin", "main")
        self.git(self.home, "clone", "--quiet", str(self.origin), str(self.cloud))
        self.git(self.cloud, "checkout", "--quiet", "--orphan", BRANCH)
        self.brief = self.home / "job.md"
        self.brief.write_text("Do it.")

    def git(self, folder, *args):
        return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout

    def push(self, subject, report="started\n", **more):
        for name, text in {"report.md": report, **{n + ".md": t for n, t in more.items()}}.items():
            (self.cloud / name).write_text(text)
        self.git(self.cloud, "add", "--all")
        self.git(self.cloud, "commit", "--quiet", "--allow-empty", "--message", subject)
        self.git(self.cloud, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")

    def call(self, *args, events=()):
        """The exit code and what was printed."""
        out = io.StringIO()
        argv = ["workstream_cloud.py", args[0], "--repo", str(self.repo), "--brief", str(self.brief), *args[1:]]
        with mock.patch.object(workstream_cloud, "time", Clock(events)) as self.clock, mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as end:
            workstream_cloud.main()
        return end.exception.code, out.getvalue()

    def wait(self, *args, **more):
        return self.call("wait", "--branch", BRANCH, *args, **more)

    def on_origin(self):
        return self.git(self.origin, "branch", "--list", BRANCH).strip()


class Wait(Case):
    def test_done(self):
        report = "".join(f"line {n}\n" for n in range(1, 31)) + "## Details\nmore\n"
        code, said = self.wait(events={60: lambda: self.push("started"), 120: lambda: self.push("done", report)})
        self.assertEqual(code, 0, said)
        self.assertIn("line 25\n", said)
        self.assertNotIn("line 26\n", said)
        self.assertIn("31: ## Details", said)
        self.assertEqual((self.home / "job.report.md").read_text(), report)
        self.assertEqual(self.on_origin(), "", "the branch is deleted")

    def test_a_branch_with_more_than_the_report_stays(self):
        self.push("done", "result\n", code="x")
        code, said = self.wait()
        self.assertEqual(code, 0, said)
        self.assertIn("kept", said)
        self.assertIn(BRANCH, self.on_origin())

    def test_not_started(self):
        code, said = self.wait()
        self.assertEqual((code, said.split(":")[0]), (1, "NOT STARTED"))
        self.assertTrue(600 < self.clock.now < 700)

    def test_silent(self):
        self.push("half way")
        code, said = self.wait("--session", "session_abc")
        self.assertEqual(code, 1)
        self.assertTrue(said.startswith("SILENT for 30 min, last progress: half way"), said)
        self.assertIn(f"--branch {BRANCH} --session session_abc", said)

    def test_a_push_ends_the_silence(self):
        self.push("one")
        events = {1500: lambda: self.push("two"), 3000: lambda: self.push("done", "result\n")}
        self.assertEqual(self.wait(events=events)[0], 0)

    def test_overrun(self):
        self.push("one")
        code, said = self.wait("--deadline", "20")
        self.assertEqual((code, said.split(" after")[0]), (1, "OVERRUN"))

    def test_polls_fail(self):
        self.origin.rename(self.home / "away")
        code, said = self.wait()
        self.assertEqual((code, said.split(":")[0]), (1, "POLLS FAIL"))


class Run(Case):
    def claude(self, body):
        path = self.home / "bin/claude"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        patch = mock.patch.dict(os.environ, PATH=f"{path.parent}:/usr/bin:/bin")
        patch.start()
        self.addCleanup(patch.stop)

    def test_starts_with_the_brief_and_waits(self):
        self.claude(f'[ -t 1 ] || exit 1; printf "%s\\n" "$@" > {self.home}/args; echo "Created session_ABCDEFGHIJ12"')
        self.push("done", "result\n")
        code, said = self.call("run", "--branch", BRANCH, "--model", "sonnet", "--environment", "env_1")
        self.assertEqual(code, 0, said)
        self.assertIn("started session_ABCDEFGHIJ12", said)
        args = (self.home / "args").read_text()
        for text in "--model\nsonnet", "env_1", "--cloud\nDo it.", f"HEAD:refs/heads/{BRANCH}":
            self.assertIn(text, args)

    def test_no_session(self):
        self.claude("echo please log in")
        code, _ = self.call("run")
        self.assertTrue(code.startswith("NOT STARTED"), code)
        self.assertIn("please log in", code)

    def test_commits_that_are_not_pushed(self):
        self.claude(f"touch {self.home}/started")
        self.git(self.repo, "commit", "--quiet", "--allow-empty", "--message", "mine")
        code, _ = self.call("run")
        self.assertIn("not on a pushed branch", code)
        self.assertFalse((self.home / "started").exists())


if __name__ == "__main__":
    unittest.main()
