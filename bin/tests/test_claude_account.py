"""Made-up accounts, lists, usage and sessions; `claude` is a stand-in that notes how it was called."""
import contextlib
import gzip
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).parent.parent / "claude-account"
loader = importlib.machinery.SourceFileLoader("claude_account", str(SCRIPT))
account = importlib.util.module_from_spec(importlib.util.spec_from_loader("claude_account", loader))
loader.exec_module(account)
T0 = 1_800_000_000
HOUR = 3600
DAY = 24 * HOUR
LIST = """work-only folder ~/firm
work-only owner github.com/firm
either owner github.com/me
either unnamed
"""
STAND_IN = """#!/bin/sh
{ pwd; for a; do printf 'arg:%s\\n' "$a"; done; echo "stdin:$(cat)"; env | sed 's/^/env:/'; } > "$0.log"
id=$(printf %08x $$)
job="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/jobs/$id"
mkdir -p "$job"
echo "{\\"name\\": \\"$3\\"}" > "$job/state.json"
echo "backgrounded $id"
"""


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.config = {"private": self.home / ".claude", "work": self.home / ".claude-work"}
        for folder in self.config.values():
            folder.mkdir()
        self.time = T0
        listed = self.home / ".local/share/claude-accounts/list"
        listed.parent.mkdir(parents=True)
        listed.write_text(LIST)
        self.list = listed
        self.mine, self.firm = self.repository("mine"), self.repository("firm/app")
        self.stranger = self.repository("stranger", "https://github.com/nobody/thing.git")
        (self.home / "bin").mkdir()
        self.claude = self.home / "bin/claude"
        self.claude.write_text(STAND_IN)
        self.claude.chmod(0o755)
        self.env = {"PATH": f"{self.home}/bin:/usr/bin:/bin", "HOME": str(self.home)}
        for name, value in {"HOME": str(self.home), "now": lambda: self.time, "PATIENCE": 0.3}.items():
            patch = mock.patch.object(account, name, value)
            patch.start()
            self.addCleanup(patch.stop)

        self.trust("private", self.mine)
        self.trust("work", self.mine, self.firm)

    def trust(self, on, *folders, value=True):
        file = self.home / (".claude.json" if on == "private" else ".claude-work/.claude.json")
        file.write_text(json.dumps({"projects": {str(f): {"hasTrustDialogAccepted": value} for f in folders}}))

    def worktree(self, of, name):
        folder, gitdir = self.home / name, of / ".git/worktrees" / name
        gitdir.mkdir(parents=True)
        folder.mkdir()
        (folder / ".git").write_text(f"gitdir: {gitdir}\n")
        (gitdir / "commondir").write_text("../..\n")
        return folder

    def repository(self, name, remote=None):
        folder = self.home / name
        (folder / ".git").mkdir(parents=True)
        (folder / ".git/config").write_text(f'[remote "origin"]\n\turl = {remote}\n' if remote else "")
        return folder

    def reading(self, name, h5, d7, h5_in=2 * HOUR, d7_in=100 * HOUR, ago=60, day="2027-01-15", **more):
        """Percent used, and seconds from T0 to the resets."""
        record = {"v": 1, "kind": "pct", "ts": account.iso(T0 - ago), "h5": h5, "h5_resets": T0 + h5_in, "d7": d7, "d7_resets": T0 + d7_in, **more}
        log = self.config[name] / "usage" / f"{day}.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(json.dumps({k: v for k, v in record.items() if v is not None}, separators=(",", ":")) + "\n")

    def run_it(self, *args, **env):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {**self.env, **env}, clear=True), mock.patch.object(sys, "argv", ["claude-account", *map(str, args)]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = account.main()
        return code, out.getvalue(), err.getvalue()

    def pick(self, folder, *args, **env):
        code, out, _ = self.run_it("pick", folder, "--json", *args, **env)
        return code, json.loads(out)


class Pick(Case):
    def test_most_week_left_per_hour_wins(self):
        self.reading("private", 10, 40, d7_in=100 * HOUR)  # 0.6 an hour
        self.reading("work", 10, 80, d7_in=10 * HOUR)  # 2 an hour
        code, out, _ = self.run_it("pick", self.mine)
        self.assertEqual((code, out.splitlines()[0]), (0, "work"))
        self.assertEqual(len(out.splitlines()), 2)
        self.assertIn("2.0", out)

    def test_the_other_way_round(self):
        self.reading("private", 10, 80, d7_in=10 * HOUR)
        self.reading("work", 10, 40, d7_in=100 * HOUR)
        self.assertEqual(self.pick(self.mine)[1]["account"], "private")

    def test_twenty_percent_of_the_five_hours_are_enough_and_nineteen_are_not(self):
        self.reading("private", 80, 10)
        self.reading("work", 10, 90)
        self.assertEqual(self.pick(self.mine)[1]["account"], "private")
        self.time += 1
        self.reading("private", 80.5, 10, ago=0)
        self.assertEqual(self.pick(self.mine)[1]["account"], "work")

    def test_a_used_up_week_is_no_room(self):
        self.reading("private", 0, 95, d7_in=HOUR)  # 5 an hour, but a workstream hands over at 95 %
        self.reading("work", 0, 90, d7_in=100 * HOUR)
        self.assertEqual(self.pick(self.mine)[1]["account"], "work")

    def test_work_only_goes_to_work_whatever_the_usage(self):
        self.reading("private", 0, 0)
        self.reading("work", 50, 90)
        self.assertEqual(self.pick(self.firm)[1]["account"], "work")
        clone = self.repository("elsewhere", "git@github.com:firm/other.git")
        self.trust("work", clone)
        self.assertEqual(self.pick(clone)[1]["account"], "work")

    def test_work_only_waits_for_work(self):
        self.reading("private", 0, 0)
        self.reading("work", 99, 10, h5_in=2 * HOUR)
        code, answer = self.pick(self.firm)
        self.assertEqual((code, answer["account"], answer["wait_for"], answer["wait_until"]), (75, None, "work", T0 + 2 * HOUR))

    def test_with_little_left_everywhere_the_most_of_the_five_hours_wins(self):
        self.reading("private", 85, 10, d7_in=10 * HOUR)  # 9 an hour, but only 15 % of the five hours
        self.reading("work", 10, 96)
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["account"], answer["case"]), (0, "work", "rest"))
        self.assertIn("little left", answer["why"])

    def test_the_rest_is_used_up_to_99_percent(self):
        self.reading("private", 98, 98)
        self.reading("work", 10, 99)
        self.assertEqual(self.pick(self.mine)[1]["account"], "private")
        self.reading("private", 99, 98, ago=0)
        self.assertEqual(self.pick(self.mine)[0], 75)

    def test_room_goes_before_the_rest(self):
        self.reading("private", 80, 94)
        self.reading("work", 0, 95)
        answer = self.pick(self.mine)[1]
        self.assertEqual((answer["account"], answer["case"]), ("private", "room"))

    def test_an_old_reading_is_said(self):
        self.reading("private", 10, 10, ago=HOUR - 60)
        self.assertNotIn("ago", self.pick(self.mine)[1]["why"])
        self.time += 40 * 60
        self.assertIn("read 1 h 39 min ago", self.pick(self.mine)[1]["why"])

    def test_no_room_names_the_first_to_have_some(self):
        self.reading("private", 99, 99, h5_in=HOUR, d7_in=50 * HOUR)  # the week counts
        self.reading("work", 99, 10, h5_in=3 * HOUR)
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["wait_for"], answer["wait_until"]), (75, "work", T0 + 3 * HOUR))
        self.assertIn("work", self.run_it("pick", self.mine)[1])

    def test_a_passed_reset_means_a_full_window(self):
        self.reading("private", 100, 100, h5_in=-HOUR, d7_in=-HOUR, ago=2 * HOUR)
        self.reading("work", 10, 50, d7_in=100 * HOUR)  # 0.5 an hour against 100 in 167
        self.assertEqual(self.pick(self.mine)[1]["account"], "private")
        usage = self.pick(self.mine)[1]["accounts"]["private"]["usage"]
        self.assertEqual((usage["h5_left"], usage["d7_left"], usage["d7_resets"]), (100, 100, T0 - HOUR + 7 * DAY))

    def test_no_reading_is_said_not_guessed(self):
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["account"]), (2, None))
        self.assertIn("no reading", answer["why"])
        self.reading("private", 0, 0)
        code, answer = self.pick(self.firm)
        self.assertEqual((code, answer["account"]), (2, None))

    def test_one_without_a_reading_is_left_out_and_said(self):
        self.reading("private", 0, 50)
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["account"]), (0, "private"))
        self.assertIn("no reading for work", answer["why"])

    def test_what_no_line_names_goes_to_either(self):
        self.trust("work", self.stranger)
        self.reading("private", 95, 10)
        self.reading("work", 10, 10)
        for listed in LIST, LIST.replace("either unnamed\n", ""), LIST + "neither folder ~/stranger\n":
            self.list.write_text(listed)
            code, answer = self.pick(self.stranger)
            self.assertEqual((code, answer["account"], answer["accounts"]["private"]["allowed"]), (0, "work", True))

    def test_a_work_only_owner(self):
        self.reading("work", 0, 0)
        code, answer = self.pick(self.repository("elsewhere", "https://github.com/firm/x"), "--account", "private")
        self.assertEqual((code, answer["account"]), (2, None))
        self.assertIn("work only", answer["why"])

    def test_account_only_among_the_allowed_but_without_room_or_reading(self):
        self.reading("private", 95, 10)
        code, answer = self.pick(self.firm, "--account", "private")
        self.assertEqual((code, answer["account"]), (2, None))
        self.assertIn("work only", answer["why"])
        for name in "private", "work":
            self.assertEqual(self.pick(self.mine, "--account", name)[1]["account"], name)

    def test_an_untrusted_account_is_passed_over(self):
        self.reading("private", 10, 90)
        self.reading("work", 10, 10)
        self.assertEqual(self.pick(self.mine)[1]["trust_missing"], {})
        self.trust("work", self.firm)
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["account"]), (0, "private"))
        command = "cd ~/mine && CLAUDE_CONFIG_DIR=~/.claude-work claude"
        self.assertEqual(answer["trust_missing"], {"work": command})
        for text in "trust", "only the owner", command:
            self.assertIn(text, answer["why"])

    def test_an_untrusted_account_that_was_asked_for_or_is_the_only_one(self):
        self.reading("private", 10, 90)
        self.reading("work", 10, 10)
        self.trust("work")
        for folder, args in (self.mine, ["--account", "work"]), (self.firm, []):
            code, answer = self.pick(folder, *args)
            self.assertEqual((code, answer["account"], list(answer["trust_missing"])), (2, None, ["work"]))
        self.trust("private")
        self.assertEqual(list(self.pick(self.mine)[1]["trust_missing"]), ["private", "work"])

    def test_with_the_trusted_one_used_up_it_waits(self):
        self.reading("private", 99, 10)
        self.reading("work", 0, 0)
        self.trust("work")
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["wait_for"], list(answer["trust_missing"])), (75, "private", ["work"]))

    def test_trust_is_that_of_the_main_repository(self):
        self.reading("private", 0, 0)
        (self.mine / "part").mkdir()
        beside = self.worktree(self.mine, "beside")
        for folder in self.mine / "part", beside:
            self.assertEqual(self.pick(folder)[1]["account"], "private")
        self.trust("private", beside)
        answer = self.pick(beside, "--account", "private")[1]
        self.assertEqual((answer["account"], answer["trust_missing"]), (None, {"private": "cd ~/mine && claude"}))

    def test_trust_of_a_folder_above_does_not_count(self):
        self.reading("private", 0, 0)
        self.trust("private", self.home, self.mine)
        inner, plain = self.repository("mine/inner", "https://github.com/me/inner.git"), self.home / "plain/part"
        plain.mkdir(parents=True)
        for folder in inner, plain:
            self.assertIsNone(self.pick(folder, "--account", "private")[1]["account"])

    def test_only_true_is_trust(self):
        self.reading("private", 0, 0)
        for value in False, None, "false", 1:
            self.trust("private", self.mine, value=value)
            self.assertIsNone(self.pick(self.mine, "--account", "private")[1]["account"])

    def test_a_link_and_a_tilde(self):
        self.reading("work", 0, 0)
        (self.home / "link").symlink_to(self.firm)
        self.assertEqual(self.pick(self.home / "link")[1]["folder"], str(self.firm))
        self.assertEqual(self.pick("~/mine", HOME=str(self.home))[1]["folder"], str(self.mine))
        self.assertEqual(self.run_it("pick", "")[0], 2)

    def test_a_missing_folder(self):
        self.assertEqual(self.run_it("pick", self.home / "nowhere")[0], 2)

    def test_without_a_list_all_goes_to_either_and_it_says_so(self):
        self.reading("private", 0, 0)
        self.trust("private", self.firm)
        for change in lambda: self.list.write_bytes(b"\xff"), self.list.unlink:
            change()
            code, out, err = self.run_it("pick", self.firm)
            self.assertEqual((code, out.splitlines()[0], len(err.splitlines())), (0, "private", 1), err)
            self.assertIn(str(self.list), err)

    def test_a_machine_with_one_account(self):
        (self.config["work"] / ".claude.json").unlink()
        self.config["work"].rmdir()
        self.list.unlink()
        self.reading("private", 0, 50)
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["account"]), (0, "private"))
        self.assertNotIn("work", answer["why"])
        self.assertEqual(self.run_it("pick", self.mine)[2], "")
        self.assertEqual(self.pick(self.mine, "--account", "work")[0], 2)


class Usage(Case):
    def left(self):
        usage = account.usage("private")
        return usage["h5_left"], usage["d7_left"]

    def test_a_stale_low_reading_does_not_count(self):
        self.reading("private", 30, 40, ago=60)
        self.reading("private", 20, 39, ago=30)
        self.assertEqual(self.left(), (70, 60))

    def test_a_stale_reading_of_an_older_window_does_not_count(self):
        self.reading("private", 30, 40, ago=60)
        self.reading("private", 90, 39, h5_in=-HOUR, ago=30)
        self.assertEqual(self.left(), (70, 60))

    def test_a_reset_used_early(self):
        self.reading("private", 30, 70, h5_in=-HOUR, ago=2 * HOUR)
        self.reading("private", 1, 2, h5_in=4 * HOUR, ago=90)
        self.reading("private", 30, 70, h5_in=-HOUR, ago=60)
        self.assertEqual(self.left(), (99, 98))

    def test_no_five_hour_window_open(self):
        self.reading("private", None, 40, h5_resets=None)
        self.assertEqual(self.left(), (100, 60))

    def test_a_week_that_ended_long_ago(self):
        self.reading("private", 100, 100, h5_in=-20 * DAY, d7_in=-15 * DAY, ago=21 * DAY)
        self.assertEqual(self.left(), (100, 100))
        self.assertEqual(account.usage("private")["d7_resets"], T0 + 6 * DAY)

    def test_unreadable_logs_and_odd_values_are_skipped_and_said(self):
        self.reading("private", 30, 40)
        logs = self.config["private"] / "usage"
        whole = gzip.compress((logs / "2027-01-15.jsonl").read_bytes() * 50)
        (logs / "2027-01-13.jsonl.gz").write_bytes(whole[:-12])
        (logs / "2027-01-12.jsonl.gz").write_bytes(b"no archive")
        (logs / "2027-01-11.jsonl").mkdir()
        self.reading("private", "many", 99)
        self.reading("private", 99, 99, h5_resets="soon")
        self.assertEqual(self.left(), (70, 60))
        self.assertEqual(account.usage("private")["unreadable_logs"], 3)
        self.assertIn("3 logs unreadable", self.pick_why())

    def pick_why(self):
        return self.run_it("pick", self.mine)[1]

    def test_the_newest_log_without_a_reading_and_broken_lines(self):
        self.reading("private", 30, 40, day="2027-01-14")
        (self.config["private"] / "usage/2027-01-15.jsonl").write_text('{"kind":"turn"}\n{"kind":"pct","h5"\n')
        self.assertEqual(self.left(), (70, 60))


class Status(Case):
    def session(self, on, name, cwd, kind="bg", process=None, start=None):
        if not process:
            process = subprocess.Popen(["sleep", "300"])
            self.addCleanup(process.wait)
            self.addCleanup(process.kill)
        start = start or subprocess.run(["ps", "-o", "lstart=", "-p", str(process.pid)], capture_output=True, text=True,
                                        env={"TZ": "UTC", "LC_ALL": "C", "PATH": "/usr/bin:/bin"}).stdout
        entry = self.config[on] / f"sessions/{process.pid}.json"
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(json.dumps({"pid": process.pid, "procStart": start.strip(), "kind": kind, "name": name, "cwd": str(cwd),
                                     "sessionId": f"id-{name}", "jobId": f"job-{name}", "status": "busy"}))
        self.job(on, name, cwd=str(cwd))
        return process

    def job(self, on, name, **state):
        file = self.config[on] / f"jobs/job-{name}/state.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(state))
        return file

    def setUp(self):
        super().setUp()
        self.reading("private", 30, 40)
        self.session("private", "own-workstream", self.mine)
        self.session("work", "firm-workstream", self.firm)
        self.session("work", "moved-workstream", self.mine)

    INSIDE = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "id-own-workstream"}

    def test_usage_of_both_and_its_age(self):
        code, out, _ = self.run_it("status")
        self.assertEqual(code, 0)
        self.assertIn("70 %", out)
        self.assertIn("60 %", out)
        self.assertIn("read 1 min ago", out)
        self.assertIn("work: no reading yet", out)

    def test_the_owner_sees_all(self):
        out = self.run_it("status")[1]
        for text in "own-workstream", "firm-workstream", "moved-workstream", "~/firm/app", "~/mine":
            self.assertIn(text, out)

    def test_a_session_on_private_sees_no_more_than_work_session(self):
        for args in ["status"], ["status", "--json"]:
            for env in self.INSIDE, {"CLAUDE_CODE_SESSION_ID": "x"}, {"CLAUDECODE": "1"}, {**self.INSIDE, "CLAUDE_CONFIG_DIR": "/some/other"}:
                out = self.run_it(*args, **env)[1]
                self.assertIn("work session", out)
                self.assertIn("own-workstream", out)
                self.assertIn("moved-workstream", out)
                self.assertNotIn("firm", out)

    def test_a_work_only_session_that_went_elsewhere_stays_hidden(self):
        moved = {"cwd": str(self.mine)}
        log = str(self.config["work"] / "projects" / re.sub("[^A-Za-z0-9]", "-", str(self.firm)) / "x.jsonl")
        for state in {"cwd": str(self.firm)}, {**moved, "originCwd": str(self.firm)}, {**moved, "linkScanPath": log}:
            self.job("work", "moved-workstream", **state)
            self.assertNotIn("moved", self.run_it("status", **self.INSIDE)[1], state)

    def test_what_cannot_be_told_is_hidden(self):
        job = self.job("work", "moved-workstream", cwd=str(self.mine))
        self.assertIn("moved", self.run_it("status", **self.INSIDE)[1])
        job.write_text('{"cwd": "')
        self.assertNotIn("moved", self.run_it("status", **self.INSIDE)[1])
        job.unlink()
        self.assertNotIn("moved", self.run_it("status", **self.INSIDE)[1])
        self.session("private", "strayed-workstream", self.firm)
        self.session("private", "placeless-workstream", "")
        out = self.run_it("status", **self.INSIDE)[1]
        self.assertNotIn("strayed", out)
        self.assertNotIn("placeless", out)

    def test_what_no_line_names_shows_and_so_does_all_without_a_list(self):
        self.session("work", "odd-workstream", self.stranger)
        out = self.run_it("status", **self.INSIDE)[1]
        self.assertIn("odd-workstream", out)
        self.assertNotIn("firm", out)
        self.list.unlink()
        self.assertIn("firm-workstream", self.run_it("status", **self.INSIDE)[1])

    def test_a_session_on_work_sees_the_names(self):
        out = self.run_it("status", CLAUDECODE="1", CLAUDE_CONFIG_DIR=str(self.config["work"]))[1]
        self.assertIn("firm-workstream", out)

    def test_only_running_background_sessions(self):
        self.session("private", "in-a-terminal", self.mine, kind="interactive")
        self.session("private", "number-given-again", self.mine, start="Mon Jan  1 00:00:00 2024")
        ended = self.session("private", "ended", self.mine)
        ended.kill()
        ended.wait()
        names = [s["name"] for s in json.loads(self.run_it("status", "--json")[1])["sessions"]]
        self.assertEqual(sorted(names), ["firm-workstream", "moved-workstream", "own-workstream"])


class PrivateOnly(Case):
    """Work has more left, but may not take it."""
    def setUp(self):
        super().setUp()
        self.list.write_text(LIST + "private-only folder ~/mine\n")
        self.reading("private", 50, 90)
        self.reading("work", 0, 0)

    def test_goes_to_private(self):
        self.assertEqual(self.pick(self.mine)[1]["account"], "private")
        self.assertEqual(self.pick(self.firm)[1]["account"], "work")

    def test_never_starts_on_work(self):
        code, out, err = self.run_it("start", self.mine, "--name", "own-01", "--account", "work", "--", "go on")
        self.assertEqual(code, 2)
        self.assertIn("private only", out + err)
        self.assertFalse(Path(f"{self.claude}.log").exists())

    def test_waits_for_private(self):
        self.reading("private", 100, 90, ago=0)
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["wait_for"]), (75, "private"))


class Start(Case):
    def setUp(self):
        super().setUp()
        self.reading("private", 10, 40)
        self.reading("work", 10, 90)
        self.brief = self.firm / "now.md"
        self.brief.write_text("made up")

    def start(self, folder, *args, prompt="do it", name="new-01", **env):
        code, out, err = self.run_it("start", folder, "--name", name, *args, "--", prompt, **env)
        return code, out + err

    def called(self):
        log = Path(f"{self.claude}.log")
        if not log.exists():
            return None
        lines = log.read_text().splitlines()
        env = dict(line[4:].split("=", 1) for line in lines if line.startswith("env:") and "=" in line)
        return lines[0], [line[4:] for line in lines if line.startswith("arg:")], env

    def test_on_private(self):
        code, out = self.start(self.mine, "--model", "opus", CLAUDE_CONFIG_DIR=str(self.config["work"]))
        self.assertEqual(code, 0, out)
        cwd, args, env = self.called()
        self.assertEqual((cwd, args), (str(self.mine), ["--bg", "--name", "new-01", "--model", "opus", "--", "do it"]))
        self.assertNotIn("CLAUDE_CONFIG_DIR", env)
        job = next((self.config["private"] / "jobs").iterdir()).name
        for text in "private: new-01", f"look at it: claude attach {job}":
            self.assertIn(text, out)

    def test_on_work(self):
        code, out = self.start(self.firm, prompt=f"Read {self.brief}")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.called()[2]["CLAUDE_CONFIG_DIR"], str(self.config["work"]))
        self.assertIn("CLAUDE_CONFIG_DIR=~/.claude-work claude attach ", out)

    def test_only_named_variables_go_along(self):
        tools = [self.home / f for f in (".local/bin", ".cargo/bin", "mine/bin", "mine/.venv/bin", "loose/bin", ".claude/guard",
                                         ".local/share/mise/installs/node/9/bin", ".local/share/mise/shims", ".wt/bin")]
        for folder in tools:
            folder.mkdir(parents=True, exist_ok=True)
        (self.home / ".wt/.git").mkdir()
        path = [*map(str, tools), "bin", "", ".", "/tmp/x", f"{self.home}/bin", "/usr/bin", "/bin", "/usr/bin"]
        kept = {"USER": "u", "LANG": "l", "LC_ALL": "C", "TERM": "t", "SHELL": "/bin/zsh", "SSH_AUTH_SOCK": "/s", "TMPDIR": "/t"}
        kept.update({"CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDE_CODE_SESSION_ATTENDED": "0", "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS": "0",
                     "CLAUDE_CODE_LAUNCHED_BY_SESSION_IDS": "46cffd61-c0de,1234abcd"})
        others = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_CODE_STARTER_UNKNOWN": "1", "CLAUDE_JOB_DIR": "/jobs/x",
                  "CLAUDE_CODE_STARTER_MAY_HOLD_CONNECTOR_FILE": "/some/project/file", "CLAUDE_CODE_MESSAGING_TOKEN": "secret-3", "AI_AGENT": "a", "PWD": "/caller",
                  "ANTHROPIC_API_KEY": "secret-1", "SHOP_DATABASE_PASSWORD": "secret-2", "NODE_OPTIONS": "x", "DYLD_INSERT_LIBRARIES": "x"}
        with at(self.mine):
            code, out = self.start(self.mine, **{**others, **kept, "PATH": ":".join(path)})
        self.assertEqual(code, 0, out)
        self.assertNotIn("secret", out)
        env = self.called()[2]
        for own_of_the_shell in "PWD", "SHLVL", "_", "OLDPWD", "__CF_USER_TEXT_ENCODING":
            env.pop(own_of_the_shell, None)
        wanted = ":".join(str(self.home / f) for f in (".local/bin", ".cargo/bin", ".local/share/mise/shims", "bin")) + ":/usr/bin:/bin"
        self.assertEqual(env, {**kept, "HOME": str(self.home), "PATH": wanted})

    def test_nothing_waits_in_its_input(self):
        with tempfile.TemporaryFile() as typed:
            typed.write(b"typed")
            typed.seek(0)
            before = os.dup(0)
            os.dup2(typed.fileno(), 0)
            try:
                self.start(self.mine)
            finally:
                os.dup2(before, 0)
                os.close(before)
        self.assertIn("stdin:\n", Path(f"{self.claude}.log").read_text())

    def test_account_chooses_among_the_allowed(self):
        code, out = self.start(self.mine, "--account", "work")
        self.assertEqual(code, 0, out)
        self.assertIn("CLAUDE_CONFIG_DIR", self.called()[2])

    def test_account_cannot_open_a_closed_folder(self):
        code, out = self.start(self.firm, "--account", "private", prompt=f"Read {self.brief}")
        self.assertEqual((code, self.called()), (2, None))
        self.assertIn("work only", out)

    def test_untrusted_starts_nothing(self):
        self.trust("work")
        code, out = self.start(self.mine, "--account", "work")
        self.assertEqual((code, self.called()), (2, None))
        self.assertIn("cd ~/mine && CLAUDE_CONFIG_DIR=~/.claude-work claude", out)
        self.assertEqual(json.loads((self.config["work"] / ".claude.json").read_text()), {"projects": {}})
        self.reading("private", 97, 97, ago=0)  # work would be first
        code, out = self.start(self.mine)
        self.assertEqual(code, 0, out)
        self.assertNotIn("CLAUDE_CONFIG_DIR", self.called()[2])

    def test_no_room_starts_nothing(self):
        for name in "private", "work":
            self.reading(name, 99, 40, ago=0)
        self.assertEqual((self.start(self.mine)[0], self.called()), (75, None))

    def test_a_session_may_hand_over_from_and_to_any_folder(self):
        for on in {}, {"CLAUDE_CONFIG_DIR": str(self.config["work"])}:
            for here, there, account in (self.mine, self.firm, "work"), (self.firm, self.mine, "private"):
                with self.subTest(on=on, there=there), at(here):
                    code, out = self.start(there, prompt="any words, @~/firm/app/now.md", CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="s", **on)
                    self.assertEqual((code, out.split(":")[0]), (0, account), out)

    def test_a_failed_start(self):
        self.claude.write_text("#!/bin/sh\necho broken >&2\nexit 1\n")
        code, out = self.start(self.mine)
        self.assertEqual(code, 2)
        self.assertIn("broken", out)

    def test_a_start_without_a_session(self):
        for text in "Not logged in", "":
            self.claude.write_text(f"#!/bin/sh\necho '{text}'\n")
            code, out = self.start(self.mine)
            self.assertEqual(code, 2)
            self.assertIn(text or "said nothing", out)
            self.assertNotIn("look at it", out)

    def test_another_session_does_not_count(self):
        old = self.config["private"] / "jobs/00000000/state.json"
        old.parent.mkdir(parents=True)
        old.write_text('{"name": "new-01"}')
        self.claude.write_text('#!/bin/sh\nmkdir -p "$HOME/.claude/jobs/11111111"\n'
                               'echo \'{"name": "other-01"}\' > "$HOME/.claude/jobs/11111111/state.json"\n')
        self.assertEqual(self.start(self.mine)[0], 2)

    def test_a_session_that_shows_up_late_and_output_kept_open(self):
        self.claude.write_text('#!/bin/sh\n(sleep 0.3; mkdir -p "$HOME/.claude/sessions"; echo \'{"kind": "bg", "name": "new-01", '
                               '"jobId": "22222222"}\' > "$HOME/.claude/sessions/7.json"; sleep 5) &\n')
        began = time.time()
        with mock.patch.object(account, "PATIENCE", 4):
            code, out = self.start(self.mine)
        self.assertEqual(code, 0, out)
        self.assertIn("attach 22222222", out)
        self.assertLess(time.time() - began, 4)

    def slow_mac(self, said, after=None):
        """Seconds waited, in made-up time; the session's file comes after so many."""
        waited = [0]

        def sleep(seconds):
            waited[0] += seconds
            if after is not None and waited[0] >= after:
                job = self.config["private"] / "jobs/33333333/state.json"
                job.parent.mkdir(parents=True, exist_ok=True)
                job.write_text('{"name": "new-01"}')

        self.claude.write_text(f"#!/bin/sh\necho '{said}'\n")
        with mock.patch.object(account, "PATIENCE", 10), mock.patch.object(account, "sleep", sleep), \
                mock.patch.object(account, "ticks", lambda: waited[0]):
            code, out = self.start(self.mine)
        return code, out, waited[0]

    def test_a_slow_mac_gets_a_minute_once_there_is_an_id(self):
        code, out, waited = self.slow_mac("backgrounded 33333333", after=50)
        self.assertEqual((code, round(waited)), (0, 50), out)
        self.assertIn("attach 33333333", out)

    def test_an_id_without_a_session_may_still_be_running(self):
        code, out, waited = self.slow_mac("backgrounded 33333333")
        self.assertEqual((code, round(waited)), (3, 60), out)
        self.assertIn("33333333 may be running, look before you start again", out)
        self.assertNotIn("showed up", out)

    def test_without_an_id_it_is_a_failed_start_after_ten_seconds(self):
        code, out, waited = self.slow_mac("Not logged in", after=50)
        self.assertEqual((code, round(waited)), (2, 10), out)
        self.assertIn("Not logged in", out)

    def test_an_empty_prompt(self):
        self.assertEqual((self.start(self.mine, prompt=" ")[0], self.called()), (2, None))

    def test_a_name_that_is_an_option(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_it("start", self.mine, "--name=--bare", "--", "x")
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_it("start", self.mine, "--name", "x", "--model=--bare", "--", "x")


HANDOVER_STAND_IN = """#!/bin/sh
here="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
echo "$1 $2 $3 ${CLAUDE_CONFIG_DIR##*/}" >> "$0.calls"
if [ "$1" = stop ]; then
  [ -e "$0.deaf" ] || for f in $(grep -l "\\"jobId\\": \\"$2\\"" "$here"/sessions/*.json); do kill "$(basename "$f" .json)"; done
  exit 0
fi
[ -e "$0.broken" ] && { echo no network; exit 1; }
for a; do last=$a; done
printf %s "$last" > "$0.prompt"
sleep 300 > /dev/null 2>&1 &
echo $! >> "$0.pids"
mkdir -p "$here/sessions" "$here/jobs/j$!"
echo "{\\"pid\\": $!, \\"kind\\": \\"bg\\", \\"name\\": \\"$3\\", \\"jobId\\": \\"j$!\\", \\"status\\": \\"busy\\"}" > "$here/sessions/$!.json"
echo "backgrounded"
"""


class Handover(Case):
    """own-07 on work ends itself, own-08 comes after the reset; made-up time, real commits and processes."""
    def setUp(self):
        super().setUp()
        self.claude.write_text(HANDOVER_STAND_IN)
        self.addCleanup(self.end_started)
        self.reading("private", 97, 40, h5_in=3 * HOUR)
        self.reading("work", 96, 40, h5_in=2 * HOUR)
        self.workstream = self.home / "workstreams/own"
        self.workstream.mkdir(parents=True)
        self.git("init", "--quiet")
        self.commit("now.md is up to date")
        self.old = self.session("own-07", "idle")
        self.events, self.told, self.awake, self.slept = [], [], [], 0
        for name, value in {"sleep": self.pass_time, "ticks": lambda: self.time - self.slept, "detach": lambda log: 0,
                            "notify": self.told.append, "stay_awake": lambda: self.awake.append(self.calls())}.items():
            patch = mock.patch.object(account, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def end_started(self):
        with contextlib.suppress(FileNotFoundError):
            for pid in Path(f"{self.claude}.pids").read_text().split():
                subprocess.run(["kill", pid], capture_output=True)

    def pass_time(self, seconds):
        self.time += seconds
        time.sleep(0.02 if seconds < 60 else 0.001)  # for what really dies
        for process in self.processes:
            process.poll()
        for event in [e for e in self.events if e[0]()]:
            self.events.remove(event)
            event[1]()

    def mac_sleeps(self, hours):
        self.time += hours * HOUR
        self.slept += hours * HOUR

    def when(self, condition, action):
        self.events.append((condition, action))

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.workstream), "-c", "user.name=x", "-c", "user.email=x@example.org", *args],
                              check=True, capture_output=True, text=True).stdout

    def commit(self, text):
        self.git("commit", "--quiet", "--allow-empty", "--message", text)

    processes = ()

    def session(self, name, status, on="work"):
        process = subprocess.Popen(["sleep", "300"])
        self.processes = [*self.processes, process]
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        file = self.config[on] / f"sessions/{process.pid}.json"
        file.parent.mkdir(exist_ok=True)
        entry = {"pid": process.pid, "kind": "bg", "name": name, "sessionId": f"id-{name}", "jobId": f"job-{name}"}
        process.now = lambda status: file.write_text(json.dumps({**entry, "status": status}))
        process.now(status)
        return process

    def calls(self, kind=""):
        log = Path(f"{self.claude}.calls")
        return [line for line in log.read_text().splitlines() if line.startswith(kind)] if log.exists() else []

    def takes_over(self, after=1):
        self.when(lambda: len(self.calls("--bg")) >= after, lambda: self.commit("own-08 has taken over"))

    def handover(self, *args, prompt="go on", name="own-08", **env):
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "id-own-07", "CLAUDE_CONFIG_DIR": str(self.config["work"]), **env}
        code, out, err = self.run_it("handover", self.mine, "--name", name, "--workstream", self.workstream, *args, "--", prompt, **env)
        return code, out + err

    def test_it_stops_itself_and_the_successor_comes_two_minutes_after_the_first_reset(self):
        began = []
        self.when(lambda: self.calls("--bg"), lambda: began.append(self.time))
        self.takes_over()
        code, out = self.handover()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.calls(), ["stop job-own-07  .claude-work", "--bg --name own-08 .claude-work"])
        self.assertIsNotNone(self.old.poll())
        self.assertTrue(120 <= began[0] - T0 - 2 * HOUR < 200, began)
        self.assertEqual(len(self.told), 1)
        self.assertIn("own-08 has taken over", self.told[0])

    def test_the_mac_is_kept_awake_before_the_old_session_ends(self):
        self.takes_over()
        self.assertEqual(self.handover()[0], 0)
        self.assertEqual(self.awake, [[]])

    def test_its_old_name(self):
        self.takes_over()
        code, out, err = self.run_it("relay", self.mine, "--name", "own-08", "--direction", self.workstream, "--", "go on", CLAUDECODE="1",
                                     CLAUDE_CODE_SESSION_ID="id-own-07", CLAUDE_CONFIG_DIR=str(self.config["work"]))
        self.assertEqual(code, 0, out + err)

    def test_the_prompt_arrives_as_given(self):
        self.takes_over()
        prompt = """from "own-07"; it's $HOME `x` \\ %s\n--grep="a b" | head -1 *"""
        self.assertEqual(self.handover(prompt=prompt)[0], 0)
        self.assertEqual(Path(f"{self.claude}.prompt").read_text(), prompt)

    def test_a_given_time(self):
        began = []
        self.when(lambda: self.calls("--bg"), lambda: began.append(self.time))
        self.takes_over()
        at = T0 // 60 * 60 + 5 * HOUR
        self.assertEqual(self.handover("--at", time.strftime("%Y-%m-%d %H:%M", time.localtime(at)))[0], 0)
        self.assertTrue(0 <= began[0] - at < 60, began)

    def test_a_time_of_day_is_the_next_one(self):
        day = time.localtime(T0 - HOUR)
        self.assertEqual(account.moment(time.strftime("%H:%M", day)), T0 // 60 * 60 + 23 * HOUR)
        for text in "soon", "25:00", "2020-01-01 10:00":
            code, out = self.handover("--at", text)
            self.assertEqual((code, self.calls()), (2, []), out)

    def test_a_mac_that_slept_past_the_time(self):
        self.when(lambda: self.calls("stop"), lambda: self.mac_sleeps(9))
        self.takes_over()
        self.assertEqual(self.handover()[0], 0)
        self.assertEqual(len(self.calls("--bg")), 1)

    def test_a_mac_that_sleeps_while_the_successor_begins(self):
        def asleep():
            self.mac_sleeps(3)
            self.when(lambda: self.time > woke + 60, lambda: self.commit("own-08 has taken over"))
            woke = self.time
        self.when(lambda: self.calls("--bg"), asleep)
        self.assertEqual(self.handover()[0], 0)
        self.assertEqual(self.calls("stop"), ["stop job-own-07  .claude-work"])

    def test_it_is_not_stopped_in_mid_turn_or_with_work_uncommitted(self):
        self.old.now("busy")
        stopped = []
        self.when(lambda: self.calls("stop"), lambda: stopped.append(self.time))
        (self.workstream / "now.md").write_text("old")
        self.git("add", "now.md")
        self.commit("a file")
        self.when(lambda: self.time > T0 + 100, lambda: (self.workstream / "now.md").write_text("new"))
        self.when(lambda: self.time > T0 + 200, lambda: self.old.now("idle"))
        self.when(lambda: self.time > T0 + 900, lambda: self.git("commit", "--all", "--quiet", "--message", "last"))
        self.takes_over()
        self.assertEqual(self.handover()[0], 0)
        self.assertGreater(stopped[0], T0 + 900)

    def test_uncommitted_work_is_refused_at_once(self):
        (self.workstream / "now.md").write_text("old")
        self.git("add", "now.md")
        code, out = self.handover()
        self.assertEqual((code, self.calls()), (2, []))
        self.assertIn("now.md", out)

    def test_neither_busy_nor_shell_ends_a_turn(self):
        """A worker or a command of its own in the background may run: stopping would end it."""
        self.reading("work", 10, 40, h5_in=3 * HOUR, ago=0)  # room, so the start is now
        for status in "busy", "shell":
            with self.subTest(status):
                self.tearDownSubtest()
                self.old.now(status)
                code, out = self.handover()
                self.assertEqual((code, self.calls(), len(self.told)), (2, [], 1), out)
                self.assertIn(f"({status})", out)
                self.assertIn(f"({status})", self.told[0])

    def test_it_is_stopped_once_idle(self):
        self.old.now("shell")
        stopped = []
        self.when(lambda: self.calls("stop"), lambda: stopped.append(self.time))
        self.when(lambda: self.time > T0 + 900, lambda: self.old.now("idle"))
        self.takes_over()
        self.assertEqual(self.handover()[0], 0)
        self.assertGreater(stopped[0], T0 + 900)

    def test_called_off_before_the_stop(self):
        self.old.now("busy")
        self.when(lambda: self.time > T0 + 60, lambda: self.commit("own-07 goes on without own-08"))
        self.assertEqual((self.handover()[0], self.calls()), (2, []))

    def test_one_still_at_work_at_the_time_goes_on_alone(self):
        self.old.now("busy")
        (self.workstream / "now.md").write_text("old")
        self.git("add", "now.md")
        self.commit("a file")
        self.when(lambda: True, lambda: (self.workstream / "now.md").write_text("new"))
        self.assertEqual(self.handover()[0], 2)
        self.assertEqual(self.calls(), [])
        self.assertIn("own-07", self.told[0])

    def test_one_that_cannot_be_stopped_goes_on_alone(self):
        Path(f"{self.claude}.deaf").touch()
        self.assertEqual(self.handover()[0], 2)
        self.assertEqual(self.calls("--bg"), [])
        self.assertEqual(len(self.told), 1)

    def test_nothing_starts_beside_another(self):
        for text, action in {
            "the old one, opened again": lambda: self.session("own-07", "idle", on="private"),
            "one of the new name": lambda: self.session("own-08", "busy", on="private"),
            "one of the new name that has taken over and ended": lambda: self.commit("own-08 has taken over"),
            "one with another number": lambda: self.commit("own-09 has taken over"),
            "called off": lambda: self.commit("own-07 goes on without own-08"),
        }.items():
            with self.subTest(text):
                self.tearDownSubtest()
                self.when(lambda: self.calls("stop"), action)
                self.assertEqual(self.handover()[0], 2)
                self.assertEqual(self.calls("--bg"), [])
                self.assertEqual(len(self.told), 1)

    def tearDownSubtest(self):
        for process in self.processes:
            process.kill()
            process.wait()
        Path(f"{self.claude}.calls").unlink(missing_ok=True)
        self.time, self.events = T0, []
        self.told.clear()
        self.git("checkout", "--quiet", "--orphan", f"again{len(self.processes)}")
        self.commit("now.md is up to date")
        self.old = self.session("own-07", "idle")

    def test_a_name_used_before_or_running_is_refused(self):
        self.session("own-09", "idle", on="private")
        self.commit("own-08 has taken over")
        self.commit("own-05 goes on without own-06")
        for name in "own-06", "own-07", "own-08", "own-09":
            self.assertEqual((self.handover(name=name)[0], self.calls()), (2, []), name)

    def test_a_failed_start_is_tried_again(self):
        broken = Path(f"{self.claude}.broken")
        broken.touch()
        self.when(lambda: len(self.calls("--bg")) == 2, broken.unlink)
        self.takes_over(after=3)
        code, out = self.handover()
        self.assertEqual((code, len(self.calls("--bg")), len(self.told)), (0, 3, 1), out)

    def test_after_three_tries_it_says_so(self):
        Path(f"{self.claude}.broken").touch()
        code, out = self.handover()
        self.assertEqual((code, len(self.calls("--bg")), len(self.told)), (2, 3, 1))
        self.assertIn("no network", out)
        self.assertIn("own-08", self.told[0])

    def test_a_successor_that_does_not_take_over_is_stopped_before_the_next_try(self):
        self.takes_over(after=2)
        self.assertEqual(self.handover()[0], 0)
        self.assertEqual([c.split()[0] for c in self.calls()], ["stop", "--bg", "stop", "--bg"])
        self.assertEqual(len(account.running("work")), 1)

    def test_a_takeover_just_before_the_stop_does_not_hinder_the_next_try(self):
        stop = account.stop

        def late(on, session):
            if session["name"] == "own-08":
                self.commit("own-08 has taken over")
            stop(on, session)
        with mock.patch.object(account, "stop", late):
            code, out = self.handover()
        self.assertEqual((code, len(self.calls("--bg")), len(account.running("work"))), (0, 2, 1), out)

    def test_a_takeover_counts_only_while_the_successor_runs(self):
        stop = account.stop

        def late(on, session):
            if session["name"] == "own-08":
                self.commit("own-08 has taken over")
                Path(f"{self.claude}.broken").touch()
            stop(on, session)
        with mock.patch.object(account, "stop", late):
            code, out = self.handover()
        self.assertEqual((code, len(self.calls("--bg")), account.running("work")), (2, 3, []), out)
        self.assertIn("nobody goes on", self.told[0])

    def test_a_week_low_but_not_used_up_does_not_hold_it_up(self):
        for name in "private", "work":
            (self.config[name] / "usage/2027-01-15.jsonl").unlink()
        self.reading("private", 99, 96, h5_in=3 * HOUR)
        self.reading("work", 99, 96, h5_in=2 * HOUR)
        began = []
        self.when(lambda: self.calls("--bg"), lambda: began.append(self.time))
        self.takes_over()
        self.assertEqual(self.handover()[0], 0)
        self.assertTrue(120 <= began[0] - T0 - 2 * HOUR < 200, began)

    def test_used_up_with_the_other_account_not_trusted(self):
        self.reading("work", 99, 40, h5_in=2 * HOUR, ago=0)
        self.trust("private")
        self.takes_over()
        code, out = self.handover()
        self.assertEqual((code, len(self.calls("--bg"))), (0, 1), out)

    def test_one_that_cannot_be_stopped_is_the_last_try(self):
        self.when(lambda: self.calls("--bg"), Path(f"{self.claude}.deaf").touch)
        self.assertEqual(self.handover()[0], 2)
        self.assertEqual(len(self.calls("--bg")), 1)

    def test_used_up_again_at_the_time_it_waits_for_the_next_reset(self):
        def used_up():
            for name in "private", "work":
                self.reading(name, 99, 50, h5_in=6 * HOUR, ago=-HOUR)
        began = []
        self.when(lambda: self.calls("stop"), used_up)
        self.when(lambda: self.calls("--bg"), lambda: began.append(self.time))
        self.takes_over()
        self.assertEqual(self.handover()[0], 0)
        self.assertGreater(began[0], T0 + 6 * HOUR)

    def test_only_a_background_session_can_end_itself(self):
        for env in {"CLAUDE_CODE_SESSION_ID": "id-other"}, {"CLAUDE_CODE_SESSION_ID": ""}:
            self.assertEqual((self.handover(**env)[0], self.calls()), (2, []))

    def test_what_start_would_refuse_is_refused_before_the_stop(self):
        self.trust("work")
        self.trust("private")
        self.assertEqual((self.handover()[0], self.calls()), (2, []))
        self.trust("work", self.mine)
        self.assertEqual((self.handover(prompt=" ")[0], self.calls()), (2, []))

    def test_without_a_reading_it_wants_a_time(self):
        for name in "private", "work":
            for log in (self.config[name] / "usage").iterdir():
                log.unlink()
        code, out = self.handover()
        self.assertEqual((code, self.calls()), (2, []))
        self.assertIn("--at", out)

    def test_one_at_a_time_for_a_direction(self):
        with account.waiting(str(self.workstream)):
            code, out = self.handover()
        self.assertEqual((code, self.calls()), (2, []))
        self.assertIn("waits already", out)

    def test_a_fault_of_its_own_is_told_too(self):
        with mock.patch.object(account, "stop", side_effect=OSError("odd")):
            self.assertEqual(self.handover()[0], 2)
        self.assertIn("odd", self.told[0])

    def test_a_fault_in_the_start_is_a_failed_try(self):
        self.takes_over(after=2)
        with mock.patch.object(account, "shows_up", side_effect=[OSError("odd"), "j1"]):
            code, out = self.handover()
        self.assertEqual((code, len(self.calls("--bg"))), (0, 2), out)
        self.assertIn("odd", out)

    def test_in_a_process_of_its_own(self):
        """Real time, real processes, only `claude`, the notification and the clock's start are made up."""
        driver = self.home / "driver.py"
        driver.write_text(f"""import importlib.machinery, importlib.util, sys, time
l = importlib.machinery.SourceFileLoader("a", {str(SCRIPT)!r})
a = importlib.util.module_from_spec(importlib.util.spec_from_loader("a", l))
l.exec_module(a)
began = time.time()
a.HOME, a.now, a.POLL, a.AFTER_RESET = {str(self.home)!r}, lambda: {T0} + time.time() - began, 0.1, 0
a.notify = lambda text: open(a.HOME + "/told", "w").write(text)
sys.exit(a.main())
""")
        for name in "private", "work":
            (self.config[name] / "usage/2027-01-15.jsonl").unlink()
        self.reading("work", 96, 40, h5_in=3, ago=0)
        self.reading("private", 96, 99, ago=0)
        command = [sys.executable, "-B", str(driver), "handover", str(self.mine), "--name", "own-08", "--workstream", str(self.workstream), "--", "x"]
        env = {**self.env, "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "id-own-07", "CLAUDE_CONFIG_DIR": str(self.config["work"])}
        self.old.now("busy")
        first, second = (subprocess.run(command, env=env, capture_output=True, text=True, timeout=30) for _ in range(2))
        self.assertEqual((first.returncode, second.returncode), (0, 2), first.stderr + second.stderr)
        self.assertIn("waits already", second.stderr)
        self.assertEqual(self.calls(), [])
        self.old.now("idle")
        told = self.home / "told"
        for _ in range(200):
            self.old.poll()
            if self.calls("--bg"):
                self.commit("own-08 has taken over")
                break
            time.sleep(0.1)
        for _ in range(100):
            if told.exists() and told.read_text():
                break
            time.sleep(0.1)
        log = next((self.home / ".local/state/claude-account").iterdir()).read_text()
        self.assertEqual(told.read_text() if told.exists() else log, "own-08 has taken over from own-07")
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("work: own-08", log)


class Awake(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_for_as_long_as_the_process_lives(self):
        with mock.patch.object(account.subprocess, "Popen", side_effect=subprocess.Popen) as started:
            account.stay_awake()
        command = started.call_args[0][0]
        self.assertEqual(command, ["/usr/bin/caffeinate", "-i", "-s", "-w", str(os.getpid())])
        found = subprocess.run(["pgrep", "-f", " ".join(command)], capture_output=True, text=True).stdout.split()
        self.assertEqual(len(found), 1)
        os.kill(int(found[0]), 15)


class Detach(Case):
    def test_out_of_reach_of_the_session(self):
        """Claude Code ends the group of a command's shell and all below it by parent."""
        seen, log = self.home / "seen", self.home / "log"
        code = ("import importlib.machinery, importlib.util, os, sys\n"
                f"l = importlib.machinery.SourceFileLoader('a', {str(SCRIPT)!r})\n"
                "a = importlib.util.module_from_spec(importlib.util.spec_from_loader('a', l)); l.exec_module(a)\n"
                f"pid = a.detach(open({str(log)!r}, 'a'))\n"
                "if pid: print(pid); sys.exit()\n"
                "import time; time.sleep(0.5); print('to the log')\n"
                f"open({str(seen)!r}, 'w').write(f'{{os.getpid()}} {{os.getppid()}} {{os.getsid(0)}} {{os.getpgid(0)}}')\n")
        shell = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20, check=True)
        for _ in range(100):
            if seen.exists() and seen.read_text():
                break
            time.sleep(0.1)
        pid, parent, session, group = map(int, seen.read_text().split())
        self.assertEqual((pid, parent), (int(shell.stdout), 1))
        self.assertEqual(session, group)
        self.assertNotEqual(session, os.getsid(0))
        self.assertIn("to the log", log.read_text())


@contextlib.contextmanager
def at(folder):
    before = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(before)


if __name__ == "__main__":
    unittest.main()
