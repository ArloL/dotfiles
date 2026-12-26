"""Made-up accounts, lists, usage and sessions; `claude` is a stand-in that notes how it was called."""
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
either folder ~/mine
neither folder ~/closed
"""
STAND_IN = """#!/bin/sh
{ pwd; for a; do printf 'arg:%s\\n' "$a"; done; env | sed 's/^/env:/'; } > "$0.log"
echo "backgrounded 1234abcd"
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
        (self.home / "stand-in").mkdir()
        self.claude = self.home / "stand-in/claude"
        self.claude.write_text(STAND_IN)
        self.claude.chmod(0o755)
        self.env = {"PATH": f"{self.home}/stand-in:/usr/bin:/bin", "HOME": str(self.home)}
        for name, value in {"HOME": str(self.home), "now": lambda: self.time}.items():
            patch = mock.patch.object(account, name, value)
            patch.start()
            self.addCleanup(patch.stop)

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

    def pick(self, folder, *args):
        code, out, _ = self.run_it("pick", folder, "--json", *args)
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
        self.reading("private", 81, 10, ago=0)
        self.assertEqual(self.pick(self.mine)[1]["account"], "work")

    def test_a_used_up_week_is_no_room(self):
        self.reading("private", 0, 95, d7_in=HOUR)  # 5 an hour, but a direction hands over at 95 %
        self.reading("work", 0, 90, d7_in=100 * HOUR)
        self.assertEqual(self.pick(self.mine)[1]["account"], "work")

    def test_work_only_goes_to_work_whatever_the_usage(self):
        self.reading("private", 0, 0)
        self.reading("work", 50, 90)
        self.assertEqual(self.pick(self.firm)[1]["account"], "work")
        clone = self.repository("elsewhere", "git@github.com:firm/other.git")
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

    def test_unnamed_goes_to_neither_with_the_guards_line(self):
        self.reading("private", 0, 0)
        self.reading("work", 0, 0)
        code, answer = self.pick(self.stranger)
        self.assertEqual((code, answer["account"]), (2, None))
        self.assertIn("either owner github.com/nobody", answer["why"])

    def test_account_only_among_the_allowed_but_without_room_or_reading(self):
        self.reading("private", 95, 10)
        code, answer = self.pick(self.firm, "--account", "private")
        self.assertEqual((code, answer["account"]), (2, None))
        self.assertIn("work only", answer["why"])
        for name in "private", "work":
            self.assertEqual(self.pick(self.mine, "--account", name)[1]["account"], name)

    def test_a_missing_list_or_folder(self):
        self.reading("private", 0, 0)
        self.assertEqual(self.run_it("pick", self.home / "nowhere")[0], 2)
        self.list.unlink()
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["account"]), (2, None))

    def test_a_machine_with_one_account(self):
        self.config["work"].rmdir()
        self.list.unlink()
        self.reading("private", 0, 50)
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["account"]), (0, "private"))
        self.assertNotIn("work", answer["why"])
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
        return process

    def setUp(self):
        super().setUp()
        self.reading("private", 30, 40)
        self.session("private", "own-direction", self.mine)
        self.session("work", "firm-direction", self.firm)
        self.session("work", "moved-direction", self.mine)

    INSIDE = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "id-own-direction"}

    def test_usage_of_both_and_its_age(self):
        code, out, _ = self.run_it("status")
        self.assertEqual(code, 0)
        self.assertIn("70 %", out)
        self.assertIn("60 %", out)
        self.assertIn("read 1 min ago", out)
        self.assertIn("work: no reading yet", out)

    def test_the_owner_sees_all(self):
        out = self.run_it("status")[1]
        for text in "own-direction", "firm-direction", "moved-direction", "~/firm/app", "~/mine":
            self.assertIn(text, out)

    def test_a_session_on_private_sees_no_more_than_work_session(self):
        for args in ["status"], ["status", "--json"]:
            for env in self.INSIDE, {"CLAUDE_CODE_SESSION_ID": "x"}, {**self.INSIDE, "CLAUDE_CONFIG_DIR": "/some/other"}:
                out = self.run_it(*args, **env)[1]
                self.assertIn("work session", out)
                self.assertIn("own-direction", out)
                self.assertIn("moved-direction", out)
                self.assertNotIn("firm", out)

    def test_a_work_only_session_that_went_elsewhere_stays_hidden(self):
        job = self.config["work"] / "jobs/job-moved-direction/state.json"
        job.parent.mkdir(parents=True)
        job.write_text(json.dumps({"cwd": str(self.firm)}))
        self.assertNotIn("moved", self.run_it("status", **self.INSIDE)[1])

    def test_an_unnamed_folder_on_work_and_a_missing_list_hide_too(self):
        self.session("work", "odd-direction", self.stranger)
        self.assertNotIn("odd", self.run_it("status", **self.INSIDE)[1])
        self.list.unlink()
        out = self.run_it("status", **self.INSIDE)[1]
        self.assertNotIn("firm", out)
        self.assertNotIn("moved", out)

    def test_a_folder_for_neither_account(self):
        closed = self.repository("closed/thing", "https://github.com/me/thing.git")
        self.session("work", "closed-direction", closed)
        code, answer = self.pick(closed)
        self.assertEqual((code, answer["account"]), (2, None))
        self.assertIn("neither account", answer["why"])
        self.assertEqual(self.run_it("start", closed, "--name", "x", "--account", "work", "--", "x")[0], 2)
        self.assertFalse(Path(f"{self.claude}.log").exists())
        self.assertNotIn("closed", self.run_it("status", **self.INSIDE)[1])
        self.assertIn("closed-direction", self.run_it("status")[1])

    def test_a_session_on_work_sees_the_names(self):
        out = self.run_it("status", CLAUDECODE="1", CLAUDE_CONFIG_DIR=str(self.config["work"]))[1]
        self.assertIn("firm-direction", out)

    def test_only_running_background_sessions(self):
        self.session("private", "in-a-terminal", self.mine, kind="interactive")
        self.session("private", "number-given-again", self.mine, start="Mon Jan  1 00:00:00 2024")
        ended = self.session("private", "ended", self.mine)
        ended.kill()
        ended.wait()
        names = [s["name"] for s in json.loads(self.run_it("status", "--json")[1])["sessions"]]
        self.assertEqual(sorted(names), ["firm-direction", "moved-direction", "own-direction"])


class Start(Case):
    def setUp(self):
        super().setUp()
        self.reading("private", 10, 40)
        self.reading("work", 10, 90)
        self.trust("private", self.mine)
        self.trust("work", self.mine, self.firm)
        self.brief = self.firm / "now.md"
        self.brief.write_text("made up")

    def trust(self, on, *folders):
        file = self.home / (".claude.json" if on == "private" else ".claude-work/.claude.json")
        file.write_text(json.dumps({"projects": {str(f): {"hasTrustDialogAccepted": True} for f in folders}}))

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
        for text in "private", "new-01", "1234abcd", "claude attach":
            self.assertIn(text, out)

    def test_on_work(self):
        code, out = self.start(self.firm, prompt=f"Read {self.brief}")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.called()[2]["CLAUDE_CONFIG_DIR"], str(self.config["work"]))
        self.assertIn("CLAUDE_CONFIG_DIR=~/.claude-work claude attach new-01", out)

    def test_nothing_of_the_starting_session_goes_along(self):
        own = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_JOB_DIR": "/j", "CLAUDE_PID": "1", "CLAUDE_USAGE_SESSION": "s",
               "CLAUDE_CODE_MESSAGING_TOKEN": "t", "AI_AGENT": "a", "PLANNOTATOR_SESSION_TAG": "s", "ANTHROPIC_API_KEY": "k",
               "CLAUDE_CODE_OAUTH_TOKEN": "t"}
        with at(self.mine):
            code, out = self.start(self.mine, **own, CLAUDE_CODE_CHILD_SESSION="1", CLAUDE_CODE_STARTER_SOMETHING="0", OTHER="kept")
        self.assertEqual(code, 0, out)
        env = self.called()[2]
        self.assertFalse(own.keys() & env.keys())
        self.assertEqual((env["OTHER"], env["CLAUDE_CODE_CHILD_SESSION"], env["CLAUDE_CODE_STARTER_SOMETHING"]), ("kept", "1", "0"))

    def test_account_chooses_among_the_allowed(self):
        code, out = self.start(self.mine, "--account", "work")
        self.assertEqual(code, 0, out)
        self.assertIn("CLAUDE_CONFIG_DIR", self.called()[2])

    def test_account_cannot_open_a_closed_folder(self):
        code, out = self.start(self.firm, "--account", "private", prompt=f"Read {self.brief}")
        self.assertEqual((code, self.called()), (2, None))
        self.assertIn("work only", out)
        self.assertEqual(self.start(self.stranger, "--account", "work")[0], 2)
        self.assertIsNone(self.called())

    def test_untrusted_starts_nothing(self):
        self.trust("private")
        code, out = self.start(self.mine)
        self.assertEqual((code, self.called()), (2, None))
        self.assertIn("trust", out)
        self.assertIn("cd ~/mine && claude", out)
        self.trust("work")
        self.assertIn("cd ~/mine && CLAUDE_CONFIG_DIR=~/.claude-work claude", self.start(self.mine, "--account", "work")[1])
        self.assertIsNone(self.called())
        self.assertEqual(json.loads((self.home / ".claude.json").read_text()), {"projects": {}})

    def test_trust_of_a_folder_holds_below_it(self):
        (self.mine / "part").mkdir()
        self.assertEqual(self.start(self.mine / "part")[0], 0)

    def test_no_room_starts_nothing(self):
        for name in "private", "work":
            self.reading(name, 99, 40, ago=0)
        self.assertEqual((self.start(self.mine)[0], self.called()), (75, None))

    def test_a_session_may_not_do_what_the_guard_refuses_it(self):
        """From private into a work-only folder only `Read PATH`; from work-only nowhere else."""
        inside = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s"}
        with at(self.mine):
            self.assertEqual((self.start(self.firm, prompt="secret plan", **inside)[0], self.called()), (2, None))
        work = {**inside, "CLAUDE_CONFIG_DIR": str(self.config["work"])}
        with at(self.firm):
            self.assertEqual((self.start(self.mine, **work)[0], self.called()), (2, None))
        with at(self.mine):  # where it began isn't known
            self.assertEqual((self.start(self.mine, **work)[0], self.called()), (2, None))
        log = self.config["work"] / "projects/x/s.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"cwd": str(self.firm)}) + "\n")
        with at(self.mine):  # it went elsewhere, but began in the work-only folder
            self.assertEqual((self.start(self.mine, **work)[0], self.called()), (2, None))
            code, out = self.start(self.firm, prompt=f"Read {self.brief}", name="app-01", **inside)
            self.assertEqual(code, 0, out)
        log.write_text(json.dumps({"cwd": str(self.mine)}) + "\n")
        with at(self.mine):  # a session on work that began in a repository for both
            self.assertEqual(self.start(self.mine, **work)[0], 0)

    def test_names_a_session_may_give_in_a_work_only_folder(self):
        inside = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "prompt": f"Read {self.brief}"}
        with at(self.mine):
            for more in ["--model", "opus[1m]"], []:
                for name in "app-01", "work-2", "session-03", "firm":
                    code, out = self.start(self.firm, *more, name=name, **inside)
                    self.assertEqual(code, 0, out)
            Path(f"{self.claude}.log").unlink()
            for name, more in ("secret-plan", []), ("app-1234", []), ("work-01", ["--model", "secret"]):
                code, out = self.start(self.firm, *more, name=name, **inside)
                self.assertEqual((code, self.called()), (2, None))
                self.assertIn("a word of the folder's path", out)
        self.assertEqual(self.start(self.firm, name="as-i-like", prompt="anything")[0], 0)  # the owner in a terminal

    def test_a_prompt_the_new_session_would_be_refused(self):
        self.assertEqual((self.start(self.mine, prompt="look at @~/firm/app/now.md")[0], self.called()), (2, None))

    def test_a_failed_start(self):
        self.claude.write_text("#!/bin/sh\necho broken >&2\nexit 1\n")
        code, out = self.start(self.mine)
        self.assertEqual(code, 2)
        self.assertIn("broken", out)

    def test_a_name_that_is_an_option(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_it("start", self.mine, "--name=--bare", "--", "x")
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_it("start", self.mine, "--name", "x", "--model=--bare", "--", "x")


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
