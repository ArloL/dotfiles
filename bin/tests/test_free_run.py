"""A made-up podman that notes its arguments and hands back a made-up result."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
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
        self.home = Path(folder.name)
        (self.home / "bin").mkdir()
        for patch in (mock.patch.object(free_run, "LOCK", self.home / "state/lock"),
                      mock.patch.dict(os.environ, {"PATH": f"{self.home}/bin:/usr/bin:/bin", "SECRET": "s3cret"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.result(START, text("fine"), STOP)

    def program(self, name, script):
        path = self.home / "bin" / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)

    def result(self, *events, code=0, missing="none"):
        with tarfile.open(self.home / "tar", "w") as tar:
            for name, data in ("events", "".join(json.dumps(e) + "\n" for e in events)), ("patch", "the patch"):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data.encode()))
        self.program("podman", f"""echo "$1 $2" >> {self.home}/calls
case "$1 $2" in {missing}) exit 1;; esac
[ "$1" = run ] || exit 0
for a; do printf '%s\\n' "$a"; done > {self.home}/run; cat > {self.home}/stdin
cat {self.home}/tar; exit {code}
""")

    def run_it(self, *arguments):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            free_run.main(["--repo", "me/public", *arguments])
        return out.getvalue()

    def seen(self, name):
        return (self.home / name).read_text()

    def test_prints_the_last_answer(self):
        self.result(START, text("let me look"), START, text("fine"), STOP)
        self.assertEqual("fine\n", self.run_it("--ref", "b", "do it"))
        self.assertIn("do it", self.seen("run"))
        self.assertIn("--env=REF=b\n", self.seen("run"))

    def test_the_container_gets_nothing_of_this_machine(self):
        self.run_it("x")
        run = self.seen("run")
        self.assertNotIn("s3cret", run)
        self.assertNotIn(str(Path.home()), run)
        self.assertEqual(1, run.count("--volume="))
        for option in ("--network=free-run", "--cap-drop=all", "--security-opt=no-new-privileges", "--http-proxy=false"):
            self.assertIn(option + "\n", run)

    def test_each_repository_has_its_own_cache(self):
        names = {next(o for o in free_run.command("i", repo, "HEAD", "m", "p", 1) if "--volume" in o) for repo in ("a/b-c", "a-b/c", "A/B-C")}
        self.assertEqual(2, len(names))

    def test_saves_the_patch(self):
        self.run_it("--patch", str(self.home / "p"), "x")
        self.assertEqual("the patch", self.seen("p"))

    def test_hands_over_the_ci_log(self):
        self.program("gh", "echo the log\n")
        self.run_it("--ci-run", "12", "x")
        self.assertEqual("the log\n", self.seen("stdin"))
        self.assertIn("/tmp/ci.log", self.seen("run"))

    def test_a_missing_ci_log_is_an_error(self):
        self.program("gh", "echo gone >&2; exit 1\n")
        with self.assertRaisesRegex(free_run.Error, "gone"):
            self.run_it("--ci-run", "12", "x")

    def test_makes_what_is_missing(self):
        for missing, made in (("'info '", "machine start"), ("'network exists'", "network create"), ("'image exists'", "build --tag")):
            with self.subTest(missing=missing):
                self.run_it("x")
                self.assertNotIn(made, self.seen("calls"))
                self.result(START, text("fine"), STOP, missing=missing)
                self.run_it("x")
                self.assertIn(made, self.seen("calls"))
                (self.home / "calls").unlink()
                self.result(START, text("fine"), STOP)

    def test_a_repository_that_is_not_public_is_an_error(self):
        self.result(code=3)
        with self.assertRaisesRegex(free_run.Error, "isn't public"):
            self.run_it("x")

    def test_no_usable_answer_is_unavailable(self):
        length = {"part": {"type": "step-finish", "reason": "length"}}
        for events, code in (([{"type": "error", "error": {"message": "Model unavailable"}}], 4), ([], 4), ([], 0), ([START, text("fine"), STOP], 124),
                             ([START, text("half"), length], 0), ([START, text("before"), START, STOP], 0), ([START, text("fine"), STOP], 4)):
            with self.subTest(events=events, code=code), self.assertRaises(free_run.Unavailable):
                self.result(*events, code=code)
                self.run_it("--patch", str(self.home / "p"), "x")
        self.assertFalse((self.home / "p").exists())

    def test_refuses_odd_arguments(self):
        for arguments in (["--repo", "../x"], ["--repo", "me/.."], ["--ref", "-x"], ["--ref=--upload-pack=x"], ["--ref=a:b"], ["--ci-run", "-1"], ["--model", "big-pickle"]):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit):
                self.run_it(*arguments, "x")

    def test_exit_codes(self):
        def code(*arguments):
            return subprocess.run([str(SCRIPT), *arguments], capture_output=True, env={"PATH": "/usr/bin:/bin", "HOME": str(self.home)}).returncode
        self.assertEqual([0, 2, 75], [code("--help"), code("--repo", "me/x", " "), code("--repo", "me/x", "x")])


if __name__ == "__main__":
    unittest.main()
