"""A made-up GitHub (a local folder) and a made-up opencode; git is real."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parent.parent / "free-run"
loader = importlib.machinery.SourceFileLoader("free_run", str(SCRIPT))
free_run = importlib.util.module_from_spec(importlib.util.spec_from_loader("free_run", loader))
loader.exec_module(free_run)
START, STOP = {"part": {"type": "step-start"}}, {"part": {"type": "step-finish", "reason": "stop"}}


def text(words):
    return {"part": {"type": "text", "text": words}}


class FreeRun(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.repo = self.home / "github/me/public"
        self.repo.mkdir(parents=True)
        self.git("init", "--quiet")
        self.commit({"a.txt": "one\n", "opencode.json": "{}", ".opencode/plugin.js": "bad"})
        (self.home / "bin").mkdir()
        for name, value in {"GITHUB": f"file://{self.home}/github/", "LOCK": self.home / "state/lock"}.items():
            patch = mock.patch.object(free_run, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.dict(os.environ, {"PATH": f"{self.home}/bin:{os.environ['PATH']}", "SECRET": "s3cret"})
        patch.start()
        self.addCleanup(patch.stop)
        self.opencode(START, text("fine"), STOP)

    def git(self, *arguments):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false", *arguments],
                       cwd=self.repo, check=True, capture_output=True)

    def commit(self, files):
        for name, content in files.items():
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(content)
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "x")

    def program(self, name, script):
        path = self.home / "bin" / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)

    def opencode(self, *events, before="", after=""):
        (self.home / "events").write_text("".join(json.dumps(e) + "\n" for e in events))
        seen = self.home
        self.program("opencode", f'env > {seen}/env; ls -A > {seen}/files; cat "$HOME/.config/opencode/opencode.json" > {seen}/config\n'
                                 f'printf "%s\\n" "$@" > {seen}/arguments\n{before}\ncat {seen}/events\n{after}\n')

    def run_it(self, *arguments):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            free_run.main(["--repo", "me/public", *arguments])
        return out.getvalue()

    def seen(self, name):
        return (self.home / name).read_text()

    def effect(self, action):
        return [r["effect"] for r in json.loads(self.seen("config"))["permissions"] if r["action"] in (action, "*")][-1]

    def test_prints_the_last_answer(self):
        self.opencode(START, text("let me look"), START, text("fine"), STOP)
        self.assertEqual("fine\n", self.run_it("do it"))
        self.assertIn("do it", self.seen("arguments"))

    def test_the_model_sees_no_private_environment(self):
        self.run_it("x")
        self.assertNotIn("s3cret", self.seen("env"))
        self.assertNotIn(f"HOME={Path.home()}\n", self.seen("env"))

    def test_the_repositorys_own_opencode_settings_are_left_out(self):
        self.run_it("x")
        self.assertEqual({"a.txt"}, set(self.seen("files").split()))

    def test_reads_only_unless_a_patch_is_wanted(self):
        self.run_it("x")
        self.assertEqual(["allow", "deny", "deny", "deny", "deny"],
                         [self.effect(a) for a in ("read", "edit", "shell", "webfetch", "external_directory")])
        self.run_it("--patch", str(self.home / "p"), "x")
        self.assertEqual(["allow", "deny", "deny"], [self.effect(a) for a in ("edit", "shell", "external_directory")])

    def test_the_patch_applies_and_holds_only_the_models_changes(self):
        self.program("gh", "echo the log\n")
        self.opencode(START, text("ok"), STOP, before="echo two >> a.txt; echo new > b.txt")
        patch = self.home / "p"
        self.run_it("--patch", str(patch), "--ci-run", "12", "x")
        self.assertIn("ci.log", self.seen("files"))
        self.assertNotIn("ci.log", patch.read_text())
        self.assertNotIn("opencode", patch.read_text())
        self.git("apply", str(patch))
        self.assertEqual(("one\ntwo\n", "new\n"), ((self.repo / "a.txt").read_text(), (self.repo / "b.txt").read_text()))

    def test_links_lead_nowhere_and_stay_links_in_the_repository(self):
        (self.home / "outside").write_text("private")
        (self.repo / "link").symlink_to(self.home / "outside")
        self.commit({})
        self.opencode(START, text("ok"), STOP, before=f"cat link > {self.home}/link; echo two >> a.txt")
        self.run_it("--patch", str(self.home / "p"), "x")
        self.assertEqual(str(self.home / "outside"), self.seen("link"))
        self.assertNotIn("link", self.seen("p"))

    def test_git_settings_written_by_the_model_run_nothing(self):
        self.opencode(START, text("ok"), STOP, before=f"mkdir .git; printf '[core]\\nfsmonitor = touch {self.home}/ran\\n' > .git/config; echo two >> a.txt")
        self.run_it("--patch", str(self.home / "p"), "x")
        self.assertFalse((self.home / "ran").exists())
        self.assertIn("+two", self.seen("p"))

    def test_takes_the_ref(self):
        self.git("checkout", "--quiet", "-b", "other")
        self.commit({"c.txt": "c"})
        self.git("checkout", "--quiet", "-")
        self.run_it("--ref", "other", "x")
        self.assertIn("c.txt", self.seen("files"))

    def test_a_repository_that_is_not_public_never_reaches_the_model(self):
        with self.assertRaisesRegex(free_run.Error, "isn't public"):
            free_run.main(["--repo", "me/private", "x"])
        self.assertFalse((self.home / "env").exists())

    def test_a_missing_ci_log_is_an_error(self):
        self.program("gh", "echo gone >&2; exit 1\n")
        with self.assertRaisesRegex(free_run.Error, "gone"):
            self.run_it("--ci-run", "12", "x")

    def test_no_usable_answer_is_unavailable(self):
        length = {"part": {"type": "step-finish", "reason": "length"}}
        for events, after in (([{"type": "error", "error": {"message": "Model unavailable"}}], "exit 1"), ([], "exit 1"), ([], ""),
                              ([START, text("half"), length], ""), ([START, text("before"), START, STOP], ""),
                              ([START, text("fine"), STOP], "exit 3")):
            with self.subTest(events=events, after=after), self.assertRaises(free_run.Unavailable):
                self.opencode(*events, after=after)
                self.run_it("x")

    def test_too_slow_is_unavailable_and_ends_it(self):
        self.opencode(before=f"sleep 300 & echo $! > {self.home}/child; wait")
        with self.assertRaisesRegex(free_run.Unavailable, "after 1 s"):
            self.run_it("--timeout", "1", "x")
        state = subprocess.run(["ps", "-o", "stat=", "-p", self.seen("child").strip()], capture_output=True, text=True).stdout.strip()
        self.assertTrue(state in ("",) or state.startswith("Z"), state)

    def test_refuses_odd_arguments(self):
        for arguments in (["--repo", "../x"], ["--repo", "me/.."], ["--ref", "-x"], ["--ref=--upload-pack=x"], ["--ci-run", "-1"], ["--model", "big-pickle"]):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit):
                self.run_it(*arguments, "x")

    def test_exit_codes(self):
        for arguments, code in ((["--repo", "me/x", " "], 2), (["--help"], 0)):
            self.assertEqual(code, subprocess.run([str(SCRIPT), *arguments], capture_output=True).returncode)
        result = subprocess.run([str(SCRIPT), "--repo", "me/x", "x"], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(self.home)})
        self.assertEqual((75, "free-run: opencode is not installed\n"), (result.returncode, result.stderr))


if __name__ == "__main__":
    unittest.main()
