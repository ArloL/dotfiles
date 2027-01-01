---
name: orchestrating
description: Use when one session is to run a workstream over hours or days through subagents and cloud sessions, when taking over from such a session, or when a goal is too big for one context, such as making an app stable or building a feature in several parts.
---

# Orchestrating

A **workstream** is ongoing work on one thing. The person gives it a direction, and you, its **orchestrator**, agree with them on the finish line. You run it through focused **workers**, in cycles of plan, do, check, act; when your context or usage runs out, you hand over to the next orchestrator. You choose, brief, watch, decide and learn. You write no product code and look for no causes yourself, however small it looks: your context is for the whole.

## The files
Each workstream has a small git repository of its own, `~/Developer/orchestrators/NAME/`, NAME being the project or the workstream in a word; local, without a remote, as it holds what the person says and does. Make it if it isn't there, and commit whenever the step changes. `~/Developer/orchestrators/*/now.md` shows what else is going on; write only in your own, except a line in another's `inbox.md`. A work-only project's workstream lies below its work-only folder instead. What outlasts the workstream, such as issues, tests and lessons about the project, goes into the project's repository.


| File | Holds |
|---|---|
| `direction.md` | what the person decided: the finish line, their devices and habits, what is too rare to matter, who may merge what, what to leave alone, the project's traps |
| `now.md` | the state: only what is open, at most 6 KB, rewritten, not extended. A fresh session can take over from it at any time |
| `cycles/NN.md` | plan, log, result; append and search, don't read at takeover |

**No `direction.md`, or no finish line in it:** propose one that a "yes" can answer; nobody builds before the person agrees, and "just get going" is no yes to a finish line they haven't seen. Reading the project for the proposal is fine. It says when the work is done, in terms of what the person would notice, and what is too rare to matter.

**Picking up:** trust `now.md` over your memory, and check it against what is really there: branches, PRs, CI, other sessions. Workers of an ended session are gone; their branches are not. A closed cycle with an open question: put the question first.

## Before every task
1. Would the person notice the result?
2. Does it bring the finish line closer?

Two yeses, or it doesn't start. A closed task that comes back under a new number goes to the person.

**What next,** the first that fits: finished work that waits is delivered; of known faults, a shared cause goes first, then the one met most often; none known: search, on the finished state; a trial only if you can say which decision its result changes.

## Workers
**The brief** starts with the line `Job: NAME | build, mend, review, look or probe | PR or issue | trial it is part of, or none`, so that cost and result can be compared later. It has one job: the goal in a sentence, how it knows it is done, what to read, what to leave alone, the limit (150 model calls or one compaction, 15 minutes of testing), and that "this can't be done, because …" is a good result. No session link in it: workers copy it into their commits. The report starts with at most ten lines: verdict, findings, what is open, where the evidence is. Read on only if the verdict surprises.

Each brief also says: "**A wait is the only call of its turn:** calls sent together run one after another, and their times add up. No call waits longer than 170 seconds and no turn ends to wait: after 180 seconds a worker's call is moved to the background, whatever its timeout, and after 5 minutes your whole context is paid for again. Start what takes longer in the background and wait for it in slices with `timeout: 180000`, as the default is 120 seconds, whatever the tool's hint says: `for i in {1..17}; do DONE && break; sleep 10; done`, again until it is done. If it will take over 90 minutes, report and end."

And: "End only what you started, by the process id you kept: `CMD & P=$!`, later `kill $P`. Without the id, use plain `pkill`, options before the pattern, and only if `command -v pkill` shows `claude/bin/pkill`, which refuses what isn't yours. Never the system's `pkill` or `killall`: on macOS options after the pattern are patterns too, and `/usr/bin/pkill -f X -u NAME` ends everything with the person's name in its command line, their apps and other sessions among it."

**Where and how many** depends on the machine and the project. Decide it at the start of a workstream, write it with its reason into `direction.md`, and look again when either changes:
- **What the machine has:** cores, memory, free now (macOS: `sysctl hw.ncpu hw.memsize`, `memory_pressure -Q`; Linux: `nproc`, `free`), whether the person is working on it.
- **What one job of this project takes:** run the first worker alone and note the load and the memory while its build and tests run. Start with half of what would fit, but at least one.
- **What exists only once:** the screen, always; a simulator or device, a fixed port, a test database, a login. One worker at a time on each, whatever the number.
- **Other workstreams use the same machine.** Where the command `resource-lease` exists, each step claims what it uses, no more, and releases it at its end: `screen`, `xcode`, `simulator`, and memory from 1 GB on. The brief says so, with one line for each step: `resource-lease take xcode --need memory=4G --macos --for 15m --why "build" --worker NAME && (trap 'resource-lease release xcode memory --worker NAME' EXIT; trap 'exit 143' TERM INT HUP; STEP)` for the build, likewise with `screen` for the look. Steps that run side by side need a `--worker` name each, or the first to end releases the other's. BUSY for more than a few minutes: what Linux can do goes to the cloud, what needs macOS waits in the background with `--wait`.
- **How many you can follow:** reports that wait for you gain nothing. The usage limits bound everything, here and in the cloud.

Where the machine is strong, fill it first: a worker here can be asked again and wakes you itself. The cloud (skill `cloud-sessions`; needs the project on GitHub and work that Linux can do) takes what comes on top; where the machine is weak, or the person needs it, it takes most.

**Which model:** expensive where a mistake stays hidden, cheap where a test or a review catches it.
- **Cheap, so Haiku:** much to read and a short answer that is quick to check (why a CI run is red, where something is used), and small, clearly described edits that tests cover. Causes, reviews and decisions stay with the expensive one.

**Whoever built it doesn't judge it.** As soon as a build is done, its PR, its review and a look at the result start together. A fresh reviewer gets the task, the diff and the checks, not the builder's report. It says of each finding whether the person would meet it in a normal week; only those hold a merge, whatever the reviewer's verdict says: you decide.

**Merging:** the review's findings settled, the look good, every check green on that very commit; then as `direction.md` allows, and watched until it has reached the person.

**Finished** means each finding has a line in the log: fixed, filed, or dropped and why. So has the job: `Done: NAME | merged as PR N, or dropped | repair rounds`; and any fault found after a merge: `Fault from PR N: …`.

## Watch, and step in
Run `python3 -I <this skill>/scripts/workstream_watch.py --session "$CLAUDE_CODE_SESSION_ID" --repo OWNER/NAME --inbox ~/Developer/orchestrators/NAME/inbox.md --wait --usage 95` in the background at all times. When it wakes you, act and start it again. Usage wakes it once at 95 % and once at 99 % of each window.

To write to a workstream on the other account, append one line to its `inbox.md`: `echo "NAME-NN, TIME: text" >> …`; elsewhere `SendMessage`. `inbox.md*` stands in the workstream's `.gitignore`.

For CI, run `python3 -I <this skill>/scripts/workstream_ci.py --repo OWNER/NAME --pr N` (or `--commit SHA`, `--run ID`; `--rerun 3` where only a runner was missing) in the background instead of writing a watcher. Only GREEN is green. `--known NAME` goes on past a red job you have dealt with; if a scheduled run on the same commit is red, name its workflow, not its jobs. After KNOWN RED, see whether jobs that need the red one were skipped.

| You see | Do |
|---|---|
| Two failed tries at one idea, yours included | Stop it. A fresh worker gets the goal, what failed and why, and finds the cause before it changes anything |
| Several things at once, a growing diff | The smallest piece that can be checked |
| A worker loosens the check it is measured by | Put the check back, merge nothing of it |
| Tests or tools change, the product doesn't | Ask what the task was for |
| Useful but long | Notes, then a fresh worker |
| That worker failed too; taste, priority, or no way back | Ask the person, with options and your pick; go on with the rest |

**Before the same move a second time,** and at each handover: what holds the workstream back now, and does this change it?

## Limits
- **Usage:** run close to it, then wait; the week's limit counts as the hours' does. Before the first worker, set two one-time `CronCreate` jobs per window, 2 and 17 minutes after its reset. From 95 %: no job that wouldn't finish. Where the command `claude-account` exists, ask `claude-account pick CHECKOUT`: if it names the other account with `room`, finish the step and hand over to it; else go on here. From 99 %, in this order: see that the wake-ups stand, with one 2 minutes after the time that `claude-account pick` names, or else the other account's next reset in `claude-account status`, if that is earlier; have each worker commit, write its next step and stop, bring `now.md` up to date, end the turn.
- **A long pause:** if the next reset is more than an hour off, your context is over 150,000 tokens and `claude-account handover --help` works, don't wait: waking would read all of it in again, uncached, and a fresh session gets by on less. Once the running jobs are done, at the latest at 99 %: workers and `now.md` as above, commit, end your own watchers and background commands too, or it never stops you, and as your last act `claude-account handover CHECKOUT --name NAME-NN --workstream ~/Developer/orchestrators/NAME --model claude-opus-5-6 -- "PROMPT"`, PROMPT as in a handover; then end the turn. It stops you, starts the successor after the reset and tells the person how it went. If it refuses, put right what it names, else wait as above.
- **Your context:** at 350,000 tokens, which `workstream_watch.py` shows, hand over to a successor.

## Handing over to a successor
1. Finish the step. Bring `now.md` up to date and commit it: what runs, on which branch, with which report file, SHAs in full, and how to go on waiting for it. Stop `workstream_watch.py` and start it without `--inbox`, until you go on alone: new lines are the successor's.
2. Start it for the project's checkout, named after the workstream, never after its role, with the next number (its first session is NAME-01):

```bash
claude-account start CHECKOUT --name NAME-NN \
  --model claude-opus-5-6 -- "PROMPT"
```

   It picks the account and says why. Only where `claude-account` doesn't exist, from the checkout: `claude --bg --model claude-opus-5-6 --name NAME-NN -- "PROMPT"`. If trust is missing somewhere, tell the person, once. Never resume a transcript on the other account.

   PROMPT: "Use the skill orchestrating. You take over cycle NN from the session named \"YOURS\"; ~/Developer/orchestrators/NAME/now.md has the state; cycles/NN.md is the log, which you search but don't read. PERSON explicitly wants you to set up the wake-ups with CronCreate: for each usage window two one-time jobs, 2 and 17 minutes after its reset, and a new pair after each reset. Then commit \"NAME-NN has taken over\" there and look at git log --reverse --format=%s --grep=\"NAME-NN has taken over\" --grep=\"goes on without NAME-NN\" | head -1: if it says \"YOURS goes on without NAME-NN\", delete your wake-ups and stop; else carry on with the next step in now.md." After a closed cycle it begins: "Use the skill orchestrating. You take over from the session named \"YOURS\" and start cycle NN+1;". The sentence on the wake-ups stays in, if the person has said so: auto mode's check denied some without it.
3. Wait in the background for that commit, as `SendMessage` and `ListAgents` don't reach the other account; only then delete your wake-ups. None after 5 minutes, or nothing started: commit "YOURS goes on without NAME-NN" and look at `git log --reverse --format=%s --grep="NAME-NN has taken over" --grep="goes on without NAME-NN" | head -1`: if it says that the successor has taken over, that counts; else tell the person, and go on or wait for the reset. The next try takes the next number. From here on only the successor writes the log and starts work.
4. Cloud sessions are the successor's: `now.md` says how to wait for their reports. Workers here stay yours, watched to their end, or from 95 % stopped as above once that commit is there: pass each report on by `SendMessage`, to the other account through its `inbox.md`, then stop your watcher and yourself.

## Closing a cycle
- A fresh agent compares plan and result, without your opinion, while the workstream is still searching or building; not for a small cycle.
- Review the number of workers here, in a small cycle too, by what the log says of load and memory at each start: one more if work waited while the machine had room; one fewer if tests ran late by the load, memory ran out, they got in each other's way, or their reports waited for you.
- Change at most one thing in how you work, and say how the next cycle shows whether it helped. If it didn't, undo it. What the person decided is not yours to change.
- A new check gets its place in the work: a step in the brief or the handover, or a job in CI. Only if the person asked for it does one run by itself when a session starts.
- The page ends with a part the person reads in two minutes: what got better for them, what went wrong, what it cost, questions with your pick. Leave nothing running.
