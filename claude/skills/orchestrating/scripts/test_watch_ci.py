import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import watch_ci

SHA, NEXT = "a" * 40, "b" * 40
NOT_ACQUIRED = "The job was not acquired by Runner of type hosted even after multiple attempts"
CAPACITY = "Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times."

# Answers from world.json: one frame per GraphQL poll, the last one again and again. Logs each call with the test's time.
GH = """#!%s
import json, os, re, sys
from pathlib import Path
home, args = Path(os.environ["FAKE_HOME"]), sys.argv[1:]
with open(home / "calls", "a") as f:
    f.write(json.dumps([float(os.environ["FAKE_NOW"]), args]) + "\\n")
world = json.loads((home / "world.json").read_text())
print("a hint nobody asked for", file=sys.stderr)
if args[:2] == ["api", "graphql"]:
    n = sum('"graphql"' in line for line in open(home / "calls"))
    answer = world["frames"][min(n, len(world["frames"])) - 1]
elif args[0] == "api":
    answer = world["rest"].get(args[1], {"exit": 1, "stderr": "gh: Not Found (HTTP 404)"})
else:
    answer = world["rerun"]
if isinstance(answer, dict) and "exit" in answer:
    print(answer["stderr"], file=sys.stderr)
    print(answer.get("stdout", ""))
    sys.exit(answer["exit"])
print(answer if isinstance(answer, str) else json.dumps(answer))
""" % sys.executable


class Clock:
    def __init__(self):
        self.now = 0
        self.sleep(0)

    def sleep(self, seconds):
        self.now += seconds
        os.environ["FAKE_NOW"] = str(self.now)

    def monotonic(self):
        return self.now

    def strftime(self, _):
        return "12:00"


def job(name, conclusion="SUCCESS", ident=1):
    """`conclusion` None: still running."""
    return {"databaseId": ident, "name": name, "status": "COMPLETED" if conclusion else "IN_PROGRESS",
            "conclusion": conclusion, "detailsUrl": f"https://ci.example/{ident}"}


def suite(*jobs, name="Main", run=7, conclusion="SUCCESS", more=False):
    """`conclusion` None: still running; `run` None: another app's checks."""
    return {"status": "COMPLETED" if conclusion else "IN_PROGRESS", "conclusion": conclusion,
            "workflowRun": run and {"databaseId": run, "workflow": {"name": name}},
            "checkRuns": {"pageInfo": {"hasNextPage": more}, "nodes": list(jobs)}}


IDLE_APP = {"status": "QUEUED", "conclusion": None, "workflowRun": None,
            "checkRuns": {"pageInfo": {"hasNextPage": False}, "nodes": []}}


def frame(*suites, head=None):
    found = {"object": {"checkSuites": {"pageInfo": {"hasNextPage": False}, "nodes": [IDLE_APP, *suites]}}}
    if head:
        found["pullRequest"] = {"headRefOid": head, "mergeStateStatus": "CLEAN"}
    return {"data": {"repository": found}}


def detail(name, ident, conclusion="failure", runner="GitHub Actions 1", created="2026-01-01T10:00:00Z",
           completed="2026-01-01T10:15:00Z"):
    return {"id": ident, "name": name, "conclusion": conclusion, "runner_name": runner,
            "steps": [{"name": "Set up job"}] if runner else [], "created_at": created, "completed_at": completed}


GREEN = frame(suite(job("linux")))
MACOS = detail("macos", 11, "cancelled", runner="")
SUM = detail("sum", 12, created="2026-01-01T10:15:01Z", completed="2026-01-01T10:15:09Z")
LOST = suite(job("linux"), job("macos", "CANCELLED", 11), job("sum", "FAILURE", 12), conclusion="FAILURE")


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / "gh").write_text(GH)
        (self.home / "gh").chmod(0o755)
        self.rest = {f"repos/o/r/commits/{SHA}": {"sha": SHA}, "repos/o/r/pulls/5": {"head": {"sha": SHA}},
                     "repos/o/r/actions/runs/7": {"head_sha": SHA}}
        self.rerun = ""

    def jobs(self, *details, run=7, **annotations):
        """`annotations`: messages by job id, as j11=[...]."""
        self.rest[f"repos/o/r/actions/runs/{run}/jobs?per_page=100"] = {"jobs": list(details)}
        for ident, messages in annotations.items():
            self.rest[f"repos/o/r/check-runs/{ident[1:]}/annotations"] = [{"message": m} for m in messages]

    def watch(self, *frames, args=("--commit", SHA)):
        (self.home / "calls").unlink(missing_ok=True)
        (self.home / "world.json").write_text(json.dumps({"frames": frames, "rest": self.rest, "rerun": self.rerun}))
        out = io.StringIO()
        env = {"PATH": str(self.home), "FAKE_HOME": str(self.home)}
        with mock.patch.dict(os.environ, env), mock.patch.object(watch_ci, "time", Clock()) as clock, \
                contextlib.redirect_stdout(out):
            self.code = watch_ci.main(["--repo", "o/r", *args])
            self.took = clock.now
        self.calls = [json.loads(line) for line in (self.home / "calls").read_text().splitlines()]
        self.reruns = [c for _, c in self.calls if c[:2] == ["run", "rerun"]]
        return out.getvalue()

    def assert_ends(self, word, *frames, **more):
        out = self.watch(*frames, **more)
        self.assertEqual(out.splitlines()[-1 if word == "GREEN" else 0].split(":")[0], word, out)
        self.assertEqual(self.code, 0 if word == "GREEN" else 1)
        if word != "GREEN":
            self.assertNotIn("GREEN", out)
        return out


class Green(Case):
    def test_every_way_to_name_it(self):
        for args, first in ((("--commit", SHA), GREEN), (("--run", "7"), GREEN),
                            (("--pr", "5"), frame(suite(job("linux")), head=SHA))):
            with self.subTest(args=args):
                self.assertIn(SHA, self.assert_ends("GREEN", first, args=args))
        self.assertIn("merge state CLEAN", self.assert_ends("GREEN", frame(suite(job("linux")), head=SHA), args=("--pr", "5")))

    def test_waits_for_all_workflows(self):
        out = self.assert_ends("GREEN", frame(suite(job("linux")), suite(job("scan", None), name="Scan", run=8, conclusion=None)),
                               frame(suite(job("linux")), suite(job("scan"), name="Scan", run=8)))
        self.assertIn("Main, Scan", out)

    def test_a_workflow_that_starts_later_counts(self):
        self.jobs(detail("scan", 21), run=8)
        late = suite(job("scan", "FAILURE", 21), name="Scan", run=8, conclusion="FAILURE")
        self.assert_ends("RED", GREEN, frame(suite(job("linux")), late))

    def test_skipped_and_neutral_are_fine(self):
        self.assert_ends("GREEN", frame(suite(job("a", "SKIPPED"), job("b", "NEUTRAL")), suite(run=8, conclusion="SKIPPED")))


class NotGreen(Case):
    def test_no_run_at_all(self):
        for frames in ([frame()], [frame(suite(job("app"), run=None))]):
            with self.subTest(frames=frames):
                self.assert_ends("NO RUN", *frames)
                self.assertLess(self.took, 15 * 60)

    def test_unexpected_answers(self):
        odd_job, odd_run = job("x"), suite(job("x"))
        odd_job["conclusion"] = odd_run["conclusion"] = None  # completed, but without a result
        for odd in ("", "null", "[]", "{}", {"data": {"repository": {"object": None}}},
                    frame(suite(job("x"), more=True)), frame(odd_run), frame(suite(odd_job))):
            with self.subTest(odd=odd):
                out = self.watch(odd, args=("--commit", SHA, "--deadline", "20"))
                self.assertRegex(out, "^(POLLS FAIL|TIME IS UP):")
                self.assertEqual(self.code, 1)

    def test_unknown_conclusion_is_red(self):
        self.jobs(detail("x", 1, "stale"), j1=[])
        self.assert_ends("RED", frame(suite(job("x", "STALE"), conclusion="STALE")))

    def test_run_that_failed_without_a_job(self):
        out = self.assert_ends("RED", frame(suite(conclusion="STARTUP_FAILURE")))
        self.assertIn("startup_failure", out)
        self.assertIn("gh run view 7 --repo o/r", out)

    def test_it_does_not_wait_for_the_others(self):
        self.assert_ends("RED", frame(suite(conclusion="STARTUP_FAILURE"), suite(job("scan", None), run=8, conclusion=None)))


class Red(Case):
    def test_first_failed_job_ends_it(self):
        self.jobs(detail("windows", 11))
        going = suite(job("windows", "FAILURE", 11), job("macos", None, 12), conclusion=None)
        out = self.assert_ends("RED", frame(suite(job("windows", None, 11), conclusion=None)), frame(going))
        self.assertIn("windows (Main, run 7)", out)
        self.assertIn("still going: macos", out)
        self.assertLess(self.took, 120)

    def test_log_command_depends_on_the_run_having_ended(self):
        self.jobs(detail("windows", 11))
        ended = self.watch(frame(suite(job("windows", "FAILURE", 11), conclusion="FAILURE")))
        self.assertIn("gh run view --repo o/r --job 11 --log\n", ended)
        # gh refuses a log while other jobs of the run are going
        going = self.watch(frame(suite(job("windows", "FAILURE", 11), job("macos", None, 12), conclusion=None)))
        self.assertIn("gh api --allow-escape-sequences repos/o/r/actions/jobs/11/logs\n", going)

    def test_cancelled_job_with_its_cause(self):
        for runner in ("GitHub Actions 1", ""):
            with self.subTest(runner=runner):
                self.jobs(detail("scan", 11, "cancelled", runner), j11=["exceeded the maximum execution time of 30m0s"])
                out = self.assert_ends("RED", frame(suite(job("scan", "CANCELLED", 11), conclusion="CANCELLED")),
                                       args=("--commit", SHA, "--rerun", "2"))
                self.assertIn("maximum execution time", out)
                self.assertEqual("--log" in out, bool(runner))
                self.assertEqual(self.reruns, [])

    def test_another_app_s_check(self):
        out = self.assert_ends("RED", frame(suite(job("linux")), suite(job("gate", "FAILURE", 31), run=None, conclusion="FAILURE")))
        self.assertIn("https://ci.example/31", out)


class Ends(Case):
    def test_deadline(self):
        out = self.assert_ends("TIME IS UP", frame(suite(job("macos", None), conclusion=None)),
                               args=("--commit", SHA, "--deadline", "5"))
        self.assertIn("macos", out)
        self.assertEqual(self.took, 300)

    def test_polls_that_fail_in_a_row(self):
        broken = {"exit": 1, "stderr": "gh: HTTP 502", "stdout": json.dumps(GREEN)}
        self.assertIn("HTTP 502", self.assert_ends("POLLS FAIL", broken))
        self.assert_ends("GREEN", *[broken] * 4, GREEN, *[broken] * 4, GREEN)

    def test_red_job_is_named_though_its_cause_is_unknown(self):
        self.assertIn("seen red: macos", self.assert_ends("POLLS FAIL", frame(LOST)))

    def test_unknown_commit(self):
        self.assertIn("404", self.assert_ends("POLLS FAIL", GREEN, args=("--commit", NEXT)))

    def test_head_moved(self):
        cancelled = suite(job("macos", "CANCELLED", 11), conclusion="CANCELLED")
        out = self.assert_ends("HEAD MOVED", frame(suite(job("macos", None), conclusion=None), head=SHA),
                               frame(cancelled, head=NEXT), args=("--pr", "5"))
        self.assertIn(NEXT, out)

    def test_rate_limit(self):
        for text in ("gh: API rate limit exceeded for user ID 1. (HTTP 403)", "gh: Too Many Requests (HTTP 429)",
                     "gh: You have exceeded a secondary rate limit"):
            with self.subTest(text=text):
                self.assert_ends("RATE LIMIT", GREEN, {"exit": 1, "stderr": text})
                self.assertEqual(len(self.calls), 3)

    def test_polls_gently(self):
        self.jobs(MACOS, SUM, j11=[NOT_ACQUIRED])
        self.watch(*[frame(suite(job("macos", None), conclusion=None))] * 5, frame(LOST))
        times = [t for t, _ in self.calls]
        self.assertGreaterEqual(min(b - a for a, b in zip(times, times[1:])), 10)
        polls = [t for t, c in self.calls if "graphql" in c]
        self.assertGreaterEqual(min(b - a for a, b in zip(polls, polls[1:])), 50)


class NoRunner(Case):
    again = ("--commit", SHA, "--rerun", "2")

    def setUp(self):
        super().setUp()
        self.jobs(MACOS, SUM, j11=[NOT_ACQUIRED, CAPACITY])

    def test_told_apart_and_left_alone(self):
        out = self.assert_ends("NO RUNNER", frame(LOST))
        self.assertIn("macos (Main, run 7)", out)
        self.assertIn("gh run rerun 7 --repo o/r --failed", out)
        self.assertRegex(out, "failed only after that: sum")
        self.assertEqual(self.reruns, [])

    def test_a_real_failure_beside_it_is_red(self):
        for real in (detail("linux", 13), detail("linux", 13, runner="GitHub Actions 2", completed="2026-01-01T10:20:00Z")):
            with self.subTest(real=real):
                self.jobs(MACOS, SUM, real, j11=[NOT_ACQUIRED])
                out = self.assert_ends("RED", frame(suite(job("macos", "CANCELLED", 11), job("sum", "FAILURE", 12),
                                                          job("linux", "FAILURE", 13), conclusion="FAILURE")), args=self.again)
                self.assertIn("linux", out.splitlines()[0])
                self.assertIn("never got a runner: macos", out)
                self.assertEqual(self.reruns, [])

    def test_a_real_failure_in_another_workflow_is_red(self):
        self.jobs(detail("scan", 41), run=8)
        out = self.assert_ends("RED", frame(LOST, suite(job("scan", "FAILURE", 41), name="Scan", run=8, conclusion="FAILURE")),
                               args=self.again)
        self.assertIn("scan", out.splitlines()[0])
        self.assertEqual(self.reruns, [])

    def test_notice_of_scarce_runners_is_no_evidence(self):
        self.jobs(MACOS, j11=[CAPACITY])
        self.assert_ends("RED", frame(suite(job("macos", "CANCELLED", 11), conclusion="CANCELLED")), args=self.again)

    def test_rerun_waits_for_the_run_s_end(self):
        going = suite(job("macos", "CANCELLED", 11), job("linux", None, 13), conclusion=None)
        queued = suite(job("macos", None, 21), job("linux", ident=13), conclusion=None)
        # after a rerun GitHub may show the old state once more
        out = self.assert_ends("GREEN", frame(going), frame(going), frame(LOST), frame(LOST), frame(queued), GREEN,
                               args=self.again)
        self.assertEqual(self.reruns, [["run", "rerun", "7", "--repo", "o/r", "--failed"]])
        polls = [("graphql" in c, c[:2] == ["run", "rerun"]) for _, c in self.calls]
        self.assertEqual(sum(poll for poll, _ in polls[:polls.index((False, True))]), 3)
        self.assertIn("rerun 1 of 2", out)

    def test_reruns_are_bounded(self):
        second, third = (suite(job("macos", "CANCELLED", n), conclusion="CANCELLED") for n in (21, 31))
        self.jobs(MACOS, SUM, detail("macos", 21, "cancelled", ""), detail("macos", 31, "cancelled", ""),
                  j11=[NOT_ACQUIRED], j21=[NOT_ACQUIRED], j31=[NOT_ACQUIRED])
        out = self.watch(frame(LOST), frame(second), frame(third), args=self.again)
        self.assertIn("NO RUNNER: ", out)
        self.assertIn("after 2 reruns", out)
        self.assertEqual(len(self.reruns), 2)
        self.assertEqual(self.code, 1)

    def test_real_failure_after_a_rerun(self):
        self.jobs(MACOS, SUM, detail("macos", 21), j11=[NOT_ACQUIRED])
        out = self.watch(frame(LOST), frame(suite(job("macos", "FAILURE", 21), conclusion="FAILURE")), args=self.again)
        self.assertIn("RED: macos", out)
        self.assertEqual(len(self.reruns), 1)

    def test_refused_rerun(self):
        self.rerun = {"exit": 1, "stderr": "run 7 cannot be rerun"}
        out = self.assert_ends("RERUN REFUSED", frame(LOST), args=self.again)
        self.assertIn("cannot be rerun", out)


if __name__ == "__main__":
    unittest.main()
