#!/usr/bin/env python3
"""Watch all workflows, checks and statuses of one commit, given as a commit, a PR (its head now) or a run (its commit). Ends at the first failed or cancelled job that is not --known, once all are green, when the PR's head moves on, when no run starts, at a rate limit, on failing polls or at the deadline. The first word says which, and what to do follows; only GREEN exits 0. Run it in the background."""
import argparse
import json
import re
import shlex
import subprocess
import sys
import time

POLL, PACE = 60, 10  # seconds between polls, and at least between any two requests
NO_RUN = 10 * 60  # seconds in which a first run must have started
GOOD = {"SUCCESS", "SKIPPED", "NEUTRAL"}
LOST, AFTER = "never got a runner", "perhaps only because of that"  # what a red job may be besides a failure of its own
# Two nested connections, no third (steps, annotations): that costs 100 points of the hour's 5,000 instead of 1.
QUERY = """query($owner: String!, $name: String!, $sha: GitObjectID!) { repository(owner: $owner, name: $name) { %s
  object(oid: $sha) { ... on Commit { status { contexts { context state description targetUrl } } checkSuites(first: 50) { pageInfo { hasNextPage } nodes { status conclusion
    workflowRun { databaseId workflow { name } }
    checkRuns(first: 100, filterBy: {checkType: LATEST}) { pageInfo { hasNextPage }
      nodes { id databaseId name status conclusion detailsUrl } } } } } } } }"""
CAUSES = """query { nodes(ids: %s) { ... on CheckRun { databaseId steps(first: 100) { nodes { conclusion } }
  annotations(first: 10) { nodes { annotationLevel message } } } } }"""


class RateLimit(Exception):
    pass


class Refused(Exception):
    pass


FAILED = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, Refused, subprocess.TimeoutExpired)


def names(jobs):
    listed = [j["name"] for j in jobs]
    return ", ".join(listed[:8]) + (f" and {len(listed) - 8} more" if len(listed) > 8 else "")


class Watch:
    def __init__(self, repo, sha=None, pr=None, run=None, rerun=0, known=()):
        self.repo, self.pr, self.rerun, self.known = repo, pr, rerun, known
        self.source = f"pulls/{pr}" if pr else f"actions/runs/{run}" if run else f"commits/{sha}"
        self.sha, self.state, self.asked = None, None, None
        self.calm = 0  # polls in a row with nothing left to wait for
        self.runs, self.going, self.bad, self.odd = [], [], [], set()  # as of the last poll
        self.passed, self.spared, self.unmatched = [], {}, ()  # likewise, of what is known; spared by run
        self.facts = {}  # of each red job, by its id: kind, cause, whether it had steps and one of them failed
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
        return self.judge(pages[0]["nodes"] + self.statuses(found["object"].get("status")))

    def statuses(self, status):
        """Commit statuses, the older kind of check, as a suite of their own."""
        jobs = []
        for c in (status or {}).get("contexts") or []:
            name, ident = c["context"], f"status {c['context']}"
            # some stay pending for ever: --known passes over those too
            pending = c["state"] in ("PENDING", "EXPECTED") and name not in self.known
            jobs.append({"id": None, "databaseId": ident, "name": name, "status": "IN_PROGRESS" if pending else "COMPLETED",
                         "conclusion": None if pending else c["state"], "detailsUrl": c["targetUrl"]})
            self.facts[ident] = {"kind": None, "cause": c["description"] or "", "steps": False, "failed": False}
        return [{"status": "QUEUED", "conclusion": None, "workflowRun": None, "name": "commit status", "checkRuns": {"nodes": jobs}}] if jobs else []

    def judge(self, suites):
        self.runs, self.going, self.passed, self.spared, bad, odd, count, seen = [], [], [], {}, [], {}, 0, set()
        for s in suites:
            run, jobs = s["workflowRun"], s["checkRuns"]["nodes"]
            ident, name = (run["databaseId"], run["workflow"]["name"]) if run else (None, s.get("name", "another app"))
            where = f"{name}, run {ident}" if run else name
            ended = s["status"] == "COMPLETED" and s["conclusion"]
            for j in jobs:
                j.update(run=ident, ended=ended, where=where)
            red = [j for j in jobs if j["status"] == "COMPLETED" and j["conclusion"] and j["conclusion"] not in GOOD]
            going = [j for j in jobs if j["status"] != "COMPLETED" or not j["conclusion"]]
            seen |= {j["name"] for j in jobs} | ({name} if run else set())
            if run and name in self.known and not (ended and s["conclusion"] in GOOD and not red and not going):
                self.passed.append(where)
                continue
            known = [j for j in red if j["name"] in self.known]
            red = [j for j in red if j not in known]
            self.passed += [f"{j['name']} ({where})" for j in known]
            self.spared[ident] = known
            if any(j["databaseId"] in self.before.get(ident, ()) for j in red):  # the rerun doesn't show yet
                red, going = [], red
            elif run and not ended and not going:  # an app's suite is mostly queued for ever, without a check
                going = [{"name": name}]
            elif ended and s["conclusion"] not in GOOD and not (red or known or going):
                look = (f"gh run view {ident} --repo {self.repo}" if run else
                        f"gh api repos/{self.repo}/commits/{self.sha}/check-suites")
                odd[f"{where}: {s['conclusion'].lower()} without a failed job\n       look: {look}"] = run and name
            self.runs += [name] if run else []
            self.going += going
            bad += red
            count += len(jobs) - len(known)
        self.bad, self.unmatched = bad, [k for k in self.known if k not in seen]
        self.explain(bad)
        real = [j for j in bad if self.kind(j) not in (LOST, AFTER)]
        if real:
            return self.red(real)
        for ident in {j["run"]: 0 for j in bad}:
            if any(j["databaseId"] in self.before.get(ident, ()) for j in bad):  # rerun by somebody else
                self.going += [j for j in bad if j["run"] == ident]
                continue
            line = self.no_runner(ident, [j for j in bad if j["run"] == ident])
            if line:
                return line
        twice = [line for line in odd if line in self.odd]  # a run's end can show before its jobs'
        self.odd = set(odd)
        if twice:
            return "RED: " + "\n     ".join(twice) + self.way_past(n for n in odd.values() if n)
        self.calm = 0 if self.going or bad or odd or not self.runs else self.calm + 1
        if self.calm < 2:  # a workflow may start late
            return None
        state = f"; merge state {self.state}" if self.pr else ""
        where = f"{count} jobs on {self.sha} in {', '.join(sorted(set(self.runs)))}{state}"
        return f"KNOWN RED: something was passed over, else green: {where}" if self.passed else f"GREEN: {where}"

    def kind(self, j):
        return self.facts.get(j["databaseId"], {}).get("kind")

    def explain(self, bad):
        """Fills in the facts of red jobs, one request for all; one more per run where some got no runner and others are red."""
        new = [j for j in bad if j["databaseId"] not in self.facts][:100]
        if not new:
            return
        query, facts, runs = CAUSES % json.dumps([j["id"] for j in new]), {}, {}
        for found in json.loads(self.gh("api", "graphql", "-f", "query=" + query))["data"]["nodes"]:
            steps = [x["conclusion"] for x in (found["steps"] or {}).get("nodes") or []]
            # notices, as of scarce runners, stand on green jobs too
            said = [a["message"] for a in found["annotations"]["nodes"] if a["annotationLevel"] == "FAILURE"]
            cause = " ".join(" | ".join(said).split())
            facts[found["databaseId"]] = {"kind": LOST if not steps and "not acquired by Runner" in cause else None,
                                          "cause": cause if len(cause) <= 200 else cause[:199] + "…",
                                          "steps": bool(steps), "failed": "FAILURE" in steps}
        for j in bad:
            runs.setdefault(j["run"], []).append((j["databaseId"], facts.get(j["databaseId"]) or self.facts[j["databaseId"]]))
        for run, jobs in runs.items():
            lost, others = ([(i, f) for i, f in jobs if (f["kind"] == LOST) == want] for want in (True, False))
            if lost and any(i in facts for i, _ in others):
                times, first = self.times(run), lost[0][0]
                if first not in times:  # somebody else may have rerun it since: only the newest attempt is listed
                    whole, times = len(times) < 100, self.times(run, "filter=all&")
                    if whole and first in times:
                        self.before.setdefault(run, set()).update(i for i, _ in jobs)
                for i, f in others:
                    # `needs` creates a job only once those before it have ended, but GitHub tells no job's `needs`;
                    # a copy from an earlier attempt is created after its own start, which says nothing
                    if i in times and any(times[x]["completed_at"] <= times[i]["created_at"] <= times[i]["started_at"]
                                          for x, _ in lost if x in times):
                        f["kind"] = AFTER
        self.facts.update(facts)

    def times(self, run, which=""):
        return {d["id"]: d for d in self.rest(f"actions/runs/{run}/jobs?{which}per_page=100")["jobs"]}

    def no_runner(self, run, bad):
        """Reruns if asked to, else the line to end with."""
        lost, after = ([j for j in bad if self.kind(j) == k] for k in (LOST, AFTER))
        ended, count = bad[0]["ended"], self.reruns.get(run, 0)
        # --failed takes every failed job of the run, --job one and those that need it
        known = self.spared.get(run)
        alone = known and len(lost) == 1
        which = ["--job", str(lost[0]["databaseId"])] if alone else [str(run)]
        command = ["run", "rerun", *which, "--repo", self.repo, *([] if alone else ["--failed"])]
        also = f"; {names(after)} failed later, {AFTER}" if after else ""
        if count < self.rerun and (alone or not known):
            if ended:  # GitHub refuses it before
                self.reruns[run] = count + 1
                self.before.setdefault(run, set()).update(j["databaseId"] for j in bad)
                try:
                    self.gh(*command)
                except Refused as e:
                    return f"RERUN REFUSED: run {run}, where {names(lost)} got no runner{also}: {e}"
                print(f"{time.strftime('%H:%M')} {names(lost)} got no runner, run {run}: rerun {count + 1} of {self.rerun}{also}",
                      flush=True)
            return None
        lines = [f"NO RUNNER: {names(lost)} ({lost[0]['where']}) never started"
                 + (f", after {count} reruns" if count else "") + ": GitHub's shortage, not the code"]
        for j in after[:5]:
            lines += [f"failed later, {AFTER}: {j['name']}", *self.log(j, "failed")]
        lines += [f"still going: {names(self.going)}"] if self.going else []
        lines.append(f"{'now' if ended else 'once the run has ended'}: gh {' '.join(command)}"
                     + (f" (would rerun {names(known)} too)" if known and not alone else ""))
        return "\n     ".join(lines) + self.way_past(j["name"] for j in lost + after)

    def log(self, j, sign="steps"):
        if not self.facts.get(j["databaseId"], {}).get(sign):
            return []
        # `gh run view --log` refuses until the whole run has ended
        return [f"  log: gh run view --repo {self.repo} --job {j['databaseId']} --log" if j["ended"] else
                f"  log: gh api --allow-escape-sequences repos/{self.repo}/actions/jobs/{j['databaseId']}/logs"]

    def way_past(self, found):
        known = [k for k in self.known if k not in self.unmatched]
        flags = " ".join(f"--known {shlex.quote(n)}" for n in dict.fromkeys([*known, *found]))
        return f"\n     to go on past it: add {flags}" if flags else ""

    def red(self, bad):
        lines = []
        for j in bad[:5]:
            cause = self.facts.get(j["databaseId"], {}).get("cause")
            lines.append(f"{j['name']} ({j['where']}): {j['conclusion'].lower()}{', ' + cause if cause else ''}")
            lines += self.log(j) or [f"  no log: {j['detailsUrl']}"]
        if len(bad) > 5:
            lines.append(f"and {len(bad) - 5} more: {names(bad[5:])}")
        lost = [j for j in self.bad if self.kind(j) == LOST]
        if lost:
            lines.append(f"{LOST}: {names(lost)}")
        if self.going:
            lines.append(f"still going: {names(self.going)}")
        return "RED: " + "\n     ".join([*lines, f"commit {self.sha}"]) + self.way_past(j["name"] for j in bad)

    def notes(self):
        """What --known did, for the end of any line."""
        out = f"\n     passed over: {', '.join(self.passed)}" if self.passed else ""
        return out + "".join(f"\n     --known {shlex.quote(k)} matched no job or workflow, a typo?" for k in self.unmatched)


def follow(watch, deadline):
    start, failed, why = time.monotonic(), 0, ""
    def doubt():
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
            return f"RATE LIMIT: {e}\n     {doubt()}; start again after the reset"
        except FAILED as e:
            failed, watch.calm, why = failed + 1, 0, f"{type(e).__name__}: {e}"
            if failed >= 5:
                return f"POLLS FAIL: {failed} in a row, the last with {why}\n     {doubt()}"
        gone = time.monotonic() - start
        if not failed and not watch.runs and gone >= NO_RUN:
            return (f"NO RUN: no workflow{' but a known one' if watch.passed else ''} has started for {watch.sha} in {gone / 60:.0f} min"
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
    p.add_argument("--known", action="append", default=[], metavar="NAME", help="a red job to pass over, or a workflow to leave out; exact, repeatable")
    p.add_argument("--deadline", type=float, default=120, help="minutes to wait at most")
    a = p.parse_args(argv)
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", a.repo):
        p.error("--repo is owner/name")
    if a.commit and not re.fullmatch("[0-9a-f]{7,40}", a.commit):
        p.error("--commit is a SHA: a branch would move on unseen")
    watch = Watch(a.repo, a.commit, a.pr, a.run, a.rerun, a.known)
    line = follow(watch, a.deadline * 60)
    print(line + watch.notes(), flush=True)
    return 0 if line.startswith("GREEN") else 1


if __name__ == "__main__":
    sys.exit(main())
