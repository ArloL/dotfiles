import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import workstream_ci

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
if args[:2] == ["api", "graphql"] and "nodes(ids:" in args[-1]:
    answer = world["causes"]
    if "exit" not in answer:
        asked = json.loads(re.search(r"ids: (\\[.*?\\])", args[-1])[1])
        answer = {"data": {"nodes": [answer.get(i, {"databaseId": int(i[1:]), "steps": None, "annotations": {"nodes": []}})
                                     for i in asked]}}
elif args[:2] == ["api", "graphql"]:
    n = sum("checkSuites" in line for line in open(home / "calls"))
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
    return {"id": f"C{ident}", "databaseId": ident, "name": name, "status": "COMPLETED" if conclusion else "IN_PROGRESS",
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
           completed="2026-01-01T10:15:00Z", started=None):
    return {"id": ident, "name": name, "conclusion": conclusion, "runner_name": runner,
            "steps": [{"conclusion": "SUCCESS"}, {"conclusion": conclusion.upper()}] if runner else [], "created_at": created,
            "started_at": started or created, "completed_at": completed}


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
        self.rerun, self.causes = "", {}

    def jobs(self, *details, run=7, **annotations):
        """`annotations`: failures by job id, as j11=[...]; each job has the notice of scarce runners as well."""
        self.rest[f"repos/o/r/actions/runs/{run}/jobs?per_page=100"] = {"jobs": list(details)}
        for d in details:
            said = [{"annotationLevel": "FAILURE", "message": m} for m in annotations.get(f"j{d['id']}", [])]
            self.causes[f"C{d['id']}"] = {
                "databaseId": d["id"], "steps": {"nodes": [{"conclusion": s["conclusion"]} for s in d["steps"]]},
                "annotations": {"nodes": [*said, {"annotationLevel": "NOTICE", "message": CAPACITY}]}}

    def watch(self, *frames, args=("--commit", SHA)):
        (self.home / "calls").unlink(missing_ok=True)
        (self.home / "world.json").write_text(json.dumps({"frames": frames, "rest": self.rest, "rerun": self.rerun,
                                                          "causes": self.causes}))
        out = io.StringIO()
        env = {"PATH": str(self.home), "FAKE_HOME": str(self.home)}
        with mock.patch.dict(os.environ, env), mock.patch.object(workstream_ci, "time", Clock()) as clock, \
                contextlib.redirect_stdout(out):
            self.code = workstream_ci.main(["--repo", "o/r", *args])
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

    def test_every_other_conclusion_is_red(self):
        for conclusion in ("TIMED_OUT", "ACTION_REQUIRED", "STALE", "SOMETHING_NEW"):
            with self.subTest(conclusion=conclusion):
                self.assert_ends("RED", frame(suite(job("x", conclusion), conclusion=conclusion)))
                self.assert_ends("RED", frame(suite(job("x"), conclusion=conclusion)))

    def test_too_many_workflows(self):
        many = frame(suite(job("x")))
        many["data"]["repository"]["object"]["checkSuites"]["pageInfo"]["hasNextPage"] = True
        self.assert_ends("POLLS FAIL", many)

    def test_another_app_s_check_is_waited_for(self):
        self.assert_ends("TIME IS UP", frame(suite(job("x")), suite(job("gate", None), run=None, conclusion=None)))

    def test_failed_suite_without_a_run(self):
        out = self.assert_ends("RED", frame(suite(job("x")), suite(run=None, conclusion="FAILURE")))
        self.assertIn(f"gh api repos/o/r/commits/{SHA}/check-suites", out)

    def test_a_run_s_end_may_show_before_its_jobs(self):
        early = frame(suite(job("x"), conclusion="CANCELLED"))
        self.assert_ends("GREEN", GREEN, early, GREEN)
        self.assertEqual(sum("checkSuites" in c[-1] for _, c in self.calls), 4)
        going = frame(suite(job("x", None), conclusion=None))
        self.assert_ends("GREEN", early, going, early, GREEN)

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

    def test_causes_of_all_in_one_request(self):
        self.jobs(detail("a", 11, "cancelled", ""), detail("b", 12, "cancelled", ""), detail("c", 13),
                  j11=["The run was canceled\n\n  by   somebody"], j12=["second"], j13=["third " + "x" * 999])
        out = self.assert_ends("RED", frame(suite(job("a", "CANCELLED", 11), job("b", "CANCELLED", 12),
                                                  job("c", "FAILURE", 13), conclusion="CANCELLED")))
        for said in ("The run was canceled by somebody\n", "second", "third", "--job 13 --log"):
            self.assertIn(said, out)
        self.assertNotIn("--job 11", out)  # no step, no log
        self.assertNotIn("--job 12", out)
        self.assertNotIn("Due to capacity", out)
        self.assertLess(max(map(len, out.splitlines())), 300)
        self.assertEqual(len(self.calls), 3)

    def test_a_check_that_is_no_job_of_its_run(self):
        out = self.assert_ends("RED", frame(suite(job("report", "FAILURE", 51), conclusion="FAILURE")))
        self.assertIn("report", out)
        self.assertIn("https://ci.example/51", out)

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
        self.assertEqual(sum("checkSuites" in c[-1] for _, c in self.calls), 11)

    def test_red_job_is_named_though_its_cause_is_unknown(self):
        self.causes = {"exit": 1, "stderr": "gh: HTTP 502"}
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
        polls = [t for t, c in self.calls if "checkSuites" in c[-1]]
        self.assertGreaterEqual(min(b - a for a, b in zip(polls, polls[1:])), 50)


class Known(Case):
    red = suite(job("bench", "FAILURE", 61), job("phone", None, 62), name="Nightly", run=9, conclusion=None)
    past = ("--commit", SHA, "--known", "bench")

    def setUp(self):
        super().setUp()
        self.jobs(detail("bench", 61), run=9)

    def test_red_shows_the_way_past_it(self):
        out = self.assert_ends("RED", frame(suite(job("linux")), self.red))
        self.assertIn("go on past it: add --known bench\n", out)
        self.jobs(detail("an app", 11))
        out = self.assert_ends("RED", frame(suite(job("an app", "FAILURE", 11), conclusion="FAILURE")))
        self.assertIn("--known 'an app'", out)
        out = self.assert_ends("RED", frame(suite(name="Night build", conclusion="STARTUP_FAILURE")))
        self.assertIn("--known 'Night build'", out)

    def test_job_is_passed_over_and_said(self):
        done = suite(job("bench", "FAILURE", 61), job("phone", ident=62), name="Nightly", run=9, conclusion="FAILURE")
        out = self.assert_ends("KNOWN RED", frame(suite(job("linux", None), conclusion=None), self.red),
                               frame(suite(job("linux")), self.red), frame(suite(job("linux")), done), args=self.past)
        self.assertIn("passed over: bench (Nightly, run 9)", out)
        self.assertEqual(sum("checkSuites" in c[-1] for _, c in self.calls), 4)

    def test_another_red_still_ends_it(self):
        self.jobs(detail("bench", 61), detail("phone", 62), run=9)
        for args in (self.past, ("--commit", SHA, "--known", "Bench"), ("--commit", SHA, "--known", "ben")):
            with self.subTest(args=args):
                out = self.assert_ends("RED", frame(suite(job("linux")), suite(
                    job("bench", "FAILURE", 61), job("phone", "FAILURE", 62), name="Nightly", run=9, conclusion="FAILURE")),
                    args=args)
                self.assertEqual("bench" in out.splitlines()[0], args != self.past)
                self.assertIn("--known phone", out)

    def test_workflow_is_neither_judged_nor_waited_for(self):
        for nightly in (self.red, suite(name="Nightly", run=9, conclusion="STARTUP_FAILURE")):
            with self.subTest(nightly=nightly):
                out = self.assert_ends("KNOWN RED", frame(suite(job("linux")), nightly),
                                       args=("--commit", SHA, "--known", "Nightly"))
                self.assertIn("passed over: Nightly, run 9", out)
                self.assertLess(self.took, 120)

    def test_green_workflow_is_plain_green(self):
        self.assert_ends("GREEN", frame(suite(job("linux")), suite(job("bench", ident=61), name="Nightly", run=9)),
                         args=("--commit", SHA, "--known", "Nightly"))

    def test_workflow_listed_first_does_not_hide_a_later_one(self):
        self.jobs(detail("linux", 11))
        out = self.assert_ends("RED", frame(self.red, suite(job("linux", "FAILURE", 11), conclusion="FAILURE")),
                               args=("--commit", SHA, "--known", "Nightly"))
        self.assertIn("linux", out.splitlines()[0])

    def test_alone_it_says_nothing_of_the_rest(self):
        self.assert_ends("NO RUN", frame(self.red), args=("--commit", SHA, "--known", "Nightly"))

    def test_name_that_matches_nothing(self):
        args = (*self.past, "--known", "becnh")
        for word, *frames in (("GREEN", GREEN), ("KNOWN RED", frame(suite(job("bench", "FAILURE", 61), conclusion="FAILURE"))),
                              ("TIME IS UP", frame(suite(job("linux", None), conclusion=None)))):
            with self.subTest(word=word):
                out = self.watch(*frames, args=args)
                self.assertTrue(out.startswith(word), out)
                self.assertRegex(out, "--known becnh matched no job or workflow")
        self.jobs(detail("linux", 11))
        out = self.assert_ends("RED", frame(suite(job("linux", "FAILURE", 11), conclusion="FAILURE")), args=args)
        self.assertIn("add --known linux\n", out)
        self.assertNotIn("matched", self.watch(frame(suite(job("bench"))), args=self.past))

    def test_never_rerun(self):
        self.jobs(MACOS, detail("bench", 61), detail("desk", 14, "cancelled", ""), j11=[NOT_ACQUIRED], j14=[NOT_ACQUIRED])
        args, bench = (*self.past, "--rerun", "1"), job("bench", "FAILURE", 61)
        lost, desk = job("macos", "CANCELLED", 11), job("desk", "CANCELLED", 14)
        self.assertTrue(self.watch(frame(suite(bench, conclusion="FAILURE")), args=args).startswith("KNOWN RED"))
        self.assertEqual(self.reruns, [])
        out = self.watch(frame(suite(lost, bench, conclusion="FAILURE")),
                         frame(suite(job("macos", ident=21), bench, conclusion="FAILURE")), args=args)
        self.assertEqual(self.reruns, [["run", "rerun", "--job", "11", "--repo", "o/r"]])
        self.assertIn("KNOWN RED", out)
        # one job at a time is all that gh reruns without the other failed ones
        out = self.assert_ends("NO RUNNER", frame(suite(lost, desk, bench, conclusion="FAILURE")), args=args)
        self.assertEqual(self.reruns, [])
        self.assertIn("would rerun bench too", out)

    def test_job_without_a_runner_can_be_known(self):
        self.jobs(MACOS, SUM, j11=[NOT_ACQUIRED])
        self.assertIn("--known macos --known sum", self.assert_ends("NO RUNNER", frame(LOST)))
        self.assert_ends("KNOWN RED", frame(LOST), args=("--commit", SHA, "--known", "macos", "--known", "sum"))


class NoRunner(Case):
    again = ("--commit", SHA, "--rerun", "2")

    def setUp(self):
        super().setUp()
        self.jobs(MACOS, SUM, j11=[NOT_ACQUIRED])

    def test_told_apart_and_left_alone(self):
        out = self.assert_ends("NO RUNNER", frame(LOST))
        self.assertIn("macos (Main, run 7)", out)
        self.assertIn("gh run rerun 7 --repo o/r --failed", out)
        self.assertRegex(out, "perhaps only because of that: sum.*\n +log: gh run view --repo o/r --job 12 --log\n")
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
        self.jobs(MACOS)
        self.assert_ends("RED", frame(suite(job("macos", "CANCELLED", 11), conclusion="CANCELLED")), args=self.again)

    def test_rerun_waits_for_the_run_s_end(self):
        going = suite(job("macos", "CANCELLED", 11), job("linux", None, 13), conclusion=None)
        queued = suite(job("macos", None, 21), job("linux", ident=13), conclusion=None)
        # after a rerun GitHub may show the old state once more
        out = self.assert_ends("GREEN", frame(going), frame(going), frame(LOST), frame(LOST), frame(queued), GREEN,
                               args=self.again)
        self.assertEqual(self.reruns, [["run", "rerun", "7", "--repo", "o/r", "--failed"]])
        polls = [("checkSuites" in c[-1], c[:2] == ["run", "rerun"]) for _, c in self.calls]
        self.assertEqual(sum(poll for poll, _ in polls[:polls.index((False, True))]), 3)
        self.assertIn("rerun 1 of 2", out)
        self.assertRegex(out, "sum.* perhaps only because of that")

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

    def rerun_by_another(self, *first, listed=None):
        """Between two requests of one poll: the jobs listed are the second attempt's, copies of green ones among them."""
        second = [detail("macos", 21, None, "", "2026-01-01T09:57:57Z", None),
                  detail("windows", 22, "success", created="2026-01-01T09:57:57Z", started="2026-01-01T09:32:19Z",
                         completed="2026-01-01T09:42:08Z")]
        first = [detail("macos", 11, "cancelled", "", "2026-01-01T09:32:01Z", "2026-01-01T09:57:23Z"),
                 detail("sum", 12, created="2026-01-01T09:57:23Z", started="2026-01-01T09:57:29Z",
                        completed="2026-01-01T09:57:33Z"), *first]
        self.jobs(*first, j11=[NOT_ACQUIRED])
        self.rest["repos/o/r/actions/runs/7/jobs?per_page=100"] = {"jobs": second if listed is None else listed}
        self.rest["repos/o/r/actions/runs/7/jobs?filter=all&per_page=100"] = {"jobs": first + second}

    def test_rerun_by_another_is_waited_for(self):
        going = suite(job("macos", None, 21), job("linux", ident=23), conclusion=None)
        for listed in (None, []):
            for args in (self.again, ("--commit", SHA)):
                with self.subTest(listed=listed, args=args):
                    self.rerun_by_another(listed=listed)
                    self.assert_ends("GREEN", frame(LOST), frame(LOST), frame(going), GREEN, args=args)
                    self.assertEqual(self.reruns, [])

    def test_real_failure_before_a_rerun_by_another_is_red(self):
        self.rerun_by_another(detail("linux", 13, created="2026-01-01T09:32:01Z", completed="2026-01-01T09:58:00Z"))
        out = self.assert_ends("RED", frame(suite(job("macos", "CANCELLED", 11), job("sum", "FAILURE", 12),
                                                  job("linux", "FAILURE", 13), conclusion="FAILURE")), args=self.again)
        self.assertIn("linux", out.splitlines()[0])
        self.assertNotIn("sum", out.splitlines()[0])

    def test_a_cut_listing_is_no_rerun(self):
        self.rerun_by_another(listed=[detail(f"x{n}", n) for n in range(100, 200)])
        self.assert_ends("NO RUNNER", frame(LOST))

    def test_real_failure_copied_into_a_later_attempt_is_red(self):
        self.jobs(MACOS, detail("linux", 13, created="2026-01-01T10:20:00Z", started="2026-01-01T10:00:09Z",
                                completed="2026-01-01T10:09:00Z"), j11=[NOT_ACQUIRED])
        out = self.assert_ends("RED", frame(suite(job("macos", "CANCELLED", 11), job("linux", "FAILURE", 13),
                                                  conclusion="FAILURE")), args=self.again)
        self.assertIn("linux", out.splitlines()[0])

    def test_refused_rerun(self):
        self.rerun = {"exit": 1, "stderr": "run 7 cannot be rerun"}
        out = self.assert_ends("RERUN REFUSED", frame(LOST), args=self.again)
        self.assertIn("cannot be rerun", out)



class Statuses(Case):
    """Commit statuses, which are no check runs."""
    def frame(self, state):
        found = frame(suite(job("linux")))
        found["data"]["repository"]["object"]["status"] = {"contexts": [
            {"context": "ci/old", "state": state, "description": "2 tests failed", "targetUrl": "https://old.example/1"}]}
        return found

    def ends(self, *states, args=()):
        return self.watch(*map(self.frame, states), args=("--commit", SHA, *args))

    def test_red(self):
        for state in "FAILURE", "ERROR":
            said = self.ends(state)
            self.assertTrue(said.startswith("RED: ci/old (commit status)"), said)
            self.assertIn("2 tests failed", said)
            self.assertIn("https://old.example/1", said)

    def test_pending_is_waited_for(self):
        self.assertTrue(self.ends("PENDING", "PENDING", "PENDING", "SUCCESS").startswith("GREEN: 2 jobs"))
        self.assertGreaterEqual(self.took, 180)
        self.assertTrue(self.ends("PENDING").startswith("TIME IS UP"))

    def test_known(self):
        for state in "FAILURE", "PENDING":
            said = self.ends(state, args=("--known", "ci/old"))
            self.assertTrue(said.startswith("KNOWN RED"), said)


if __name__ == "__main__":
    unittest.main()
