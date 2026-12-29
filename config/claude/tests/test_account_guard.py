import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "account_guard.py"
SETTINGS = SCRIPT.parents[2] / "claude/settings.json"
spec = importlib.util.spec_from_file_location("account_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

# invented names; the lines from "either folder" on mean nothing any more, but older lists hold them
LIST = """
# a comment
work-only folder ~/Code/acme
work-only owner github.com/Acme-Corp
work-only owner git.acme.example
either owner github.com/someone
either unnamed
either folder ~/Code/diary
either clones ~/Code/trove
neither folder ~/Code/closed
may-read owner github.com/acme-corp from ~/Code/own
something else
private-only folder ~/Code/letters
private-only owner github.com/just-me
"""


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name).resolve() / "home"
        self.work = self.home / ".claude-work"
        self.work.mkdir(parents=True)
        self.list = self.home / "list"
        self.list.write_text(LIST)
        self.app = self.repo("Code/acme/app")
        self.far = self.repo("Code/far", "https://github.com/stranger/far", "git@github.com:acme-corp/far.git")
        self.own = self.repo("Code/own", "https://github.com/someone/own.git")

    def repo(self, path, *remotes):
        folder = self.home / path
        (folder / ".git").mkdir(parents=True)
        (folder / ".git/config").write_text("[core]\n\tbare = false\n" + "".join(
            f'[remote "r{i}"]\n\turl = {url}\n' for i, url in enumerate(remotes)))
        return folder

    def folder(self, path):
        folder = self.home / path
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def worktree(self, repo, path):
        folder, gitdir = self.folder(path), repo / ".git/worktrees" / pathlib.Path(path).name
        gitdir.mkdir(parents=True)
        (gitdir / "commondir").write_text("../..\n")
        (folder / ".git").write_text(f"gitdir: {gitdir}\n")
        return folder

    def judge(self, opened, account=None, event="UserPromptSubmit", **more):
        env = {"CLAUDE_PROJECT_DIR": str(opened), **({"CLAUDE_CONFIG_DIR": str(account)} if account else {})}
        return guard.judge({"hook_event_name": event, "cwd": str(opened), "prompt": "go on", **more}, env, str(self.list), str(self.home))

    def work_only(self, *folders):
        """Refused on private, with the command for work, and runs on work."""
        for folder in folders:
            with self.subTest(folder=folder):
                for private in None, self.home / ".claude":
                    self.assertIn("CLAUDE_CONFIG_DIR=~/.claude-work claude", self.judge(folder, private) or "let through")
                self.assertIsNone(self.judge(folder, self.work))

    def private_only(self, *folders):
        """Refused on work, with the command for private, and runs on private."""
        for folder in folders:
            with self.subTest(folder=folder):
                self.assertRegex(self.judge(folder, self.work) or "let through", r"is private only\. .*private: cd \S+ && claude$")
                for private in None, self.home / ".claude":
                    self.assertIsNone(self.judge(folder, private))

    def open(self, *folders, **more):
        for folder in folders:
            for account in None, self.work:
                with self.subTest(folder=folder, account=account):
                    self.assertIsNone(self.judge(folder, account, **more))


class Opened(Case):
    def test_work_only_folder(self):
        self.work_only(self.home / "Code/acme", self.app, self.folder("Code/acme/app/src"), self.folder("Code/acme/notes"))

    def test_work_only_owner(self):
        self.work_only(self.far, self.folder("Code/far/src"))

    def test_private_only(self):
        letters, mine = self.repo("Code/letters"), self.repo("Code/mine", "git@github.com:Just-Me/x.git")
        self.private_only(letters, self.folder("Code/letters/2026"), mine, self.worktree(mine, "trees/mine"))
        self.open(self.folder("Code/letters-too"), self.repo("Code/other", "https://github.com/just-me-too/x"))

    def test_on_both_lists(self):
        self.list.write_text("work-only folder ~/Code/acme\nprivate-only folder ~/Code/acme/app\n")
        self.assertIn("work only", self.judge(self.app))
        self.assertIn("private only", self.judge(self.app, self.work))

    def test_the_command_goes_to_the_opened_folder(self):
        self.assertIn("cd ~/Code/far/src && CLAUDE", self.judge(self.folder("Code/far/src")))
        self.assertIn(f"cd '{self.home}/Code/acme/two words' && CLAUDE", self.judge(self.folder("Code/acme/two words")))

    def test_spellings_of_a_remote(self):
        for i, url in enumerate(("https://github.com/ACME-corp/x.git", "https://me:token@github.com/acme-corp/x", "ssh://git@github.com:22/acme-corp/x",
                                 "github.com:acme-corp/x", "https://git.acme.example/any/x", "git@git.acme.example:x.git")):
            self.work_only(self.repo(f"r{i}", url))
        for i, url in enumerate(("https://github.com/acme-corporation/x", "https://github.com/me/acme-corp", "https://example.com/github.com/acme-corp/x",
                                 "/srv/acme-corp/x")):
            self.open(self.repo(f"o{i}", url))

    def test_push_url(self):
        repo = self.repo("fork", "https://github.com/someone/x")
        with (repo / ".git/config").open("a") as config:
            config.write("\tpushurl = git@github.com:acme-corp/x\n")
        self.work_only(repo)

    def test_worktrees(self):
        self.work_only(self.worktree(self.app, "trees/app"), self.worktree(self.far, "trees/far"))
        self.open(self.worktree(self.own, "trees/own"))

    def test_link_and_case(self):
        (self.home / "link").symlink_to(self.app)
        self.work_only(self.home / "link", str(self.home / "Code/ACME/app"))

    def test_what_no_work_only_line_names(self):
        self.open(self.own, self.home, self.folder("Code/acme-too"), self.folder("Code/closed"), self.home / "gone",
                  self.repo("Code/diary"), self.repo("Code/stray", "https://github.com/stranger/x"))

    def test_the_list_of_the_other_mac(self):
        self.list.write_text("work-only folder ~/Code/acme\nwork-only owner github.com/acme-corp\neither owner github.com/someone\neither unnamed\n")
        self.work_only(self.app, self.far)
        self.open(self.own, self.home)


class Elsewhere(Case):
    def test_reading_and_searching_a_work_only_folder(self):
        self.open(self.own, prompt=f"look at @{self.app}/now.md")
        for event in "PreToolUse", "PreCompact", "PreSkillShellCommand", "SessionStart", None:
            for command in f"rg x {self.app}", "gh repo view acme-corp/far", "git clone git@github.com:acme-corp/far":
                self.open(self.own, self.app, event=event, tool_name="Bash", tool_input={"command": command})

    def test_after_cd(self):
        self.open(self.own, cwd=str(self.app))
        self.assertIsNotNone(self.judge(self.app, cwd=str(self.own)))

    def test_without_the_variable_cwd_counts(self):
        event = {"hook_event_name": "UserPromptSubmit", "cwd": str(self.app)}
        self.assertIsNotNone(guard.judge(event, {}, str(self.list), str(self.home)))

    def test_another_configuration_is_not_private(self):
        self.assertIsNone(self.judge(self.app, self.home / "trial"))
        self.assertIsNone(self.judge(self.repo("Code/letters"), self.home / "trial"))


class Hook(Case):
    """The command in settings.json, with the script linked into a made-up $HOME."""
    def setUp(self):
        super().setUp()
        self.hooks = json.loads(SETTINGS.read_text())["hooks"]
        [entry] = self.hooks["UserPromptSubmit"]
        [self.hook] = entry["hooks"]
        self.script = self.folder(".config/claude") / "account_guard.py"
        # the real one asks the system, not $HOME, for the home folder
        self.script.write_text(SCRIPT.read_text().replace("pwd.getpwuid(os.getuid()).pw_dir", repr(str(self.home))))
        self.list = self.folder(".local/share/claude-accounts") / "list"
        self.list.write_text(LIST)

    def run_hook(self, opened, given=None, command=None, **env):
        given = json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": str(opened), "prompt": "x"}) if given is None else given
        ended = subprocess.run(["/bin/sh", "-c", command or self.hook["command"]], input=given, capture_output=True, text=True,
                               env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", "CLAUDE_PROJECT_DIR": str(opened), **env})
        return ended.returncode, ended.stdout, ended.stderr

    def goes_on(self, ended):
        """At most a warning. Exit code 2 would block, and so would a decision."""
        code, out, _ = ended
        self.assertNotEqual(code, 2)
        self.assertNotIn("decision", out)
        return json.loads(out)["systemMessage"] if out else ""

    def test_only_one_and_it_never_blocks_on_failure(self):
        self.assertEqual(json.dumps(self.hooks).count("account_guard.py"), 1)
        self.assertNotIn("onFailure", self.hook)
        self.assertLessEqual(self.hook["timeout"], 10)

    def test_refuses_and_lets_run(self):
        code, out, _ = self.run_hook(self.app)
        answer = json.loads(out)
        self.assertEqual((code, answer["decision"]), (0, "block"))
        self.assertIn("cd ~/Code/acme/app && CLAUDE_CONFIG_DIR=~/.claude-work claude", answer["reason"])
        self.assertEqual(self.run_hook(self.app, CLAUDE_CONFIG_DIR=str(self.work)), (0, "", ""))
        self.assertEqual(self.run_hook(self.own), (0, "", ""))
        code, out, _ = self.run_hook(self.folder("Code/letters"), CLAUDE_CONFIG_DIR=str(self.work))
        self.assertEqual((code, json.loads(out)["decision"]), (0, "block"))

    def test_list_missing(self):
        self.list.unlink()
        self.assertIn("list", self.goes_on(self.run_hook(self.app)))
        self.work.rmdir()  # a machine with one account
        self.assertEqual(self.run_hook(self.app), (0, "", ""))

    def test_list_broken(self):
        self.list.write_bytes(b"\xff\xfe\0")
        self.assertIn("list", self.goes_on(self.run_hook(self.app)))
        self.list.unlink()
        self.list.mkdir()
        self.assertIn("list", self.goes_on(self.run_hook(self.app)))
        self.list.rmdir()
        self.list.write_text("nonsense\nwork-only\nwork-only folder acme\n")
        self.assertEqual(self.goes_on(self.run_hook(self.app)), "")

    def test_odd_input(self):
        for given in "", "no json", "[]", "null", '{"hook_event_name": "UserPromptSubmit", "cwd": 7}':
            with self.subTest(given):
                self.goes_on(self.run_hook("", given))

    def test_script_missing_or_crashing(self):
        self.script.write_text("import sys\nsys.exit(2)\n")
        self.goes_on(self.run_hook(self.app))
        self.script.write_text("nonsense nonsense")
        self.goes_on(self.run_hook(self.app))
        self.script.unlink()
        self.assertEqual(self.run_hook(self.app), (0, "", ""))

    def test_python_missing(self):
        command = self.hook["command"].replace("/opt/homebrew/bin/python3", "/none/a").replace("/usr/bin/python3", "/none/b")
        self.assertNotEqual(command, self.hook["command"])
        self.assertEqual(self.run_hook(self.app, command=command, PATH="/none"), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
