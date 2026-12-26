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
        self.reading("work", 90, 10, h5_in=2 * HOUR)
        code, answer = self.pick(self.firm)
        self.assertEqual((code, answer["account"], answer["wait_for"], answer["wait_until"]), (75, None, "work", T0 + 2 * HOUR))

    def test_no_room_names_the_first_to_have_some(self):
        self.reading("private", 90, 99, h5_in=HOUR, d7_in=50 * HOUR)  # the week counts
        self.reading("work", 90, 10, h5_in=3 * HOUR)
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

    def test_a_missing_list_or_folder(self):
        self.reading("private", 0, 0)
        self.assertEqual(self.run_it("pick", self.home / "nowhere")[0], 2)
        self.list.unlink()
        code, answer = self.pick(self.mine)
        self.assertEqual((code, answer["account"]), (2, None))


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


if __name__ == "__main__":
    unittest.main()
