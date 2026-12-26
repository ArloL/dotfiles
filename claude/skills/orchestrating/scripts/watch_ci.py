#!/usr/bin/env python3
"""Watch all workflows and checks of one commit, given as a commit, a PR (its head now) or a run (its commit). Ends at the first failed or cancelled job, once all are green, when the PR's head moves on, when no run starts, at a rate limit, on failing polls or at the deadline. The first word says which, and what to do follows; only GREEN exits 0. Run it in the background."""
import argparse
import json
import re
import subprocess
import sys
import time

POLL, PACE = 60, 10  # seconds between polls, and at least between any two requests
NO_RUN = 10 * 60  # seconds in which a first run must have started
GOOD = {"SUCCESS", "SKIPPED", "NEUTRAL"}
LOST, AFTER, QUEUED = "never got a runner", "failed for want of that job", "ended before it had a runner"  # causes
# Two nested connections, no third (steps, annotations): that costs 100 points of the hour's 5,000 instead of 1.
QUERY = """query($owner: String!, $name: String!, $sha: GitObjectID!) { repository(owner: $owner, name: $name) { %s
  object(oid: $sha) { ... on Commit { checkSuites(first: 50) { pageInfo { hasNextPage } nodes { status conclusion
    workflowRun { databaseId workflow { name } }
    checkRuns(first: 100, filterBy: {checkType: LATEST}) { pageInfo { hasNextPage }
      nodes { databaseId name status conclusion detailsUrl } } } } } } } }"""


class RateLimit(Exception):
    pass


class Refused(Exception):
    pass


FAILED = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, Refused, subprocess.TimeoutExpired)


def names(jobs):
    listed = [j["name"] for j in jobs]
    return ", ".join(listed[:8]) + (f" and {len(listed) - 8} more" if len(listed) > 8 else "")


class Watch:
    def __init__(self, repo, sha=None, pr=None, run=None, rerun=0):
        self.repo, self.pr, self.rerun = repo, pr, rerun
        self.source = f"pulls/{pr}" if pr else f"actions/runs/{run}" if run else f"commits/{sha}"
        self.sha, self.state, self.asked = None, None, None
        self.calm = 0  # polls in a row with nothing left to wait for
        self.runs, self.going, self.bad, self.odd = [], [], [], {}  # as of the last poll
        self.causes = {}  # why a job is red, by its id
        self.reruns, self.before = {}, {}  # by run: how many, and the red jobs from before them

    def gh(self, *args):
        if self.asked is not None:
            time.sleep(max(0, self.asked + PACE - time.monotonic()))
        self.asked = time.monotonic()
        done = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)
        if done.returncode:
            said = " ".join(done.stderr.split())[:300] or f"gh exit {done.returncode}"
            raise (RateLimit if re.search("rate limit|HTTP 429", said, re.I) else Refused)(said)
        return done.stdout

    def rest(self, path):
        return json.loads(self.gh("api", f"repos/{self.repo}/{path}"))

    def poll(self):
        """The line to end with, or None to go on."""
        if not self.sha:
            found = self.rest(self.source)
            self.sha = found["head"]["sha"] if self.pr else found.get("head_sha") or found["sha"]
        owner, name = self.repo.split("/")
        pull = f"pullRequest(number: {self.pr}) {{ headRefOid mergeStateStatus }}" if self.pr else ""
        found = json.loads(self.gh("api", "graphql", "-f", f"owner={owner}", "-f", f"name={name}", "-f",
                                   f"sha={self.sha}", "-f", "query=" + QUERY % pull))["data"]["repository"]
        if self.pr:
            head, self.state = found["pullRequest"]["headRefOid"], found["pullRequest"]["mergeStateStatus"]
            if head != self.sha:
                return f"HEAD MOVED: #{self.pr} is at {head} now, no longer at {self.sha}. Start again for the new head"
        pages = [found["object"]["checkSuites"]]
        pages += [s["checkRuns"] for s in pages[0]["nodes"]]
        if any(p["pageInfo"]["hasNextPage"] for p in pages):
            raise ValueError("more than 50 workflows or 100 jobs in one, not all seen")
        return self.judge(pages[0]["nodes"])

    def judge(self, suites):
        self.runs, self.going, bad, odd, count = [], [], [], {}, 0
        for s in suites:
            run, jobs = s["workflowRun"], s["checkRuns"]["nodes"]
            ident, name = (run["databaseId"], run["workflow"]["name"]) if run else (None, "another app")
            # every installed app has a suite, mostly queued for ever and without a check
            ended = not run or s["status"] == "COMPLETED" and s["conclusion"]
            for j in jobs:
                j.update(run=ident, ended=ended, where=f"{name}, run {ident}" if run else name)
            red = [j for j in jobs if j["status"] == "COMPLETED" and j["conclusion"] and j["conclusion"] not in GOOD]
            going = [j for j in jobs if j["status"] != "COMPLETED" or not j["conclusion"]]
            if any(j["databaseId"] in self.before.get(ident, ()) for j in red):  # the rerun doesn't show yet
                red, going = [], red
            elif not ended and not going:
                going = [{"name": name}]
            elif run and ended and s["conclusion"] not in GOOD and not red and not going:
                odd[ident] = (f"RED: {name}, {s['conclusion'].lower()} without a failed job\n"
                              f"     look: gh run view {ident} --repo {self.repo}")
            self.runs += [name] if run else []
            self.going += going
            bad += red
            count += len(jobs)
        self.bad = bad
        for ident in {j["run"]: 0 for j in bad if j["run"]}:
            self.explain(ident, [j for j in bad if j["run"] == ident])
        real = [j for j in bad if self.causes.get(j["databaseId"]) not in (LOST, AFTER)]
        if real:
            return self.red(real)
        for ident in {j["run"]: 0 for j in bad}:
            line = self.no_runner(ident, [j for j in bad if j["run"] == ident])
            if line:
                return line
        twice = [line for ident, line in odd.items() if ident in self.odd]  # a run's end can show before its jobs'
        self.odd = odd
        if twice:
            return "\n".join(twice)
        self.calm = 0 if self.going or bad or odd or not self.runs else self.calm + 1
        if self.calm < 2:  # a workflow may start late
            return None
        return (f"GREEN: {count} jobs on {self.sha} in {', '.join(sorted(set(self.runs)))}"
                + (f"; merge state {self.state}" if self.pr else ""))

    def explain(self, run, bad):
        """Fills in the causes of a run's red jobs."""
        if all(j["databaseId"] in self.causes for j in bad):
            return
        details = {d["id"]: d for d in self.rest(f"actions/runs/{run}/jobs?per_page=100")["jobs"]}
        found, lost = [details[j["databaseId"]] for j in bad], []
        for d in found:
            if not d["steps"] and not d["runner_name"]:
                cause = self.cause(d["id"])
                if "not acquired by Runner" not in cause:  # cancelled in the queue: real, so the others needn't be asked
                    self.causes[d["id"]] = f"{QUEUED}: {cause}"
                    break
                self.causes[d["id"]] = LOST
                lost.append(d)
        for d in found:
            # `needs` creates a job only once those before it have ended: one that sums them up has no failure of its own
            after = any(d["created_at"] >= x["completed_at"] for x in lost)
            self.causes.setdefault(d["id"], AFTER if after else "")

    def no_runner(self, run, bad):
        """Reruns if asked to, else the line to end with."""
        lost, after = ([j for j in bad if self.causes[j["databaseId"]] == c] for c in (LOST, AFTER))
        ended, count = bad[0]["ended"], self.reruns.get(run, 0)
        if count < self.rerun:
            if ended:  # GitHub refuses it before
                self.reruns[run] = count + 1
                self.before.setdefault(run, set()).update(j["databaseId"] for j in bad)
                try:
                    self.gh("run", "rerun", str(run), "--repo", self.repo, "--failed")
                except Refused as e:
                    return f"RERUN REFUSED: run {run}, where {names(lost)} got no runner: {e}"
                print(f"{time.strftime('%H:%M')} {names(lost)} got no runner, run {run}: rerun {count + 1} of {self.rerun}",
                      flush=True)
            return None
        return (f"NO RUNNER: {names(lost)} ({lost[0]['where']}) never started"
                + (f", after {count} reruns" if count else "") + ": GitHub's shortage, not the code"
                + (f"\n     failed only after that: {names(after)}" if after else "")
                + (f"\n     still going: {names(self.going)}" if self.going else "")
                + f"\n     {'now' if ended else 'once the run has ended'}: gh run rerun {run} --repo {self.repo} --failed")

    def cause(self, job):
        return " | ".join(a["message"].strip() for a in self.rest(f"check-runs/{job}/annotations"))[:300]

    def red(self, bad):
        first, lines = bad[0]["databaseId"], []
        if bad[0]["run"] and bad[0]["conclusion"] != "FAILURE" and not self.causes[first]:
            self.causes[first] = self.cause(first)
        for j in bad[:5]:
            ident, cause = j["databaseId"], self.causes.get(j["databaseId"])
            lines.append(f"{j['name']} ({j['where']}): {j['conclusion'].lower()}{', ' + cause if cause else ''}")
            if not j["run"]:
                lines.append(f"  {j['detailsUrl']}")
            elif not (cause or "").startswith(QUEUED):
                # `gh run view --log` refuses until the whole run has ended
                lines.append(f"  log: gh run view --repo {self.repo} --job {ident} --log" if j["ended"] else
                             f"  log: gh api --allow-escape-sequences repos/{self.repo}/actions/jobs/{ident}/logs")
        if len(bad) > 5:
            lines.append(f"and {len(bad) - 5} more")
        lost = [j for j in self.bad if self.causes.get(j["databaseId"]) == LOST]
        if lost:
            lines.append(f"{LOST}: {names(lost)}")
        if self.going:
            lines.append(f"still going: {names(self.going)}")
        return "RED: " + "\n     ".join([*lines, f"commit {self.sha}"])


def follow(watch, deadline):
    start, failed, why = time.monotonic(), 0, ""
    def known():
        return (f"{watch.sha or watch.source} is not known to be green"
                + (f"; seen red: {names(watch.bad)}" if watch.bad else ""))

    while True:
        polled = time.monotonic()
        try:
            line = watch.poll()
            if line:
                return line
            failed = 0
        except RateLimit as e:
            return f"RATE LIMIT: {e}\n     {known()}; start again after the reset"
        except FAILED as e:
            failed, watch.calm, why = failed + 1, 0, f"{type(e).__name__}: {e}"
            if failed >= 5:
                return f"POLLS FAIL: {failed} in a row, the last with {why}\n     {known()}"
        gone = time.monotonic() - start
        if not failed and not watch.runs and gone >= NO_RUN:
            return (f"NO RUN: no workflow has started for {watch.sha} in {gone / 60:.0f} min"
                    + (f"; merge state {watch.state}, a conflict keeps them from starting" if watch.state == "DIRTY" else ""))
        if gone >= deadline:
            return (f"TIME IS UP: {deadline / 60:.0f} min, {watch.sha or watch.source} is not green; "
                    + (f"the last {failed} polls failed: {why}" if failed else
                       f"still going: {names(watch.going) or 'nothing, but not settled'}"))
        time.sleep(max(0, min(polled + POLL, start + deadline) - time.monotonic()))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", required=True, help="owner/name")
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument("--commit", help="its SHA")
    what.add_argument("--pr", type=int)
    what.add_argument("--run", type=int, help="watches all runs of its commit")
    p.add_argument("--rerun", type=int, default=0, metavar="TIMES", help="rerun each run at most so often where only runners were missing")
    p.add_argument("--deadline", type=float, default=120, help="minutes to wait at most")
    a = p.parse_args(argv)
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", a.repo):
        p.error("--repo is owner/name")
    if a.commit and not re.fullmatch("[0-9a-f]{7,40}", a.commit):
        p.error("--commit is a SHA: a branch would move on unseen")
    line = follow(Watch(a.repo, a.commit, a.pr, a.run, a.rerun), a.deadline * 60)
    print(line, flush=True)
    return 0 if line.startswith("GREEN") else 1


if __name__ == "__main__":
    sys.exit(main())
