"""Made-up sessions, times and state folder; the processes are real `sleep`s."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parent.parent / "resource-lease"
loader = importlib.machinery.SourceFileLoader("lease", str(SCRIPT))
lease = importlib.util.module_from_spec(importlib.util.spec_from_loader("lease", loader))
loader.exec_module(lease)
lease.time = types.SimpleNamespace(**vars(lease.time))  # a copy: subprocess sleeps too, and must not get the tests' sleep
T0 = 1_800_000_000
MINUTE = 60


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.time, self.idle, self.free, self.env = T0, 9999, 12, {}
        for name, value in {"FOLDER": self.home / "state", "STATE": self.home / "state/state.json", "CONFIG": self.home / "none.json", "LIST": self.home / "list",
                            "now": lambda: self.time, "owner_idle": lambda: self.idle, "free_memory": lambda: self.free}.items():
            patch = mock.patch.object(lease, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for s in "abc":
            self.session(s)

    def process(self):
        p = subprocess.Popen(["sleep", "300"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def session(self, name, process=None, account=None):
        process = process or self.process()
        folder = self.home / (account or f"account-{name}")
        (folder / "sessions").mkdir(parents=True, exist_ok=True)
        (folder / "sessions" / f"{process.pid}.json").write_text(json.dumps(
            {"pid": process.pid, "sessionId": f"id-{name}", "name": f"name-{name}", "procStart": lease.process_start(process.pid)}))
        self.env[name] = {**os.environ, "CLAUDE_CODE_SESSION_ID": f"id-{name}", "CLAUDE_PID": str(process.pid), "CLAUDE_CONFIG_DIR": str(folder),
                          "LEASE_STATE": str(self.home / "state"), "LEASE_CONFIG": str(self.home / "config.json")}
        self.env[name + "-process"] = process
        self.active(name, T0)

    def active(self, name, when, subagent=False):
        log = Path(self.env[name]["CLAUDE_CONFIG_DIR"], "projects/p", f"id-{name}" + ("/subagents/agent-1" if subagent else "") + ".jsonl")
        log.parent.mkdir(parents=True, exist_ok=True)
        log.touch()
        os.utime(log, (when, when))

    def end(self, name):
        self.env[name + "-process"].kill()
        self.env[name + "-process"].wait()

    def run_as(self, name, *args):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env[name], clear=True), mock.patch.object(sys, "argv", ["resource-lease", *args]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = lease.main()
        return code, out.getvalue()

    def take(self, name, *args, length="20m"):
        return self.run_as(name, "take", *args, "--for", length, "--why", f"why-{name}")

    def state(self):
        return json.loads(lease.STATE.read_text())

    def queue(self, name, needs, macos=False, length=600):
        """A waiter whose process lives."""
        p = self.process()
        with mock.patch.dict(os.environ, self.env[name], clear=True):
            me = lease.find_me()
        state = self.state()
        state["queue"].append({**me, "waiter": p.pid, "waiter_start": lease.process_start(p.pid), "needs": needs, "for": length,
                               "why": "waits", "macos": macos, "since": lease.stamp(self.time)})
        lease.STATE.write_text(json.dumps(state))
        return p


class Taking(Case):
    def test_busy_says_who(self):
        self.assertEqual(self.take("a", "xcode")[0], 0)
        self.time += 5 * MINUTE
        code, out = self.take("b", "xcode")
        self.assertEqual(code, 75)
        for text in ("name-a", "id-a", "why-a", "about 15m left", "active 5m ago", "estimated wait: about 15m"):
            self.assertIn(text, out)

    def test_all_or_none(self):
        self.take("a", "xcode")
        self.assertEqual(self.take("b", "screen", "xcode")[0], 75)
        self.assertEqual([x["session"] for x in self.state()["leases"]], ["id-a"])

    def test_workers_of_one_session_exclude_each_other(self):
        self.take("a", "xcode", "--worker", "one")
        self.assertEqual(self.take("a", "xcode", "--worker", "two")[0], 75)
        self.run_as("a", "release")
        self.assertEqual(len(self.state()["leases"]), 1)
        self.run_as("a", "release", "--worker", "one")
        self.assertEqual(self.state()["leases"], [])

    def test_held_already_by_this_session(self):
        for worker in ([], ["--worker", "one"]):
            self.take("a", "xcode", "--need", "memory=2G", *worker)
            before = self.state()["leases"]
            self.time += MINUTE
            for wanted in (["xcode"], ["xcode", "simulator"], ["--need", "memory=1G"], ["--need", "memory=3G"]):
                code, out = self.run_as("a", "take", *wanted, *worker, "--for", "5m", "--why", "second")
                self.assertEqual((code, self.state()["leases"]), (75, before))
                self.assertNotIn("TAKEN", out)
                for text in ("this session holds", "already", "why-a", f"until {before[0]['until'][11:16]}", "resource-lease extend", "If it still runs, take with a --worker of its own, then --wait queues"):
                    self.assertIn(text, out)
            self.run_as("a", "release", *worker)

    def test_memory(self):
        self.assertEqual(self.take("a", "--need", "memory=6G")[0], 0)
        self.time += 10 * MINUTE
        self.assertEqual(self.take("b", "--need", "memory=5G")[0], 75)
        self.assertEqual(self.take("b", "--need", "memory=4G")[0], 0)
        with self.assertRaises(lease.Error):
            self.take("c", "--need", "memory=11G")

    def test_memory_as_a_name(self):
        self.assertEqual(self.take("a", "xcode", "memory=3G")[0], 0)
        self.assertEqual({x["resource"]: x["amount"] for x in self.state()["leases"]}, {"xcode": 1, "memory": 3})
        for args in (["memory=3G", "--need", "memory=3G"], ["memory", "--need", "memory=3G"], ["memory", "memory=3G"]):
            with self.assertRaisesRegex(lease.Error, "memory is named twice: write memory=4G or --need memory=4G, once"):
                self.take("b", *args)
        with self.assertRaisesRegex(lease.Error, "memory is an amount: --need memory=4G"):
            self.take("b", "memory")

    def test_memory_really_free(self):
        self.free = 4.5
        self.assertIn("4.5G really free", self.take("a", "--need", "memory=4G")[1])
        self.assertEqual(self.take("a", "--need", "memory=3G")[0], 0)
        self.assertIn("3G just promised", self.take("b", "--need", "memory=1G")[1])
        self.time += 6 * MINUTE
        self.assertEqual(self.take("b", "--need", "memory=1G")[0], 0)

    def test_memory_is_promised_only_while_the_work_grows(self):
        self.free = 6.1
        self.take("a", "--need", "memory=3G")
        self.take("b", "--need", "memory=2G")
        self.time += 29
        self.assertIn("5G just promised", self.take("c", "--need", "memory=3G")[1])
        self.time += 1  # what they use is missing from the free memory by now
        self.free = 3.9
        self.assertIn("3.9G really free, less 1G reserve; 3G wanted", self.take("c", "--need", "memory=3G")[1])
        self.free = 4
        self.assertEqual(self.take("c", "--need", "memory=3G")[0], 0)
        self.free = 12
        self.assertEqual(self.take("a", "--need", "memory=3G", "--worker", "late")[0], 75)  # what may grow yet stays within 10G

    def test_at_the_same_moment(self):
        (self.home / "config.json").write_text('{"owner_minutes": 0}')
        for _ in range(5):
            running = [subprocess.Popen([SCRIPT, "take", "xcode", "screen", "--for", "1m", "--why", "x"], env=self.env[s],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for s in "abcabc"]
            codes = [p.wait(60) for p in running]
            (winner,) = {x["session"] for x in self.state()["leases"]}
            self.assertEqual(sorted(codes), [0] + [75] * 5)
            self.run_as(winner[-1], "release")

    def test_extend(self):
        self.take("a", "xcode")
        self.run_as("a", "extend", "--for", "10m")
        self.assertEqual(lease.seconds(self.state()["leases"][0]["until"]), T0 + 30 * MINUTE)
        self.time += 40 * MINUTE
        self.run_as("a", "extend", "--for", "10m")
        self.assertEqual(lease.seconds(self.state()["leases"][0]["until"]), T0 + 50 * MINUTE)
        self.assertEqual(self.run_as("b", "extend", "--for", "10m")[0], 2)

    def test_ask(self):
        self.take("a", "xcode")
        self.run_as("b", "ask", "xcode", "--why", "urgent")
        self.assertIn("name-b (id-b) asks for xcode: urgent", self.run_as("a", "extend", "--for", "1m")[1])
        self.run_as("a", "release")
        self.assertEqual(self.state()["requests"], [])


class Asking(Case):
    """BUSY names the command that reaches the holder, where that can help."""
    def asks(self, name, *args):
        code, out = self.take(name, *args)
        self.assertEqual(code, 75)
        return [line.strip() for line in out.splitlines() if "resource-lease ask" in line]

    def test_held_by_another(self):
        self.take("a", "xcode", "simulator")
        self.assertEqual(self.asks("b", "xcode"), ['to ask the holder: resource-lease ask xcode --why "..."'])
        self.assertEqual(self.asks("b", "xcode", "simulator", "screen", "--worker", "one"),
                         ['to ask the holder: resource-lease ask xcode --worker one --why "..." && resource-lease ask simulator --worker one --why "..."'])

    def test_memory_short_with_a_lease_of_another(self):
        self.take("a", "--need", "memory=2G")
        self.time += MINUTE
        self.free = 3
        self.assertEqual(self.asks("b", "--need", "memory=4G"), ['to ask the holder: resource-lease ask memory --why "..."'])

    def test_memory_unread(self):
        self.take("a", "--need", "memory=6G")
        self.free = None
        self.assertEqual(self.asks("b", "--need", "memory=2G"), [])
        self.assertEqual(len(self.asks("b", "--need", "memory=5G")), 1)  # leased out as well

    def test_ready_to_paste(self):
        self.take("a", "xcode")
        self.assertEqual(self.asks("b", "xcode", "--macos", "--worker", "it's $1"),
                         ["to ask the holder: resource-lease ask xcode --worker " + shlex.quote("it's $1") + ' --macos --why "..."'])
        self.take("b", "simulator", "--worker", "two words")
        self.assertIn("`resource-lease extend --worker 'two words' simulator --for", self.take("b", "simulator", "--worker", "two words")[1])

    def test_only_what_is_missing(self):
        self.take("a", "--need", "memory=2G")
        self.idle = 60
        self.assertEqual(self.asks("b", "screen", "--need", "memory=2G"), [])

    def test_not_where_nobody_can_be_asked(self):
        self.idle, self.free = 60, 3
        self.assertEqual(self.asks("b", "screen", "--need", "memory=4G"), [])
        self.take("a", "xcode", "--worker", "one")
        self.assertEqual(self.asks("a", "xcode", "--worker", "one"), [])
        self.assertEqual(self.asks("a", "xcode", "--worker", "two"), [])  # a session isn't woken by its own request
        self.queue("b", {"simulator": 1})
        self.assertEqual(self.asks("c", "simulator"), [])


class Alive(Case):
    def test_dead_holder(self):
        self.take("a", "xcode")
        self.end("a")
        code, out = self.take("b", "xcode")
        self.assertEqual(code, 0)
        self.assertIn("freed, the session of name-a", out)

    def test_reused_pid(self):
        self.take("a", "xcode")
        state = self.state()
        state["leases"][0]["start"] = "Mon Jan 5 03:00:00 2026"
        lease.STATE.write_text(json.dumps(state))
        Path(self.env["a"]["CLAUDE_CONFIG_DIR"], "sessions", self.env["a"]["CLAUDE_PID"] + ".json").unlink()
        self.assertEqual(self.take("b", "xcode")[0], 0)

    def test_resumed_under_a_new_process(self):
        self.take("a", "xcode")
        self.end("a")
        self.session("a")
        self.assertEqual(self.take("b", "xcode")[0], 75)
        self.assertEqual(str(self.state()["leases"][0]["pid"]), self.env["a"]["CLAUDE_PID"])

    def test_new_id_in_the_same_process(self):
        self.take("a", "xcode")
        self.env["a"]["CLAUDE_CODE_SESSION_ID"] = "id-after-clear"
        self.assertIn("released", self.run_as("a", "release")[1])

    def test_quiet_within_its_estimate(self):
        self.take("a", "xcode", length="2h")
        self.time += 119 * MINUTE
        self.assertEqual(self.take("b", "xcode")[0], 75)

    def test_overdue_and_quiet(self):
        self.take("a", "xcode")
        self.time += 21 * MINUTE
        code, out = self.take("b", "xcode")
        self.assertEqual(code, 0)
        self.assertIn("taken over, was held by name-a", out)
        self.assertEqual([x["session"] for x in self.state()["leases"]], ["id-b"])

    def test_overdue_memory_is_taken_over_only_where_needed(self):
        self.take("a", "--need", "memory=2G")
        self.time += MINUTE
        self.take("b", "--need", "memory=3G")
        self.time += 30 * MINUTE
        self.assertNotIn("taken over", self.take("c", "--need", "memory=5G")[1])
        self.assertEqual(len(self.state()["leases"]), 3)
        self.run_as("c", "release")
        self.assertIn("taken over", self.take("c", "--need", "memory=6G")[1])
        self.assertEqual([x["session"] for x in self.state()["leases"]], ["id-b", "id-c"])

    def test_overdue_and_active(self):
        self.take("a", "xcode")
        self.time += 60 * MINUTE
        self.active("a", self.time - 9 * MINUTE, subagent=True)
        code, out = self.take("b", "xcode")
        self.assertEqual(code, 75)
        self.assertIn("OVERDUE by 40m", out)
        self.assertIn("estimated wait: unknown", out)

    def test_overdue_without_a_log_stays(self):
        self.take("a", "xcode")
        next(self.home.glob("account-a/projects/p/*.jsonl")).unlink()
        self.time += 60 * MINUTE
        self.assertEqual(self.take("b", "xcode")[0], 75)


class Slow(Case):
    """Every command to ask the system gives no answer in time; the clock jumps instead of waiting."""
    def setUp(self):
        super().setUp()
        self.passed, self.under_lock, self.silent = 0, 0, {"ps"}
        real_run, real_clock = subprocess.run, lease.time.monotonic

        def run(command, **more):
            if command[0] not in self.silent:
                return real_run(command, **more)
            self.passed += more["timeout"]
            if lease.FOLDER.exists():
                with open(lease.FOLDER / "lock", "a") as lock:
                    try:
                        lease.fcntl.flock(lock, lease.fcntl.LOCK_EX | lease.fcntl.LOCK_NB)
                    except BlockingIOError:
                        self.under_lock += more["timeout"]
            raise subprocess.TimeoutExpired(command, more["timeout"])

        for module, name, value in ((lease.subprocess, "run", run), (lease.time, "monotonic", lambda: real_clock() + self.passed)):
            patch = mock.patch.object(module, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def without_noted_start(self, name):
        f = Path(self.env[name]["CLAUDE_CONFIG_DIR"], "sessions", self.env[name]["CLAUDE_PID"] + ".json")
        f.write_text(json.dumps({k: v for k, v in json.loads(f.read_text()).items() if k != "procStart"}))

    def test_finding_the_session_among_the_parents(self):
        del self.env["a"]["CLAUDE_PID"]
        with self.assertRaisesRegex(lease.Error, "`ps` gave no answer"):
            self.take("a", "xcode")
        self.assertFalse(lease.STATE.exists())

    def test_unread_start_is_not_stored(self):
        self.assertEqual(self.take("a", "xcode")[0], 0)
        self.assertEqual(self.state()["leases"][0]["start"], json.loads(next(self.home.glob("account-a/sessions/*")).read_text())["procStart"])
        self.without_noted_start("b")
        with self.assertRaisesRegex(lease.Error, "`ps` gave no answer"):
            self.take("b", "simulator")
        self.assertEqual(len(self.state()["leases"]), 1)
        self.assertIn("xcode: held by name-a", self.run_as("b", "status")[1])

    def test_resumed_holder_keeps_a_start_that_was_read(self):
        self.silent = set()
        self.take("a", "xcode")
        self.end("a")
        self.session("a")
        self.silent = {"ps"}
        self.assertEqual(self.take("b", "xcode")[0], 75)
        self.assertNotIn("?", self.state()["leases"][0]["start"])
        self.silent = set()
        self.end("a")
        self.session("a")
        self.without_noted_start("a")
        self.silent = {"ps"}
        before = self.state()["leases"]
        self.assertEqual(self.take("b", "xcode")[0], 75)
        self.assertEqual(self.state()["leases"], before)

    def test_holders_and_waiters_count_as_alive(self):
        self.silent = set()
        self.take("a", "xcode")
        self.queue("b", {"xcode": 1})
        self.silent = {"ps"}
        self.assertEqual(self.take("c", "xcode")[0], 75)
        self.assertEqual(([x["session"] for x in self.state()["leases"]], [x["session"] for x in self.state()["queue"]]), (["id-a"], ["id-b"]))

    def test_lock_is_held_for_less_than_others_wait_for_it(self):
        self.silent = set()
        self.take("a", "xcode", "simulator", "--need", "memory=1G")
        self.queue("b", {"xcode": 1})
        self.queue("a", {"xcode": 1}, macos=True)
        self.silent = {"ps"}
        self.take("c", "xcode")
        self.assertGreater(self.under_lock, 0)
        self.assertLess(self.under_lock, 10)

    def test_waiting_goes_on(self):
        self.silent = set()
        self.take("a", "xcode")
        self.silent = {"ps"}
        turns = []

        def later(_):
            turns.append(self.state()["queue"][0]["waiter_start"])
            if len(turns) == 2:
                self.silent = set()
            if len(turns) == 4:
                self.run_as("a", "release")

        with mock.patch.object(lease.time, "sleep", later):
            self.assertEqual(self.take("b", "xcode", "--wait", "1h")[0], 0)
        self.assertEqual(turns, ["?", "?"] + [lease.process_start(os.getpid())] * 2)

    def test_waiting_outlasts_a_lock_held_long(self):
        self.silent = set()
        self.take("a", "xcode")
        turns = []

        def later(_):
            turns.append(1)
            if len(turns) == 1:
                self.run_as("a", "release")
                self.lock = open(lease.FOLDER / "lock", "a")
                lease.fcntl.flock(self.lock, lease.fcntl.LOCK_EX)
            self.passed += 20
            if len(turns) == 4:
                self.lock.close()

        with mock.patch.object(lease.time, "sleep", later):
            self.assertEqual(self.take("b", "xcode", "--wait", "1h")[0], 0)

    def hold_lock(self):
        lock = open(lease.FOLDER / "lock", "a")
        self.addCleanup(lock.close)
        lease.fcntl.flock(lock, lease.fcntl.LOCK_EX)
        return lock

    def test_release_and_extend_wait_3_minutes_for_the_lock(self):
        self.silent = set()
        self.take("a", "xcode")
        for args in (["extend", "--for", "1m"], ["release"]):
            lock, begin = self.hold_lock(), self.passed

            def later(_):
                self.passed += 10
                if self.passed - begin >= 170:
                    lock.close()

            with mock.patch.object(lease.time, "sleep", later):
                self.assertEqual(self.run_as("a", *args)[0], 0)
        self.assertEqual(self.state()["leases"], [])

    def test_waiting_that_ends_at_the_lock_is_busy(self):
        self.silent = set()
        self.take("a", "xcode")
        turns = []

        def later(_):
            if not turns:
                self.hold_lock()
            turns.append(1)
            self.passed += 20

        with mock.patch.object(lease.time, "sleep", later):
            code, out = self.take("b", "xcode", "--wait", "1m")
        self.assertEqual(code, 75)
        self.assertRegex(out.splitlines()[-1], "^BUSY after waiting 1m, nothing taken: .*lock has been held")

    def test_null_as_noted_start(self):
        self.without_noted_start("a")
        f = next(self.home.glob("account-a/sessions/*"))
        f.write_text(json.dumps({**json.loads(f.read_text()), "procStart": None}))
        with self.assertRaisesRegex(lease.Error, "`ps` gave no answer"):
            self.take("a", "xcode")

    def test_noted_start_of_another_session_is_not_mine(self):
        f = next(self.home.glob("account-a/sessions/*"))
        f.write_text(json.dumps({**json.loads(f.read_text()), "sessionId": "id-gone"}))
        with self.assertRaisesRegex(lease.Error, "`ps` gave no answer"):
            self.take("a", "xcode")

    def test_unknown_memory_is_not_given_away(self):
        self.free = None
        code, out = self.take("a", "--need", "memory=4G")
        self.assertEqual((code, self.state()["leases"]), (75, []))
        self.assertIn("memory: can't tell how much is really free", out)


class Order(Case):
    def setUp(self):
        super().setUp()
        self.run_as("a", "away", "--until", lease.stamp(T0 + 3600))

    def test_first_come(self):
        waiter = self.queue("b", {"xcode": 1})
        self.assertIn("promised", self.take("c", "xcode")[1])
        self.assertEqual(self.take("c", "simulator")[0], 0)
        waiter.kill()
        waiter.wait()
        self.assertEqual(self.take("c", "xcode")[0], 0)

    def test_dead_session_drops_out(self):
        self.queue("b", {"xcode": 1})
        self.end("b")
        self.assertEqual(self.take("c", "xcode")[0], 0)

    def test_macos_goes_first(self):
        self.queue("a", {"xcode": 1})
        self.assertEqual(self.take("c", "xcode", "--macos")[0], 0)
        self.run_as("c", "release")
        self.queue("b", {"xcode": 1}, macos=True)
        self.assertEqual(self.take("c", "xcode", "--macos")[0], 75)

    def test_estimate_counts_the_queue(self):
        self.take("a", "xcode")
        self.queue("b", {"xcode": 1}, length=30 * MINUTE)
        self.assertIn("estimated wait: about 50m", self.take("c", "xcode")[1])

    def test_waiting_for_me_does_not_block_me(self):
        self.take("a", "screen")
        self.queue("b", {"screen": 1, "xcode": 1})
        self.assertEqual(self.take("a", "xcode")[0], 0)

    def test_who_waits_for_the_owner_leaves_the_rest(self):
        self.run_as("a", "back")
        self.idle = 60
        self.queue("b", {"screen": 1, "xcode": 1})
        self.assertEqual(self.take("c", "xcode")[0], 0)
        self.run_as("c", "release")
        self.idle = 301
        self.assertEqual(self.take("c", "xcode")[0], 75)

    def test_who_waits_for_real_memory_leaves_the_rest(self):
        self.free = 8.8
        self.queue("b", {"xcode": 1, "memory": 10})
        self.assertEqual(self.take("c", "xcode")[0], 0)
        self.assertEqual(self.take("c", "--need", "memory=2G")[0], 0)

    def test_who_waits_for_a_lease_too_keeps_the_place(self):
        self.run_as("a", "back")
        self.idle = 60
        self.take("a", "simulator")
        self.queue("b", {"screen": 1, "xcode": 1, "simulator": 1})
        self.assertEqual(self.take("c", "xcode")[0], 75)

    def test_estimate_says_what_it_waits_for(self):
        self.run_as("a", "back")
        self.idle, self.free = 60, 3
        self.assertIn("estimated wait: at least 4m without the owner's input\n", self.take("a", "screen")[1])
        self.assertIn("estimated wait: unknown, until 5G are really free\n", self.take("a", "--need", "memory=4G")[1])
        self.take("a", "xcode")
        self.assertIn("estimated wait: about 20m; and at least 4m without", self.take("b", "xcode", "screen")[1])

    def test_wait_ends_once_free_or_at_its_end(self):
        self.take("a", "xcode")
        with mock.patch.dict(lease.DEFAULTS, poll_seconds=0.1):
            code, out = self.take("b", "xcode", "--wait", "1s")
            self.assertEqual((code, self.state()["queue"]), (75, []))
            self.assertIn("after waiting 1s", out)
            sleep = lease.time.sleep

            def released(_):
                sleep(0.01)
                self.assertEqual(len(self.state()["queue"]), 1)
                self.run_as("a", "release")

            with mock.patch.object(lease.time, "sleep", released):
                self.assertEqual(self.take("b", "xcode", "--wait", "30s")[0], 0)
        self.assertEqual(self.state()["queue"], [])

    def test_no_wait_for_what_it_holds_itself(self):
        """A step was stopped without its release, and is run again."""
        self.take("a", "--need", "memory=3G", "--worker", "one")
        before = self.state()["leases"]
        for minutes in (1, 30):  # within its estimate and overdue
            self.time = T0 + minutes * MINUTE
            self.active("a", self.time)
            with mock.patch.object(lease.time, "sleep", side_effect=AssertionError("waits for itself")):
                code, out = self.take("a", "simulator", "--need", "memory=3G", "--worker", "one", "--wait", "90m")
            self.assertEqual((code, self.state()["leases"], self.state()["queue"]), (75, before, []))
            self.assertIn("If that step is over, `resource-lease release --worker one memory`. If it still runs, take with a --worker of its own", out)
            for text in ("after waiting", "waiting up to", "estimated wait"):
                self.assertNotIn(text, out)

    def test_wait_ends_once_it_holds_it_itself(self):
        """Two steps under one name by mistake, both waiting: the first gets it and keeps it."""
        self.take("b", "xcode")

        def first_gets_it(_):
            if self.state()["leases"][0]["session"] == "id-a":
                raise AssertionError("waits for itself")
            self.run_as("b", "release")
            self.take("a", "xcode", "--worker", "one")

        with mock.patch.object(lease.time, "sleep", first_gets_it):
            code, out = self.take("a", "xcode", "--worker", "one", "--wait")
        self.assertEqual((code, [x["session"] for x in self.state()["leases"]], self.state()["queue"]), (75, ["id-a"], []))
        self.assertIn("this session holds it already as --worker one", out)

    def test_waits_for_what_its_other_steps_do_not_hold(self):
        self.take("a", "simulator", "--worker", "one")
        self.take("a", "--need", "memory=8G", "--worker", "two")
        with mock.patch.object(lease.time, "sleep", lambda _: self.run_as("a", "release", "--worker", "two")):
            self.assertEqual(self.take("a", "--need", "memory=3G", "--worker", "one", "--wait")[0], 0)
        self.assertEqual([x["resource"] for x in self.state()["leases"]], ["simulator", "memory"])

    def test_wait_without_a_time_is_15_minutes(self):
        self.take("a", "xcode")
        with mock.patch.object(lease.time, "sleep", lambda _: self.run_as("a", "release")):
            code, out = self.take("b", "xcode", "--wait")
        self.assertEqual(code, 0)
        self.assertIn("waiting up to 15m\n", out)


class WorkOnly(Case):
    """a's session is for a work-only repository, b's and c's are not; a and c are on the work account."""
    SECRETS = ("name-a", "why-a", "secret-task", "secret-repo", "waits")

    def setUp(self):
        super().setUp()
        (self.home / "guard.py").write_text((SCRIPT.parent.parent / "config/claude/account_guard.py").read_text())
        lease.LIST.write_text(f"work-only folder {self.home}/secret-repo\neither unnamed\n")
        (self.home / "link").symlink_to(self.home / "account-a")
        for name, value in {"GUARD": self.home / "guard.py", "WORK_ACCOUNT": self.home / "link"}.items():
            patch = mock.patch.object(lease, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        lease.work_only_folder.cache_clear()
        self.addCleanup(lease.work_only_folder.cache_clear)
        self.started_in("a", self.home / "secret-repo/x")
        self.started_in("b", self.home / "other")

    def started_in(self, name, folder, now=None):
        entry = next(Path(self.env[name]["CLAUDE_CONFIG_DIR"], "sessions").glob("*.json"))
        entry.write_text(json.dumps({**json.loads(entry.read_text()), "cwd": str(now or folder)}))
        Path(self.env[name]["CLAUDE_CONFIG_DIR"], f"projects/p/id-{name}.jsonl").write_text(
            json.dumps({"type": "mode"}) + "\n" + json.dumps({"cwd": str(folder)}) + "\n")

    def raw(self):
        """The state as a `lease` from before this rule writes it."""
        with mock.patch.object(lease, "GUARD", self.home / "none.py"):
            lease.work_only_folder.cache_clear()
            self.take("a", "xcode", "--worker", "secret-task")
            self.run_as("a", "ask", "xcode", "--why", "why-a")
            self.queue("a", {"simulator": 1})
        lease.work_only_folder.cache_clear()
        self.assertIn("why-a", lease.STATE.read_text())

    def assert_hidden(self, *texts):
        for text in (*texts, lease.STATE.read_text()):
            for secret in self.SECRETS:
                self.assertNotIn(secret, text)

    def test_holder(self):
        code, out = self.take("a", "xcode", "--worker", "secret-task")
        self.assertEqual(code, 0)
        busy = self.take("b", "xcode")
        self.assertEqual(busy[0], 75)
        for text in ("held by work session (id-a)", "about 20m left", "to ask the holder: resource-lease ask xcode"):
            self.assertIn(text, busy[1])
        self.assert_hidden(busy[1], self.run_as("b", "status")[1], self.run_as("b", "status", "--json")[1])

    def test_queue_and_requests(self):
        self.take("b", "xcode")
        self.run_as("a", "ask", "xcode", "--worker", "secret-task", "--why", "why-a")
        self.queue("a", {"xcode": 1})
        out = self.run_as("b", "extend", "--for", "1m")[1]
        self.assertIn("request: work session (id-a) worker", out)
        self.assertIn("waiting: work session (id-a) wants xcode for 10m", out)
        self.assert_hidden(out, self.run_as("b", "status")[1], self.run_as("b", "status", "--json")[1])

    def test_never_written(self):
        """Read right after each command, before another could tidy it."""
        self.take("b", "xcode")
        self.take("a", "simulator", "--worker", "secret-task")
        self.assert_hidden()
        self.run_as("a", "ask", "xcode", "--worker", "secret-task", "--why", "why-a")
        self.assert_hidden()
        self.assertEqual(self.state()["requests"][0]["by"]["name"], "work session")
        seen = []

        def look(_):
            seen.append(lease.STATE.read_text())
            self.time += MINUTE

        with mock.patch.object(lease.time, "sleep", look), mock.patch.object(lease.time, "monotonic", lambda: self.time):
            self.assertEqual(self.take("a", "xcode", "--worker", "secret-task", "--wait", "90s")[0], 75)
        self.assertIn("work session", json.dumps(json.loads(seen[0])["queue"]))
        self.assert_hidden(seen[0])

    def test_taken_over_and_freed(self):
        self.take("a", "xcode", "simulator")
        self.time += 60 * MINUTE
        out = self.take("b", "xcode")[1]
        self.assertIn("taken over, was held by work session", out)
        self.end("a")
        freed = self.run_as("b", "status")[1]
        self.assertIn("simulator: freed, the session of work session (id-a)", freed)
        self.assert_hidden(out, freed)

    def test_request_reaches_it(self):
        self.take("a", "xcode")
        out = self.run_as("b", "ask", "xcode", "--why", "urgent")[1]
        self.assertIn("held by work session", out)
        self.assertIn("request: name-b (id-b) asks for xcode: urgent", self.run_as("a", "extend", "--for", "1m")[1])
        self.assert_hidden(out)

    def test_its_workers_stay_apart(self):
        self.assertEqual(self.take("a", "xcode", "--worker", "secret-task")[0], 0)
        self.assertIn("already as --worker", self.take("a", "xcode", "--worker", "secret-task")[1])
        self.assertEqual(self.take("a", "xcode", "--worker", "two")[0], 75)
        self.assertEqual(self.run_as("a", "release", "--worker", "two")[0], 0)
        self.assertEqual(len(self.state()["leases"]), 1)
        self.assertEqual(self.run_as("a", "extend", "--worker", "secret-task", "--for", "5m")[0], 0)
        self.assertNotIn("this session has", self.run_as("a", "extend", "simulator", "--worker", "secret-task", "--for", "5m")[1])
        shown = self.state()["leases"][0]["worker"]
        self.assertEqual(self.run_as("a", "extend", "--worker", shown, "--for", "5m")[0], 0)
        self.run_as("a", "release", "--worker", "secret-task")
        self.assertEqual(self.state()["leases"], [])

    def test_state_of_an_older_lease(self):
        self.raw()
        self.assert_hidden(self.run_as("b", "status")[1])
        self.run_as("a", "release", "--worker", "secret-task")
        self.assertEqual(self.state()["leases"], [])

    def test_older_lease_whose_session_is_gone(self):
        self.raw()
        self.end("a")
        for f in Path(self.env["a"]["CLAUDE_CONFIG_DIR"], "sessions").glob("*.json"):
            f.unlink()
        self.assert_hidden(self.run_as("b", "status")[1])

    def test_others_are_shown(self):
        self.take("b", "xcode", "--worker", "one")
        self.take("c", "simulator")
        out = self.run_as("a", "status")[1]
        for text in ("name-b (id-b) worker one: why-b", "name-c (id-c): why-c"):
            self.assertIn(text, out)

    def test_by_its_first_or_its_present_folder(self):
        for first, now in (("secret-repo/x", "other"), ("other", "secret-repo/x")):
            with self.subTest(first=first):
                self.started_in("a", self.home / first, self.home / now)
                self.take("a", "xcode")
                self.assert_hidden(self.run_as("b", "status")[1])
                self.run_as("a", "release")

    def test_not_known_on_the_work_account(self):
        def nothing_noted():
            next(Path(self.env["a"]["CLAUDE_CONFIG_DIR"]).glob("projects/p/*.jsonl")).unlink()
            entry = next(Path(self.env["a"]["CLAUDE_CONFIG_DIR"], "sessions").glob("*.json"))
            entry.write_text(json.dumps({**json.loads(entry.read_text()), "cwd": None}))

        def broken_list():
            self.started_in("a", self.home / "other")
            lease.LIST.write_bytes(b"\xff")

        def broken_guard():
            lease.GUARD.write_text("nonsense nonsense")

        for change in (nothing_noted, broken_list, broken_guard):
            with self.subTest(change=change.__name__):
                change()
                lease.work_only_folder.cache_clear()
                self.assertEqual(self.take("a", "xcode")[0], 0)
                self.assertEqual(self.take("b", "simulator")[0], 0)
                out = self.run_as("b", "status")[1]
                self.assertIn("name-b (id-b): why-b", out)
                self.assert_hidden(out)
                self.run_as("a", "release")
                self.run_as("b", "release")

    def test_changed_home_is_no_way_out(self):
        show = "import runpy, sys; print(runpy.run_path(sys.argv[1])['LIST'])"
        out = [subprocess.run([sys.executable, "-B", "-c", show, SCRIPT], env=env, capture_output=True, text=True).stdout
               for env in (os.environ, {**os.environ, "HOME": str(self.home)})]
        self.assertTrue(out[0].strip())
        self.assertEqual(*out)

    def test_as_before_without_guard_or_list(self):
        for missing in (lease.GUARD, lease.LIST):
            with self.subTest(missing=missing.name):
                text = missing.read_text()
                missing.unlink()
                lease.work_only_folder.cache_clear()
                self.take("a", "xcode", "--worker", "one")
                self.assertIn("name-a (id-a) worker one: why-a", self.run_as("b", "status")[1])
                self.run_as("a", "release", "--worker", "one")
                missing.write_text(text)


class Owner(Case):
    def test_comes_first(self):
        self.idle = 60
        self.assertIn("the owner comes first", self.take("a", "screen")[1])
        self.assertEqual(self.take("a", "xcode")[0], 0)
        self.idle = 301
        self.assertEqual(self.take("a", "screen")[0], 0)
        self.idle = 1  # its test driver
        self.assertEqual(self.run_as("a", "extend", "--for", "1m")[0], 0)

    def test_unknown_input(self):
        self.idle = None
        self.assertEqual(self.take("a", "screen")[0], 75)

    def test_away_and_past_its_end(self):
        self.idle = 1
        self.run_as("a", "away", "--until", lease.stamp(T0 + 3600))
        self.assertEqual(self.take("a", "screen")[0], 0)
        self.run_as("a", "release")
        self.time += 3601
        self.assertEqual(self.take("a", "screen")[0], 75)
        with self.assertRaises(lease.Error):
            self.run_as("a", "away", "--until", lease.stamp(T0))

    def test_back(self):
        self.idle = 1
        self.run_as("a", "away", "--until", lease.stamp(T0 + 3600))
        self.run_as("a", "back")
        self.assertEqual(self.take("a", "screen")[0], 75)


class File(Case):
    def test_broken(self):
        lease.FOLDER.mkdir()
        for text in ("", "{", "[]", '{"leases": []}', '{"away_until": null, "queue": [], "requests": [], "leases": [{"resource": "xcode"}]}'):
            lease.STATE.write_text(text)
            p = subprocess.run([SCRIPT, "take", "xcode", "--for", "1m", "--why", "x"], env=self.env["a"], capture_output=True, text=True)
            self.assertEqual(p.returncode, 2, text)
            self.assertIn("is broken", p.stderr)
            self.assertEqual(lease.STATE.read_text(), text)

    def test_missing_is_said(self):
        self.assertIn("starting with no leases", self.take("a", "xcode")[1])
        self.assertNotIn("starting with no leases", self.run_as("a", "status")[1])

    def test_json_alone_on_stdout(self):
        self.take("a", "xcode")
        self.end("a")
        p = subprocess.run([SCRIPT, "status", "--json"], env=self.env["b"], capture_output=True, text=True)
        self.assertEqual(json.loads(p.stdout)["leases"], [])
        self.assertIn("freed", p.stderr)

    def test_status(self):
        self.take("a", "xcode", "--need", "memory=2G")
        self.queue("b", {"xcode": 1})
        out = self.run_as("a", "status")[1]
        for text in ("screen: free", "xcode: held by name-a", "(this session)", "memory: 2G of 10G leased, 12.0G really free", "queue: 1. name-b"):
            self.assertIn(text, out)
        self.assertEqual(json.loads(self.run_as("a", "status", "--json")[1])["leases"][0]["seconds_left"], 1200)


if __name__ == "__main__":
    unittest.main()
