import importlib.util
import io
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "account_guard.py"
spec = importlib.util.spec_from_file_location("account_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

LIST = """
# invented names
work-only folder ~/Code/acme
work-only owner github.com/Acme-Corp
work-only owner git.acme.example
either owner github.com/someone
either folder ~/Code/diary
either folder ~/Code/fork
either folder ~/plans
neither folder ~/Code/closed
either clones ~/Code/trove
"""
WORK = "~/.claude-work"


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/var/tmp")  # not in /tmp, the default on Linux, as a test searches that
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name).resolve()
        self.home = root / "home"
        self.scratch = root / "scratch"
        self.scratch.mkdir()
        self.app = self.repo("Code/acme/app")
        self.own = self.repo("Code/own", "https://github.com/someone/own.git")
        self.diary = self.repo("Code/diary")
        self.far = self.repo("Code/far", "git@github.com:acme-corp/far.git")
        self.stray = self.repo("Code/stray", "https://github.com/stranger/stray.git")
        self.loose = self.repo("Code/loose")
        (self.home / "Code/folder").mkdir()
        (self.home / "notes").mkdir()
        (self.app / "now.md").write_text("x")
        self.list = root / "list"
        self.list.write_text(LIST)

    def repo(self, path, *remotes):
        folder = self.home / path
        (folder / ".git").mkdir(parents=True)
        (folder / ".git/HEAD").write_text("ref: refs/heads/main\n")
        (folder / ".git/config").write_text("[core]\n\tbare = false\n" + "".join(
            f'[remote "r{i}"]\n\turl = {url}\n' for i, url in enumerate(remotes)))
        return folder

    def worktree(self, repo, path):
        folder = self.home / path
        folder.mkdir(parents=True)
        gitdir = repo / ".git/worktrees/w"
        gitdir.mkdir(parents=True)
        (gitdir / "commondir").write_text("../..\n")
        (folder / ".git").write_text(f"gitdir: {gitdir}\n")
        return folder

    def judge(self, event, start, account=None, cwd=None, transcript=None):
        event = {"session_id": "11111111-aaaa", **event}
        env = {"CLAUDE_PROJECT_DIR": str(start)}
        if account:
            env["CLAUDE_CONFIG_DIR"] = account.replace("~", str(self.home))
        event = {"cwd": str(cwd or start), **event}
        if transcript:
            event["transcript_path"] = str(transcript)
        return guard.judge(event, env, str(self.list), home=str(self.home), temps=[str(self.scratch)])

    def prompt(self, start, account=None, text="go on", **more):
        return self.judge({"hook_event_name": "UserPromptSubmit", "prompt": text}, start, account, **more)

    def tool(self, name, start=None, account=None, cwd=None, **given):
        return self.judge({"hook_event_name": "PreToolUse", "tool_name": name, "tool_input": given},
                          start or self.own, account, cwd)

    def bash(self, command, start=None, account=None, cwd=None):
        return self.tool("Bash", start, account, cwd, command=command)

    def refused(self, answer, *parts):
        self.assertIsNotNone(answer, "was let through")
        self.assertLess(len(answer), 600)
        for part in parts:
            self.assertIn(part, answer)

    def allowed(self, answer):
        self.assertIsNone(answer)

    def all_refused(self, commands, **more):
        for command in commands:
            with self.subTest(command):
                self.refused(self.bash(command, **more))

    def all_allowed(self, commands, **more):
        for command in commands:
            with self.subTest(command):
                self.allowed(self.bash(command, **more))


class Accounts(Case):
    def test_known(self):
        self.allowed(self.prompt(self.own))
        self.allowed(self.prompt(self.own, "~/.claude"))
        self.allowed(self.prompt(self.own, WORK))

    def test_unknown(self):
        self.refused(self.prompt(self.own, "~/.claude-third"), "account")
        self.refused(self.bash("ls", account="~/.claude-third"))


class Folders(Case):
    def test_work_only_folder(self):
        self.refused(self.prompt(self.app), "work only", ".claude-work")
        self.allowed(self.prompt(self.app, WORK))
        self.refused(self.prompt(self.home / "Code/acme"))

    def test_work_only_owner(self):
        self.refused(self.prompt(self.far))
        self.allowed(self.prompt(self.far, WORK))

    def test_either(self):
        for repo in self.own, self.diary:
            self.allowed(self.prompt(repo))
            self.allowed(self.prompt(repo, WORK))

    def test_not_named(self):
        for account in None, WORK:
            self.refused(self.prompt(self.stray, account), "either owner github.com/stranger", str(self.list))
            self.refused(self.prompt(self.loose, account), "either folder ~/Code/loose")

    def test_temporary_repository_without_a_remote(self):
        def temporary(name, *remotes):
            repo = self.repo(name, *remotes)
            return repo.rename(self.scratch / name)

        for account in None, WORK:
            self.allowed(self.prompt(temporary(f"a{account and 1}"), account))
            self.refused(self.prompt(temporary(f"b{account and 1}", "https://github.com/stranger/x"), account), "stranger")
        self.allowed(self.prompt(temporary("c", "https://github.com/someone/x")))
        self.refused(self.prompt(temporary("d", "https://github.com/Acme-Corp/x")), "work only")
        self.refused(self.prompt(temporary("e", str(self.app))), "work only")
        self.allowed(self.bash("claude -p x", cwd=temporary("f")))
        for name, main, refusal in ("w1", self.loose, "not named"), ("w2", self.app, "work only"):
            tree = self.worktree(main, "trees/" + name).rename(self.scratch / name)
            self.refused(self.prompt(tree), refusal)
        self.refused(self.prompt(self.worktree(temporary("g"), "trees/g")), "not named")

    def test_no_repository(self):
        self.allowed(self.prompt(self.home / "Code/folder"))
        self.allowed(self.prompt(self.home))

    def test_stricter_remote_wins(self):
        both = self.repo("Code/both", "https://github.com/someone/x", "https://github.com/Acme-Corp/x")
        self.refused(self.prompt(both), "work only")
        mixed = self.repo("Code/mixed", "https://github.com/someone/x", "https://github.com/stranger/x")
        self.refused(self.prompt(mixed), "stranger")

    def test_folder_line_settles_a_foreign_remote_but_not_a_work_one(self):
        self.allowed(self.prompt(self.repo("Code/fork", "https://github.com/stranger/x")))
        self.refused(self.prompt(self.repo("plans/x", "https://github.com/Acme-Corp/x")))
        self.allowed(self.prompt(self.repo("plans/y")))
        self.refused(self.prompt(self.repo("plans/z", "https://github.com/stranger/x")))

    def test_clones(self):
        for i, urls in enumerate((("https://github.com/stranger/x",), ("git@github.com:stranger/x.git", "https://GitHub.com/other/x"))):
            clone = self.repo(f"Code/trove/deep/x{i}", *urls)
            for account in None, WORK:
                self.allowed(self.prompt(clone, account))
            self.allowed(self.bash(f"cat {clone}/README.md; grep -r x ~/Code/trove"))
        self.allowed(self.prompt(self.worktree(clone, "trees/x1")))
        self.allowed(self.prompt(self.home / "Code/trove"))

    def test_clones_that_are_refused(self):
        for i, urls in enumerate(((), ("https://gitlab.com/stranger/x",), ("https://github.com/stranger/x", "https://gitlab.com/a/x"),
                                  ("https://github.com.evil.example/a/x",), (str(self.stray),))):
            self.refused(self.prompt(self.repo(f"Code/trove/y{i}", *urls)), "not named")
        self.refused(self.prompt(self.repo("Code/trove", "https://github.com/stranger/x")), "not named")
        self.refused(self.prompt(self.repo("Code/troves/x", "https://github.com/stranger/x")), "not named")

    def test_clones_stay_work_only_or_closed(self):
        self.refused(self.prompt(self.repo("Code/trove/z", "https://github.com/stranger/x", "https://github.com/Acme-Corp/x")), "work only")
        self.list.write_text(LIST + "either clones ~/Code/acme\neither clones ~/Code/closed\n")
        self.refused(self.prompt(self.repo("Code/acme/pub", "https://github.com/stranger/x")), "work only")
        self.refused(self.prompt(self.repo("Code/closed/pub", "https://github.com/stranger/x")), "neither")
        for line in "work-only clones ~/Code/x", "neither clones ~/Code/x", "either clones github.com/x":
            self.list.write_text(LIST + line)
            self.refused(self.prompt(self.own), "broken")

    def test_remote_spellings(self):
        for i, url in enumerate(("ssh://git@github.com:22/Acme-Corp/x.git", "HTTPS://user:pw@GitHub.com/acme-corp/x",
                                 "git.acme.example:x.git", str(self.app))):
            self.refused(self.prompt(self.repo(f"Code/s{i}", url)), "work only")

    def test_worktree(self):
        self.refused(self.prompt(self.worktree(self.app, "trees/app")), "work only")
        self.allowed(self.prompt(self.worktree(self.own, "trees/own")))

    def test_symlink_and_case(self):
        link = self.home / "Code/link"
        link.symlink_to(self.app)
        self.refused(self.prompt(link))
        self.refused(self.tool("Read", file_path=str(link / "now.md")))
        self.refused(self.tool("Read", file_path=str(self.home / "code/ACME/app/now.md")))

    def test_neighbour_with_the_same_beginning(self):
        self.allowed(self.tool("Read", file_path=str(self.home / "Code/acme-notes.md")))

    def test_resumed_elsewhere(self):
        old = self.scratch / "t.jsonl"
        old.write_text(json.dumps({"type": "user", "cwd": str(self.app)}) + "\n")
        self.refused(self.prompt(self.own, transcript=old))
        old.write_text(json.dumps({"type": "user", "cwd": str(self.own)}) + "\n")
        self.allowed(self.prompt(self.own, transcript=old))

    def test_compaction_sends_the_conversation_too(self):
        self.refused(self.judge({"hook_event_name": "PreCompact", "trigger": "manual"}, self.app), "work only")
        self.allowed(self.judge({"hook_event_name": "PreCompact", "trigger": "auto"}, self.own))

    def test_after_the_session_moved_into_a_closed_folder(self):
        for folder, word in (self.app, "work only"), (self.home / "Code/closed", "neither"):
            folder.mkdir(exist_ok=True)
            self.refused(self.prompt(self.own, cwd=folder), word)
            self.refused(self.tool("WebSearch", cwd=folder, query="x"), word)
            self.refused(self.tool("Read", cwd=folder, file_path=str(self.own / "a")), word)
        self.allowed(self.prompt(self.app, WORK, cwd=self.own))

    def test_attachments(self):
        def attach(path):
            return self.judge({"hook_event_name": "UserPromptSubmit", "prompt": "x", "attachments": [{"file_path": str(path)}]}, self.own)

        self.refused(attach(self.app / "now.md"), "work only")
        self.allowed(attach(self.own / "a"))

    def test_mention_in_a_prompt_reads_the_file(self):
        self.refused(self.prompt(self.own, text="see @~/Code/acme/app/now.md"))
        self.refused(self.prompt(self.own, text='see @"../acme/app/now.md"'))
        self.allowed(self.prompt(self.own, text="see ~/Code/acme/app/now.md, mail a@acme.example"))
        self.allowed(self.prompt(self.own, text="see @README.md"))


class Tools(Case):
    def test_files(self):
        now = str(self.app / "now.md")
        for account in None, WORK:
            for name in "Read", "Write", "Edit", "NotebookEdit":
                self.refused(self.tool(name, account=account, file_path=now, notebook_path=now), "work only")
        self.allowed(self.tool("Read", file_path=str(self.diary / "a")))
        self.refused(self.tool("Read", file_path=str(self.stray / "a")), "stranger")
        self.allowed(self.tool("Write", file_path=str(self.own / "a"), content=now))
        self.allowed(self.tool("Read", self.app, WORK, file_path=now))

    def test_transcripts_of_a_work_only_folder(self):
        slug = guard.slug(str(self.app))
        self.refused(self.tool("Read", file_path=str(self.home / ".claude/projects" / slug / "a.jsonl")))

    def test_task_output_of_a_work_only_session(self):
        root, app = "/private/tmp/claude-501/", guard.slug(str(self.app))
        log = self.home / ".claude-work/projects/of-far/33333333-cccc.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"cwd": str(self.far)}) + "\n")
        for path in f"{root}{app}/s/tasks/a.output", f"{root[8:]}{app}/s/scratchpad/x", f"{root}of-far/33333333-cccc/tasks/a.output":
            for account in None, WORK:
                self.refused(self.tool("Read", account=account, file_path=path), "work only")
                self.refused(self.bash(f"tail -5 {path}", account=account), "work only")
            self.allowed(self.tool("Read", self.app, WORK, file_path=path))
            self.allowed(self.tool("Write", self.app, WORK, file_path=path))
        self.all_allowed((f"cat {root}*/*/tasks/a.output", "grep -r x /tmp"))
        for path in f"{root}{guard.slug(str(self.own))}/s/tasks/a.output", f"{root}of-own/44/tasks/a", f"{root}x":
            self.allowed(self.tool("Read", file_path=path))

    def test_search(self):
        code = str(self.home / "Code")
        self.refused(self.tool("Grep", pattern="x", path=code))
        self.refused(self.tool("Grep", pattern="x", cwd=self.home / "Code"))
        self.refused(self.tool("Glob", pattern="**/*.md", path=code))
        self.refused(self.tool("Glob", pattern=code + "/*/app/*"))
        self.allowed(self.tool("Glob", pattern="*.md", path=code))
        self.allowed(self.tool("Glob", pattern="**/*.md"))
        self.allowed(self.tool("Grep", pattern="Code/acme", path=str(self.diary)))

    def test_patterns_from_above(self):
        self.list.write_text(LIST.replace("neither folder ~/Code/closed", ""))
        for name in "far", "loose", "stray":
            shutil.rmtree(self.home / "Code" / name)
        self.refused(self.tool("Glob", pattern="Code/**/now.md", path=str(self.home)), "acme")
        self.refused(self.tool("Glob", pattern="**/app/*", path=str(self.home / "Code")), "acme")
        self.allowed(self.tool("Glob", pattern="Code/diary/**", path=str(self.home)))

    def test_pattern_that_meets_a_repository_outside_the_listed_folders(self):
        self.repo("other/deep", "https://github.com/Acme-Corp/deep")
        self.repo("more/strange", "https://github.com/stranger/x")
        self.refused(self.bash("cat ~/other/*/README.md"), "work only")
        self.refused(self.bash("cat ~/more/str*/README.md"), "not named")
        self.allowed(self.bash("cat ~/more/x*/README.md"))
        self.allowed(self.bash("cat ~/other/*/README.md", self.app, WORK))

    def test_search_of_all_transcripts(self):
        projects = self.home / ".claude/projects"
        (projects / guard.slug(str(self.own))).mkdir(parents=True)
        self.allowed(self.bash("grep -r x ~/.claude/projects"))
        (projects / guard.slug(str(self.app))).mkdir()
        self.refused(self.bash("grep -r x ~/.claude/projects"), "work only")
        self.refused(self.tool("Grep", pattern="x", path=str(projects)), "work only")
        self.allowed(self.bash(f"grep -r x ~/.claude/projects/{guard.slug(str(self.own))}"))

    def test_parent_of_an_unlisted_work_only_repository(self):
        deep = self.repo("other/deep", "https://github.com/Acme-Corp/deep")
        self.refused(self.bash(f"grep -r x {deep.parent}"))

    def test_caches_and_temporary_clones_may_be_unnamed(self):
        for path in ".cache/x", "Library/Caches/x":
            self.allowed(self.bash(f"cat {self.repo(path, 'https://github.com/stranger/x')}/a"))
            self.refused(self.bash(f"cat {self.repo(path + 'y', 'https://github.com/Acme-Corp/x')}/a"))

    def test_enter_and_send(self):
        self.refused(self.tool("EnterWorktree", path=str(self.app)))
        self.refused(self.tool("SendUserFile", files=[str(self.app / "now.md")]))
        self.allowed(self.tool("SendMessage", to="x", message=str(self.app)))
        self.allowed(self.tool("Agent", prompt=f"never read {self.app}"))

    def test_web(self):
        for url in ("https://github.com/Acme-Corp/x", "https://raw.githubusercontent.com/acme-corp/x/main/a",
                    "https://api.github.com/repos/Acme-Corp/x", "https://git.acme.example/x"):
            self.refused(self.tool("WebFetch", url=url, prompt="p"))
            self.refused(self.tool("mcp__browser__navigate", url=url))
        self.allowed(self.tool("WebFetch", url="https://github.com/stranger/x", prompt="p"))
        self.allowed(self.tool("WebFetch", self.app, WORK, url="https://github.com/Acme-Corp/x", prompt="p"))

    def test_cloud(self):
        self.refused(self.tool("Agent", isolation="remote", prompt="clone Acme-Corp/x"))
        self.allowed(self.tool("Agent", isolation="remote", prompt="build it"))
        self.refused(self.tool("RemoteTrigger", action="create", body={"repo": "https://github.com/Acme-Corp/x"}))
        self.allowed(self.tool("RemoteTrigger", action="list"))
        self.refused(self.bash("claude --cloud 'look at Acme-Corp/x'"))
        self.allowed(self.bash("claude --cloud 'look at someone/own'"))

    def test_the_list_is_not_for_sessions(self):
        for start, account in (self.own, None), (self.own, WORK), (self.app, WORK):
            for name in "Write", "Edit":
                self.refused(self.tool(name, start, account, file_path=str(self.list)), "list")
            self.all_refused((f"echo 'either folder ~/x' >> {self.list}", f"sed -i '' 's/a/b/' {self.list}",
                              f"mv a {self.list}", f"cd {self.list.parent} && rm list"), start=start, account=account)
        self.allowed(self.tool("Read", file_path=str(self.list)))


class LeftByWork(Case):
    """What work-only sessions leave in ~/.claude-work."""

    def setUp(self):
        super().setUp()
        self.config = self.home / ".claude-work"
        for name, sid, cwd in (("of-work", "22222222-bbbb", self.app), ("of-far", "33333333-cccc", self.far),
                               ("of-own", "44444444-dddd", self.own), ("of-own", "11111111-aaaa", self.own)):
            self.write(f"projects/{name}/{sid}.jsonl", json.dumps({"cwd": str(cwd), "slug": "calm-" + sid[:4]}) + "\n")
            self.write(f"projects/{name}/{sid}/tool-results/a.txt")
            self.write(f"file-history/{sid}/a@v1")
            self.write(f"plans/calm-{sid[:4]}.md")
            self.write(f"jobs/{sid[:8]}/state.json", json.dumps({"cwd": str(cwd)}))
            self.write(f"jobs/{sid[:8]}/tmp/a")
        for name in ("history.jsonl", "paste-cache/a.txt", "settings.json", ".claude.json", "statusline-latest.json",
                     "usage/a.jsonl", "sessions/1.json", "daemon/roster.json", "something-new"):
            self.write(name)
        self.mine = self.config / "projects/of-own/11111111-aaaa.jsonl"

    def write(self, name, text="x"):
        path = self.config / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read(self, name, account=None, start=None):
        path = str(self.config / name)
        answers = [self.judge({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": given}, start or self.own,
                              account, transcript=self.mine if account and not start else None)
                   for tool, given in (("Read", {"file_path": path}), ("Bash", {"command": f"cat {path}"}))]
        self.assertEqual(answers[0] is None, answers[1] is None, name)
        return answers[0]

    def test_closed(self):
        for account in None, WORK:
            for name in ("history.jsonl", "paste-cache/a.txt", "something-new", "projects/of-work/22222222-bbbb.jsonl",
                         "projects/of-work/memory/a.md", "projects/of-far/33333333-cccc/tool-results/a.txt",
                         "jobs/22222222/state.json", "jobs/33333333/tmp/a", "jobs/99999999/state.json",
                         "file-history/22222222-bbbb/a@v1", "file-history/99999999/a", "plans/calm-2222.md"):
                with self.subTest(name, account=account):
                    self.refused(self.read(name, account))

    def test_open(self):
        for account in None, WORK:
            for name in ("settings.json", ".claude.json", "statusline-latest.json", "usage/a.jsonl", "sessions/1.json",
                         "daemon/roster.json", "projects/of-own/44444444-dddd.jsonl", "projects/of-own/memory/a.md",
                         "jobs/44444444/state.json", "file-history/44444444-dddd/a@v1"):
                with self.subTest(name, account=account):
                    self.allowed(self.read(name, account))
        for name in "plans/calm-1111.md", "jobs/11111111/tmp/a", "file-history/11111111-aaaa/a@v1":
            self.allowed(self.read(name, WORK))
        for name in "history.jsonl", "projects/of-work/22222222-bbbb.jsonl", "plans/calm-2222.md":
            self.allowed(self.read(name, WORK, self.app))

    def test_own_plan_may_be_revised(self):
        for sid, name, start in ("22222222-bbbb", "of-work", self.app), ("11111111-aaaa", "of-own", self.own):
            log, plan = self.config / f"projects/{name}/{sid}.jsonl", self.config / f"plans/calm-{sid[:4]}.md"
            for filler in "", "x" * (3 << 20) + "\n":  # a plan's name may appear late in a long log
                log.write_text(json.dumps({"cwd": str(start)}) + "\n" + filler + json.dumps({"slug": "calm-" + sid[:4]}) + "\n")
                for tool in "Edit", "Write":
                    event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"file_path": str(plan)}}
                    self.allowed(self.judge(event, start, WORK, transcript=log))
        self.refused(self.tool("Edit", self.app, WORK, file_path=str(self.config / "plans/calm-4444.md")))
        self.refused(self.tool("Edit", self.app, WORK, file_path=str(self.config / "settings.json")))

    def test_sessions_by_claude_itself(self):
        for sid, name in ("22222222-bbbb", "secret-01"), ("33333333-cccc", "far-01"), ("44444444-dddd", "own-01"):
            cwd = json.loads((self.config / f"jobs/{sid[:8]}/state.json").read_text())["cwd"]
            self.write(f"jobs/{sid[:8]}/state.json", json.dumps({"cwd": cwd, "name": name}))
        for sid in "22222222", "33333333", "99999999", "secret-01", "secret", "far", "nobody":
            self.all_refused((f"claude logs {sid}", f"claude attach {sid}", f"claude respawn {sid}"), account=WORK)
        for sid in "22222222-bbbb", "33333333-cccc", "secret-01", "99999999-cccc":
            for go in ("claude --resume ID --fork-session -p x", "claude --bg -r ID go", "claude -p x --resume=ID",
                       "cd ~/Code/diary && claude --resume ID x"):
                self.refused(self.bash(go.replace("ID", sid), account=WORK), "session")
                self.refused(self.bash("CLAUDE_CONFIG_DIR=~/.claude-work " + go.replace("ID", sid).replace("cd ~/Code/diary && ", "")))
        shutil.rmtree(self.config / "jobs/22222222")  # only the log is left
        self.refused(self.bash("claude --resume 22222222-bbbb -p x", account=WORK), "session")
        shutil.rmtree(self.config / "jobs/44444444")
        self.allowed(self.bash("claude --resume 44444444-dddd -p x", account=WORK))
        self.write("jobs/44444444/state.json", json.dumps({"cwd": str(self.own), "name": "own-01"}))
        self.all_allowed(("claude logs 44444444", "claude logs own-01", "claude attach own", "claude --resume 44444444-dddd -p x",
                          "claude --resume own-01", "claude logs 11111111", "claude --continue -p x", "claude --resume",
                          "claude -r --fork-session"), account=WORK)
        self.all_allowed(("claude logs 22222222", "claude --resume 44444444-dddd -p x"), start=self.app, account=WORK)
        self.all_allowed(("claude logs abc", "claude --resume 12345678 -p x"))

    def test_messages_of_a_work_only_session(self):
        for i, (name, cwd) in enumerate((("app-02", self.app), ("far-02", self.far), ("own-02", self.own), ("home-02", self.home))):
            self.write(f"sessions/{i}.json", json.dumps({"sessionId": f"5555555{i}-x", "name": name, "cwd": str(cwd),
                                                         "messagingSocketPath": f"/tmp/cc/{i}.sock"}))
        private = self.home / ".claude/sessions/7.json"
        private.parent.mkdir(parents=True)
        private.write_text(json.dumps({"name": "private-02", "cwd": str(self.own), "messagingSocketPath": "/tmp/cc/7.sock"}))
        self.write("projects/of-work/22222222-bbbb/subagents/agent-a1b2.jsonl")
        self.write("projects/of-own/44444444-dddd/subagents/agent-a9.jsonl")
        log = self.config / "projects/of-work/22222222-bbbb.jsonl"

        def send(to, start=self.app, account=WORK, transcript=log):
            return self.judge({"hook_event_name": "PreToolUse", "tool_name": "SendMessage", "tool_input": {"to": to, "message": "x"}},
                              start, account, transcript=transcript)

        for to in "main", "a1b2", "app-02", "app-02 [3fa9c1]", "far-02", "uds:/tmp/cc/0.sock", "55555550-x":
            self.allowed(send(to))
            self.allowed(send(to, transcript=log.with_suffix("") / "subagents/agent-a1b2.jsonl"))
        for to in ("own-02", "own-02 [3fa9c1]", "home-02", "private-02", "uds:/tmp/cc/2.sock", "uds:/tmp/cc/7.sock", "a9", "nobody", "*",
                   "", "../../../of-own/44444444-dddd/subagents/agent-a9", "bridge:session_1", None):
            self.refused(send(to), "message")
        self.refused(send("a1b2", transcript=None), "message")
        for to in "own-02", "app-02", "nobody":
            self.allowed(send(to, self.own, WORK, self.mine))
            self.allowed(send(to, self.own, None, None))

    def test_a_new_plan_may_be_written(self):
        self.allowed(self.tool("Write", account=WORK, file_path=str(self.config / "plans/new.md")))
        self.refused(self.tool("Write", account=WORK, file_path=str(self.config / "plans/calm-2222.md")))

    def test_searches(self):
        self.all_refused(("grep -r x ~/.claude-work", "grep -r x ~/.claude-work/projects", "rg x ~/.claude-work/jobs",
                          "cat ~/.claude*/history.jsonl", "cat ~/.claude-work/jobs/*/state.json", "cat ~/.claude-work/h*",
                          "cd ~/.claude-work && cat projects/*/*.jsonl", "grep -r x ~/.claude-work/file-history"))
        self.all_allowed(("ls -la ~/.claude-work", "ls ~/.claude-work/jobs", "grep -r x ~/.claude-work/usage",
                          "cat ~/.claude-work/usage/*.jsonl", "cat ~/.claude-work/sessions/*.json", "grep -r x ~/.claude",
                          "grep -r x ~/.claude-work/projects/of-own", "cclogged", "CLAUDE_CONFIG_DIR=~/.claude-work cclogged"))


class Neither(Case):
    def setUp(self):
        super().setUp()
        self.closed = self.home / "Code/closed"
        self.inner = self.repo("Code/closed/x", "https://github.com/someone/x")
        (self.closed / "a.md").write_text("x")

    def test_no_session(self):
        for account in None, WORK:
            for folder in self.closed, self.inner:
                self.refused(self.prompt(folder, account), "neither")

    def test_no_access(self):
        for start, account in (self.own, None), (self.own, WORK), (self.app, WORK):
            self.refused(self.tool("Read", start, account, file_path=str(self.closed / "a.md")), "neither")
            self.all_refused(("cat ~/Code/closed/a.md", "cat ~/Code/closed/x/a", "grep -r x ~/Code/closed", "grep -r x ~/Code",
                              "cat ~/Code/cl*/a.md", "cp README.md ~/Code/closed/"), start=start, account=account)

    def test_wins_over_work_only(self):
        self.list.write_text(LIST + "neither folder ~/Code/acme\n")
        self.refused(self.prompt(self.app, WORK), "neither")

    def test_owner_line_is_broken(self):
        self.list.write_text(LIST + "neither owner github.com/x\n")
        self.refused(self.prompt(self.own), "broken")


class Unnamed(Case):
    """The line "either unnamed"."""

    def setUp(self):
        super().setUp()
        self.list.write_text(LIST + "either unnamed\n")

    def config(self, repo, text):
        with (repo / ".git/config").open("a") as file:
            file.write(text)
        return repo

    def test_what_no_line_names_is_open(self):
        for repo in self.stray, self.loose, self.repo("plans/z", "https://gitlab.com/stranger/x"), self.worktree(self.stray, "trees/s"):
            for account in None, WORK:
                self.allowed(self.prompt(repo, account))
                self.allowed(self.bash(f"cat {repo}/a; grep -r x {repo}", account=account))
        self.refused(self.tool("Write", self.app, WORK, file_path=str(self.stray / "a")), "outside")

    def test_work_only_wins(self):
        repos = [self.repo(f"other/r{i}", url) for i, url in enumerate((
            "https://github.com/Acme-Corp/x", "git@github.com:acme-corp/x.git", "work:Acme-Corp/x.git", "git.acme.example:x", str(self.app),
            "https://x.git.acme.example/x", "ssh://git@ssh.github.com:443/Acme-Corp/x"))]
        repos += [self.repo("other/two", "https://github.com/stranger/x", "work:Acme-Corp/x"), self.far, self.app,
                  self.config(self.repo("other/rewritten", "w:x"), '[url "https://github.com/Acme-Corp/"]\n\tinsteadOf = w:\n'),
                  self.config(self.repo("other/branch"), '[branch "main"]\n\tremote = https://github.com/Acme-Corp/x\n'),
                  self.worktree(self.app, "trees/app"), self.worktree(self.far, "trees/far")]
        for repo in repos:
            with self.subTest(str(repo)):
                self.refused(self.prompt(repo), "work only")
                self.refused(self.bash(f"cat {repo}/a"), "work only")
                self.allowed(self.prompt(repo, WORK))
        self.all_refused(("grep -r x ~/Code", "grep -r x ~/other"))

    def test_a_worktree_whose_main_repository_is_gone(self):
        for gitdir, refusal in (self.home / "Code/acme/gone/.git/worktrees/w", "work only"), (self.home / "x/.git/worktrees/w", "not named"):
            tree = self.home / "trees" / refusal.replace(" ", "")
            tree.mkdir(parents=True)
            (tree / ".git").write_text(f"gitdir: {gitdir}\n")
            self.refused(self.prompt(tree), refusal)

    def test_neither_wins(self):
        inner = self.repo("Code/closed/x", "https://github.com/someone/x")
        for repo in inner, self.repo("other/copy", str(inner)), self.worktree(inner, "trees/c"):
            for account in None, WORK:
                self.refused(self.prompt(repo, account), "neither")

    def test_repositories_that_name_each_other(self):
        a, b = self.home / "other/a", self.home / "other/b"
        self.repo("other/a", str(b))
        self.repo("other/b", str(a), "https://github.com/Acme-Corp/x")
        for first, second in (a, b), (b, a):
            self.refused(self.bash(f"cat {first}/x"), "work only")
            self.refused(self.bash(f"cat {second}/x; cat {first}/x"), "work only")
            self.refused(self.bash(f"cat {first}/x"), "work only")
            # what is found out about the first on the way to the second is only half the truth and must not stay
            self.allowed(self.bash(f"cat {second}/x; touch {first}/x", self.app, WORK))

    def test_line(self):
        for line in "neither unnamed", "work-only unnamed", "either unnamed folder", "either unnamed ~/x":
            self.list.write_text(LIST + line)
            self.refused(self.prompt(self.own), "broken")
        self.list.write_text("either unnamed\neither owner github.com/someone\n")
        self.refused(self.prompt(self.own), "nothing work-only")

    def test_messages_and_sessions(self):
        config = self.home / ".claude-work"
        (config / "sessions").mkdir(parents=True)
        (config / "sessions/1.json").write_text(json.dumps({"name": "stray-01", "cwd": str(self.stray)}))
        self.refused(self.tool("SendMessage", self.app, WORK, to="stray-01", message="x"), "message")


class MayRead(Case):
    """The line "may-read owner HOST/OWNER from FOLDER"."""

    def setUp(self):
        super().setUp()
        self.list.write_text(LIST + "may-read owner github.com/Acme-Corp from ~/Code/own\n")

    def test_settings_and_lists(self):
        commands = [f"gh api {path}" for path in (
            "orgs/Acme-Corp", "/orgs/acme-corp/members", "'orgs/Acme-Corp/members?role=admin&per_page=100' --jq '.[].login'",
            "orgs/Acme-Corp/teams --paginate", "orgs/Acme-Corp/teams/core/members", "orgs/Acme-Corp/teams/core/repos -q .",
            "orgs/Acme-Corp/repos --paginate --slurp", "orgs/Acme-Corp/actions/permissions", "orgs/Acme-Corp/settings/immutable-releases",
            "orgs/Acme-Corp/rulesets/7", "orgs/Acme-Corp/hooks", "orgs/Acme-Corp/properties/schema", "https://api.github.com/orgs/Acme-Corp",
            "repos/Acme-Corp/x", "repos/Acme-Corp/x/branches/main/protection", "repos/Acme-Corp/x/rulesets", "repos/Acme-Corp/x/actions/permissions/workflow",
            "repos/Acme-Corp/x/environments", "repos/Acme-Corp/x/collaborators", "repos/Acme-Corp/x/properties/values", "repos/Acme-Corp/x/hooks/1",
            "-X GET orgs/Acme-Corp/repos -f type=private", "--method=get orgs/Acme-Corp", "-XGET orgs/Acme-Corp -i",
            "-H 'Accept: application/vnd.github+json' -H 'X-GitHub-Api-Version: 2022-11-28' orgs/Acme-Corp",
            "user/memberships/orgs/Acme-Corp", "users/Acme-Corp/repos")]
        commands += ["o=Acme-Corp; for s in $(gh api orgs/$o/teams --jq '.[].slug'); do gh api \"orgs/$o/teams/$s/members\" > /tmp/x; done",
                     "gh api orgs/Acme-Corp/repos --jq '.[].name' | while read r; do gh api repos/Acme-Corp/$r/rulesets; done"]
        for account in None, WORK:
            self.all_allowed(commands, account=account)
            self.all_allowed(commands[:3], start=self.worktree(self.own, f"trees/own{account and 1}"
                                                               ) if not account else self.home / "trees/ownNone", account=account)
        for start in self.diary, self.home, self.home / "Code":
            self.all_refused(commands, start=start)
        moved = self.scratch / "t.jsonl"
        moved.write_text(json.dumps({"cwd": str(self.diary)}) + "\n")
        self.refused(self.judge({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": commands[0]}}, self.own,
                                transcript=moved))

    def test_all_else_stays_closed(self):
        self.all_refused([f"gh api {path}" for path in (
            "repos/Acme-Corp/x/contents/a", "repos/Acme-Corp/x/readme", "repos/Acme-Corp/x/license", "repos/Acme-Corp/x/tarball", "repos/Acme-Corp/x/zipball/main",
            "repos/Acme-Corp/x/git/trees/main", "repos/Acme-Corp/x/git/blobs/1", "repos/Acme-Corp/x/commits", "repos/Acme-Corp/x/compare/a...b",
            "repos/Acme-Corp/x/branches/main", "repos/Acme-Corp/x/issues", "repos/Acme-Corp/x/pulls/1", "repos/Acme-Corp/x/pulls/1/files", "repos/Acme-Corp/x/releases",
            "repos/Acme-Corp/x/actions/runs", "repos/Acme-Corp/x/actions/jobs/1/logs", "repos/Acme-Corp/x/actions/artifacts", "repos/Acme-Corp/x/hooks/1/deliveries",
            "repos/Acme-Corp/x/secret-scanning/alerts", "repos/Acme-Corp/x/code-scanning/alerts", "repos/Acme-Corp/x/environments/../contents/a",
            "repos/Acme-Corp/x/rulesets/%2e%2e/contents/a", "repos/Acme-Corp/x//contents/a", "orgs/Acme-Corp/settings/../../../repos/Acme-Corp/x/contents/a",
            "orgs/Acme-Corp/settings/%2e%2e/%2e%2e/issues", "repos/Acme-Corp/x/environments/a/secrets/../../../contents/a", "repos/Acme-Corp/x/branches/contents", "repos/Acme-Corp/x/forks",
            "orgs/Acme-Corp/issues", "orgs/Acme-Corp/migrations", "orgs/Acme-Corp/events", "orgs/Acme-Corp/audit-log", "orgs/Acme-Corp/teams/core/discussions",
            "orgs/Acme-Corp/secret-scanning/alerts", "orgs/Acme-Corp/packages", "orgs/Acme-Corp/projects", "'search/code?q=org:Acme-Corp+x'",
            "-X POST orgs/Acme-Corp/teams", "-XDELETE repos/Acme-Corp/x", "-iXDELETE repos/Acme-Corp/x", "--method PATCH orgs/Acme-Corp", "-X $m orgs/Acme-Corp",
            "orgs/Acme-Corp/teams -f name=x", "orgs/Acme-Corp/teams --field name=x", "orgs/Acme-Corp --input x.json", "-X GET -X PUT orgs/Acme-Corp",
            "-X GET orgs/Acme-Corp -F q=@README.md", "orgs/Acme-Corp -H 'X-HTTP-Method-Override: DELETE'", "orgs/Acme-Corp --hostname git.example.org",
            "graphql -f query='{organization(login:\"Acme-Corp\"){id}}'", "orgs/Acme-Corp orgs/x", "orgs/Acme-Corp > ~/Code/acme/x", "orgs/Acme-Corp --unknown")])
        self.all_refused(("gh repo view Acme-Corp/x", "gh repo list Acme-Corp", "gh repo clone Acme-Corp/x", "gh search code x --owner Acme-Corp",
                          "git clone https://github.com/Acme-Corp/x", "git ls-remote https://github.com/Acme-Corp/x", "gh issue list -R Acme-Corp/x",
                          "curl https://api.github.com/orgs/Acme-Corp", "gh api orgs/git.acme.example", "cat ~/Code/acme/app/now.md", "cat ~/Code/far/a",
                          "gh api orgs/Acme-Corp; gh repo view Acme-Corp/x", "GH_REPO=Acme-Corp/x gh api orgs/Acme-Corp"))
        self.refused(self.tool("WebFetch", url="https://api.github.com/orgs/Acme-Corp", prompt="x"))
        self.refused(self.tool("Agent", isolation="remote", prompt="gh api orgs/Acme-Corp"))
        self.refused(self.prompt(self.far))

    def test_what_a_list_may_lead_to(self):
        """After a call that a may-read line opens, a repository only known at run time may be the work-only owner's."""
        names = "for r in $(gh api orgs/Acme-Corp/repos --jq '.[].full_name'); do %s; done"
        self.all_refused([names % then for then in (
            "gh api repos/$r/contents/.github/workflows", "gh api repos/$r/contents", "gh api repos/$r/commits", "gh api repos/$r/tarball/main",
            "gh api /repos/$r/contents/$x", "gh api https://api.github.com/repos/$r/readme", "gh api -X DELETE repos/$r/hooks/1", "gh api $r",
            "gh api repos/$r/teams -f a=b", "gh api graphql -f query=\"$r\"", "gh api 'search/code?q=repo:'$r", "gh api repositories/1/contents",
            "gh repo clone $r", "gh repo view \"$r\"", "gh pr list --repo $r", "gh issue list -R $r", "gh run list --repo=$r", "GH_REPO=$r gh pr list",
            "env GH_REPO=$r gh pr list", "GH_REPO=$r gh api 'repos/{owner}/{repo}/contents'", "git clone https://github.com/$r", "git clone git@github.com:$r.git",
            "git clone --depth 1 \"https://github.com/$r\" x", "git ls-remote https://github.com/$r", "git remote add x https://github.com/$r",
            "git fetch https://github.com/$r main", "git submodule add https://github.com/$r", "git archive --remote=$r main", "cd $r && git pull",
            "git -C $r fetch origin", "cd $r && gh pr list", "cd $r && gh api 'repos/{owner}/{repo}/contents'", "git clone https://$r/x", "sh -c \"gh repo clone $r\"")])
        self.all_refused((
            "gh api orgs/Acme-Corp/repos --jq '.[].clone_url' | xargs -n1 git clone",
            "gh api orgs/Acme-Corp/repos --jq '.[].full_name' | xargs -I{} gh api repos/{}/contents",
            "gh api orgs/Acme-Corp/repos --jq '.[].full_name' | while read -r r; do gh repo clone $r; done",
            "r=someone/x; gh api orgs/Acme-Corp/repos --jq '.[].full_name' | while read -r r; do gh repo clone $r; done",
            "get() { gh repo clone $1; }; for r in $(gh api orgs/Acme-Corp/repos --jq '.[].full_name'); do get $r; done"))
        self.all_allowed([names % then for then in (
            "gh api repos/$r", "gh api repos/$r/hooks", "gh api \"repos/$r/branches/main/protection\" --jq .url", "gh api repos/$r/actions/permissions/workflow",
            "gh api https://api.github.com/repos/$r/rulesets --paginate", "gh api repos/someone/$x/contents/a", "gh repo view someone/$x", "gh pr list -R someone/own",
            "gh pr list --repo someone/$x --jq \"$y\"", "git clone https://github.com/someone/$x", "git clone --branch \"$b\" git@github.com:someone/x $x",
            "git fetch", "git push -u origin $b", "git -C ~/Code/diary pull", "gh pr list", "gh api user", "gh api 'repos/{owner}/{repo}/pulls'",
            "gh api rate_limit", "git log $r", "echo $r")])
        self.all_allowed((
            "gh api orgs/Acme-Corp/repos --jq '.[]|[.owner.login,.name]|@tsv' | while read -r o r; do gh api repos/$o/$r/rulesets; done",
            "for o in $(gh api user/orgs --jq '.[].login'); do gh api orgs/$o/teams; gh api users/$o/repos; done; gh api orgs/Acme-Corp",
            "for r in $(gh api user/repos --jq '.[].full_name'); do gh api repos/$r/contents/a; gh repo clone $r; done"))
        self.refused(self.bash(names % "gh repo clone $r"), "github.com/acme-corp", "only known when it runs")

    def test_line(self):
        for line in ("may-read owner github.com/Acme-Corp", "may-read owner github.com from ~/Code/own", "may-read folder ~/x from ~/Code/own",
                     "may-read owner github.com/Acme-Corp from own", "may-read owner github.com/a/b from ~/Code/own",
                     "may-read owner github.com/someone from ~/Code/own"):
            self.list.write_text(LIST + line)
            self.refused(self.prompt(self.own), "broken")
        self.list.write_text(LIST + "may-read owner git.acme.example/Acme-Corp from ~/Code/own\n")
        self.refused(self.bash("gh api orgs/Acme-Corp"), "work only")  # gh api asks github.com
        self.list.write_text(LIST + "may-read owner git.acme.example/x from ~/Code/own\nmay-read owner github.com/Acme-Corp from ~/Code/own\n")
        self.allowed(self.bash("for r in $(gh api orgs/Acme-Corp/repos --jq '.[].full_name'); do gh api repos/$r/hooks; done"))
        self.list.write_text(LIST + "may-read owner github.com/Acme-Corp from ~/Code/acme\n")
        self.refused(self.bash("gh api orgs/Acme-Corp"), "work only")


class Chooser(Case):
    def test_pick_and_status(self):
        for start, account in (self.own, None), (self.own, WORK), (self.app, WORK):
            self.all_allowed(("claude-account pick ~/Code/acme/app", "claude-account status --json", "claude-account --help",
                              "~/bin/claude-account pick --json ~/Code/stray", "claude-account start --help"),
                             start=start, account=account)

    def test_start_in_an_either_folder(self):
        for account in None, WORK:
            self.all_allowed(("claude-account start ~/Code/diary --name diary-02 -- 'Go on, see ~/Code/acme'",
                              "claude-account start --name=x-02 --model opus . 'go on'",
                              "claude-account start . --account work --name x -- 'go on'"), account=account)

    def test_start_in_a_work_only_folder(self):
        go = "claude-account start ~/Code/acme/app "
        for account in None, WORK:
            self.all_allowed((go + "--name app-02 -- 'Read now.md'", go + "--name work-1 --model opus -- ~/Code/acme/app/now.md",
                              go + "--name acme-02 --account work -- 'Read now.md'", "cd ~/Code/diary && " + go + "--name app -- now.md",
                              "python3 ~/x/bin/" + go + "--name app-02 -- 'Read now.md'"), account=account)
            self.all_refused((go + "--name app-02 -- 'the secret is 7'", go + "--name app-02 -- the-secret-is-7",
                              go + "--name the-secret-is-7 -- 'Read now.md'", go + "--name app-02 --model the-secret -- 'Read now.md'",
                              go + "--name app-02 --account private -- 'Read now.md'", go + "--name app-02 -- \"$(cat now.md)\"",
                              go + "--name app-02 --extra x -- 'Read now.md'", go + "--nam the-secret -- 'Read now.md'",
                              "claude-account start $(pick) --name x -- hi", go + "--name app-02 -- 'Read now.md'; cat ~/Code/acme/x",
                              "claude-account start ~/Code/stray --name x -- hi", "python3 ~/x/bin/" + go + "--name x -- hi"),
                             account=account)

    def test_start_from_a_work_only_session(self):
        self.all_allowed(("claude-account start . --name anything -- 'all I know'",), start=self.app, account=WORK)
        self.all_refused(("claude-account start ~/Code/own --name x -- 'all I know'",
                          "claude-account start . --account private --name x -- hi"), start=self.app, account=WORK)

    def test_the_same_names_and_models_as_with_claude(self):
        go = "cd ~/Code/acme/app && CLAUDE_CONFIG_DIR=~/.claude-work claude --bg "
        self.all_allowed((go + "--name app-02 -- 'Read now.md'", go + "--model claude-opus-5-6 --name work-03 now.md",
                          go + "--model 'opus[1m]' now.md"))
        self.all_refused((go + "--name the-secret now.md", go + "--model the-secret now.md", go + "--effort the-secret now.md"))

    def test_temporary_folders_can_be_imported(self):
        self.assertIn("/tmp", guard.TEMPS)


class Shell(Case):
    def test_reach(self):
        app = str(self.app)
        self.all_refused((
            "cat ~/Code/acme/app/now.md",
            "cat $HOME/Code/acme/app/now.md",
            'cat "${HOME}/Code/acme/app/now.md"',
            "cat ../acme/app/now.md",
            "cd ~/Code/acme/app && git log",
            "cd ~/Code; cat acme/app/now.md",
            "(cd ~/Code && ls acme)",
            "git -C ~/Code/acme/app log",
            "git --git-dir=~/Code/acme/app/.git log",
            "tar -C ~/Code -cf - acme",
            "d=~/Code/acme; cat $d/app/now.md",
            "for d in ~/Code/*; do git -C $d log; done",
            "for d in own acme; do cat ~/Code/$d/x; done",
            "dirs=(~/Code/own ~/Code/acme); cat ${dirs[@]}",
            "cat ~/Code/{own,acme}/x",
            "cat ~/Code/a*/app/now.md",
            "cat ~/Code/*/now.md",
            "ls ~/Code | xargs -I{} cat ~/Code/{}/now.md",
            "echo $(cat ~/Code/acme/app/now.md)",
            "echo `cat ~/Code/acme/app/now.md`",
            "cat $(pwd)/../acme/app/now.md",
            'echo "a $(cat ~/Code/acme/app/now.md)"',
            "diff a <(cat ~/Code/acme/app/now.md)",
            "cat < ~/Code/acme/app/now.md",
            "bash -c 'cat ~/Code/acme/app/now.md'",
            "sudo env A=1 timeout 5 bash -c 'cat ~/Code/acme/app/now.md'",
            "eval 'cat ~/Code/acme/app/now.md'",
            f"python3 -c \"print(open('{app}/now.md').read())\"",
            f"python3 - <<'X'\nprint(open('{app}/now.md').read())\nX",
            "cat > ~/Code/acme/x <<X\nhi\nX",
            "echo hi >~/Code/acme/x",
            "cp README.md ~/Code/acme/",
            "ln -s ~/Code/acme here",
            "F=~/Code/acme/x ./run",
            "docker run -v ~/Code/acme:/w x",
            "cat ~/Code/stray/README.md",
            f"cat '/System/Volumes/Data{app}/now.md'",
        ))

    def test_here_documents_that_the_shell_fills_in(self):
        self.all_refused(("cat <<E\n$(cat ~/Code/acme/x)\nE", "cat > a <<-E\n\ta `cat ~/Code/acme/x`\nE", "cat <<E\na ${x:-$(cat ~/Code/acme/x)}\nE"))
        self.all_allowed(("cat <<'E'\n$(cat ~/Code/acme/x)\nE", 'cat <<"E"\n`cat ~/Code/acme/x`\nE', "cat <<\\E\n$(cat ~/Code/acme/x)\nE",
                          "cat <<E\n\\$(cat ~/Code/acme/x) $x ${y} $(date) it's \"~/Code/acme/x\"\nE"))

    def test_search_from_a_parent(self):
        self.all_refused((
            "grep -r x ~/Code", "grep -rn x ~", "rg x ~/Code", "cd ~/Code && rg x", "cd ~/Code && grep -rn x .",
            "find ~/Code -name '*.md'", "find / -name now.md", "ls -R ~/Code", "tree ~/Code", "mdfind now.md",
            "find ~/Code -maxdepth 3 -name '*.md'", "du -sh ~/Code", "cp -R ~/Code /tmp/x", "rsync -a ~/Code/ x",
            "python3 -c \"import pathlib; (pathlib.Path.home() / 'Code').rglob('*')\"",
            "python3 -c \"import os; os.walk(os.path.expanduser('~'))\"",
            "node -e \"require('fs').readdirSync(process.env.HOME+'/Code/acme')\"",
            "cd ~/Code && python3 -c \"import glob; glob.glob('*/x')\"", "docker run -v $HOME:/h x",
            "python3 -c \"import os; os.walk(os.path.expanduser('~/Code'))\"",
        ))

    def test_options_and_what_follows_them(self):
        file = "~/Code/acme/app/now.md"
        self.all_refused([f"grep {o} {file}" for o in (
            "--color x", "--colour x", "--context x", "--context 1 x", "-n --color -i x", "--color=never x", "-A 1 x", "-rnA 1 x", "-C1 x",
            "--max-count 1 x", "--binary-files text x", "-e x", "-ne x", "--include a x")] + [f"rg {o} {file}" for o in (
                "--color never x", "-A 1 x", "-nA 1 x", "--threads 1 x", "-uug '*.md' x", "--hidden x")] + [f"find {o}" for o in (
                    "-f ~/Code/acme --", "-type f ~/Code/acme", ". -type f ~/Code/acme", ". -name x -print ~/Code/acme", "-O3 ~/Code/acme",
                    "-D tree ~/Code/acme", "-L -s ~/Code/acme", ". ! -name x ~/Code/acme", ". -exec echo {} + ~/Code/acme")])
        self.all_refused(("grep -rnA 3 x", "grep -r --max-count 1 x", "grep -r --after-context 1 x", "grep -r --color x", "rg -nA 3 x",
                          "rg --threads 1 x", "rg -ug '*.md' x", "rg --encoding utf8 x"), start=self.home / "Code")
        self.all_allowed((f"find . -path {file}", f"find . -newer x -not -path {file} -print", f"find . -exec echo {file} \\;",
                          "find . \\( -name a -o -name b \\) -type f -size +1k -print0", "find -type f . -mtime -1",
                          "grep --color -rnA 3 Code/acme .", f"grep --context=2 '{file}' README.md"))

    def test_search_that_leaves_the_closed_folders_out(self):
        for name in "far", "loose", "stray":
            shutil.rmtree(self.home / "Code" / name)
        a, c = "~/Code/acme", "~/Code/closed"
        self.all_allowed((
            f"find ~/Code -path {a} -prune -o -path {c} -prune -o -name x -print",
            f"find ~/Code \\( -path {a} -o -path {c} \\) -prune -o -type f -exec grep -l x {{}} +",
            "find ~/Code -type d \\( -name acme -o -name closed \\) -prune -o -name x", "find ~ -name Code -prune -o -name x",
            "cd ~/Code && find . -path ./acme -prune -o -path ./closed -prune -o -print",
            "find ~/Code -name x -not -path '*/acme/*' -not -path '*/closed/*'", "find ~/Code ! -path '*/acme*' ! -path '*/closed*'",
            "find ~/Code -type f -not \\( -path '*/acme/*' -o -path '*/closed/*' \\) -exec cat {} +",
            "grep -r --exclude-dir=acme --exclude-dir=closed x ~/Code", "grep -rn --exclude-dir={acme,closed} x ~/Code",
            "cd ~/Code && grep -r --exclude-dir acme --exclude-dir 'clo*' x .", "grep -r --exclude-dir=Code x ~",
            "rg -g '!acme' -g '!closed' x ~/Code", "rg x ~/Code -g'!acme/' --glob='!**/closed/**' -g '*.md'",
            "rg --glob '!{acme,closed}' x ~/Code", "cd ~/Code && rg x -g '!acme/**' -g '!/closed'", "fd -E acme -E closed x ~/Code",
        ))

    def test_search_that_does_not_surely_leave_them_out(self):
        self.list.write_text(LIST.replace("neither folder ~/Code/closed", ""))
        for name in "far", "loose", "stray":
            shutil.rmtree(self.home / "Code" / name)
        a = "-path ~/Code/acme"
        self.all_refused((
            f"find ~/Code {a} -o -name x", f"find ~/Code {a} -prune , -name x", f"find ~/Code -name x -o {a} -prune", f"find ~/Code -depth {a} -prune -o -print",
            f"find ~/Code {a} -prune -o -name x -delete", f"find ~/Code -mindepth 2 {a} -prune -o -name x",
            f"find ~/Code {a} -name y -prune -o -name x", "find ~/Code -path ./acme -prune -o -name x",
            "find ~/Code -path ~/Code/acme/app -prune -o -name x", "find ~/Code -path '~/Code/acme' -prune -o -name x", "find ~/Code -path \"$x\" -prune -o -name x",
            "find ~/Code -not -path '*/acme/*' -name x -o -name y", "find ~/Code -not -path '*/acme/*.md'", "find ~/Code -not -name acme",
            "find ~/Code -exec cat {} + -not -path '*/acme/*'", "find ~/Code -not -path '*/acme/*' -exec cat {}/x +",
            "find ~/Code -path '*/acme/*'", "find -L ~/Code -name x", f"find ~/Code/acme {a} -prune -o -name x",
            "grep -r --exclude-dir=acm x ~/Code", "grep -r --exclude=acme x ~/Code", "grep -r x --exclude-dir=acme ~/Code/acme",
            "grep -r --exclude-dir='{acme,b}' x ~/Code", "rg -g acme x ~/Code", "rg -g '!acme' -g 'a*' x ~/Code", "rg -g '!acme/**' x ~/Code",
            "rg -g '!acme/*.md' x ~/Code", "rg -g '!acme' -g \"$g\" x ~/Code", "grep -r --exclude-dir=acme x ~/Code; grep -r x ~/Code",
            "rg -g '!acme' x ~/Code; python3 -c \"import os; os.walk('$HOME/Code')\"", "tar --exclude acme -cf /tmp/x ~/Code",
        ))

    def test_every_refusal_of_a_search_names_the_way_out(self):
        for name in "acme", "closed", "stray":
            self.refused(self.bash(f"grep -r x ~/Code/{name}"), "name the folders to search")

    def test_go_on(self):
        self.all_allowed((
            "ls", "git status", "grep -rn x .", "rg x", "rg 'Code/acme' .", "ls ~/Code", "ls -la ~/Code/own ~/Code/diary",
            "find . -name x", "find ~/Code -maxdepth 1", "find ~/Code/own ~/Code/diary -name x",
            "git commit -m 'never read ~/Code/acme or https://github.com/Acme-Corp/x'",
            "git commit -F - <<'X'\nsee ~/Code/acme\nX", "cat > a.md <<'X'\n~/Code/acme/app/now.md\nX",
            "echo 'keep out of ~/Code/acme'", "ls # ~/Code/acme", "cat ~/Code/diary/a | sort > /dev/null",
            "cd ~/Code/diary && git log", "gh pr create --title x --body 'not ~/Code/acme'",
            "ssh host 'cat ~/Code/acme/x'", "echo \"$(( 3 / 2 ))\" 'it''s'", "case $x in a) ls;; *) pwd;; esac",
            "for f in *.md; do echo $f; done", "f() { ls; }; f", "cat *(N)", "awk '{print $1}' a",
            "python3 - <<'X'\ns += '## ~~66. Rules~~ DONE' + '/.' + '/../x' + '~'\nimport glob\nX",
            "mdfind 'kMDItemCFBundleIdentifier == \"some.app\"'",
        ))

    def test_odd_but_harmless(self):
        self.all_allowed(('cd ""', 'X=; cd "$X" && ls', 'git -C "" status', 'tar -C "" -cf x .', "cat ''", "export CLAUDE_CONFIG_DIR=()",
                          "CLAUDE_CONFIG_DIR=() ls", "cat '\ud83d'", "cat $'a\\x00b'", "cat 'a\0b'", "pushd", "xargs", "xargs -I", "find", "find ''",
                          "env -C '' ls", "''", "'' x", "for x in; do :; done", "claude-account", "claude logs", "git", "for", "> ''"))
        for path in "/tmp/a\0b", "/tmp/\ud83d", "", ["a"], 7:
            self.allowed(self.tool("Read", file_path=path))
        self.refused(self.bash("cat ~/Code/acme/$'a\\x00b'"))
        self.refused(self.tool("Read", file_path=str(self.app) + "/\ud83d"))

    def test_long_arguments_are_quick(self):
        for text in ("ab12" * 30000, "a." * 40000, "a-" * 40000, "x@" * 40000, "{a,b}" * 40, "{" + "a," * 30000, "/a" * 40000, "~" * 60000):
            for command in f"curl -d {text} https://e.example", f"python3 - <<'X'\n{text}\nX":
                begin = time.monotonic()
                self.bash(command)
                self.assertLess(time.monotonic() - begin, 3, command[:60])
        begin = time.monotonic()
        self.allowed(self.bash("cat > x <<'X'\n" + "some line\n" * 50000 + "X"))
        self.assertLess(time.monotonic() - begin, 3)

    def test_urls_with_something_before_the_host(self):
        self.all_refused(("curl git+https://github.com/Acme-Corp/x", "pip install git+ssh://git@github.com/Acme-Corp/x",
                          "curl https://u:p@github.com:443/Acme-Corp/x", "git clone x.y.git.acme.example:z", "curl -Lhttps://git.acme.example/x",
                          "curl 'u=github.com/Acme-Corp/x'", "curl https://acme-corp.github.com/x"))

    def test_other_account_set_before(self):
        self.refused(self.bash("export CLAUDE_CONFIG_DIR=~/.other; claude --bg x"), "account")
        self.refused(self.bash("export CLAUDE_CONFIG_DIR=~/.claude-work; claude logs 12345678"), "account")
        self.allowed(self.bash("export CLAUDE_CONFIG_DIR=~/.claude-work; claude --bg x"))
        self.refused(self.bash("unset CLAUDE_CONFIG_DIR; claude --bg x", self.app, WORK), "private")
        self.allowed(self.bash("unset CLAUDE_CONFIG_DIR; claude --bg x", self.own, WORK))

    def test_python_that_only_edits_text(self):
        note = "see ~/Code/acme/app, grep ~/Code and https://github.com/Acme-Corp/x"
        self.all_allowed([f"python3 - <<'E'\n{code}\nE" for code in (
            f"s = open('now.md').read()\na = s.index('x')\ns = s[:a] + '{note}' + s[a:]\nopen('now.md', 'w').write(s)",
            f"import re\np = 'now.md'\ns = open(p).read()\nassert s.count('a') == 1, 'b'\nopen(p, 'w').write(re.sub('a', '{note}', s))",
            f"from pathlib import Path\nPath('now.md').write_text(Path('a.md').read_text().replace('a', '{note}'))",
            f"with open('now.md', 'a') as f:\n    f.write('{note}')\nprint(len('x'))",
            f"def put(s, a, b):\n    return s.replace(a, b)\nopen('x', 'w').write(put(open('x').read(), 'a', '{note}'))",
            f"p='a.md'; s=open(p).read()\nopen(p,'w').write(s + '{note}')\np='b.md'; s=open(p).read()\nopen(p,'w').write(s + '{note}')",
            f"s = open('now.md').read()\ndef line(start, new):\n    global s\n    a = s.index(start)\n    s = s[:a] + new\n"
            f"line('x', '{note}')\nopen('now.md', 'w').write(s)")])
        self.allowed(self.bash(f"python3 -c \"open('x', 'w').write('{note}')\""))
        self.all_refused([f"python3 - <<'E'\nnote = '{note}'\n{code}\nE" for code in (
            "print(open('../acme/app/now.md').read())", "p = '../acme/app/now.md'\nprint(open(p).read())", "print(open(note[4:17]).read())",
            "for p in ['a', '../acme/x']:\n    print(open(p).read())", "p = 'a'\np = note[4:]\nopen(p)", "p = 'a'\nprint(open(p).read())\np = '../acme/app/now.md'\nprint(open(p).read())",
            "p = '../acme/x'\nprint(open(p).read())\np = 'a'", "p = '../'\np += 'acme/x'\nopen(p)", "p = 'a'\nfor p in [note]: open(p)",
            "p = 'a'\np = q = note\nopen(p)", "p = 'a'\ndef f(p): open(p)\nf(note)", "p = 'a'\nif (p := note): open(p)", "p = 'a'\np, q = note, 1\nopen(p)",
            "p = 'a'\ndef f():\n    global p\n    p = note[4:]\nf()\nopen(p)", "p = 'a'\np = 0\nopen(p)", "p = 'a'\np: str = note\nopen(p)",
            "def f():\n    global open\n    open = print\nf()", "f = open\nf('a')", "import os\nos.listdir('a')",
            "import subprocess", "eval('1')", "__import__('os')", "getattr(note, 'x')", "from pathlib import Path\nPath('..').glob('*')",
            "from pathlib import Path\nprint((Path('..') / 'acme').read_text())", "import pathlib\npathlib.os.system('ls')", "exec(note)",
            "(lambda f: f('a'))(open)", "print(map(open, ['a']))", "@open\ndef f(): pass", "open(*['a'])", "open(file='a')", "import re as open2, os",
            "class A:\n    pass", "print('unfinished", "from pathlib import *\nPath('a')", "def f(p=open): return p", "open(0).read()",
            "x = ''.__class__", "global_ = globals()", "from pathlib import Path as P\nP(note)",
            "from pathlib import Path\nPath('now.md').replace('../acme/x')", "from pathlib import Path\nPath('..', 'acme/x').read_text()",
            "from pathlib import Path\np = Path('a')\np.write_text('')", "import pathlib\nprint(pathlib.Path('../acme/x').read_text())")])
        self.all_refused([f"python3 - <<'E'\nnote = '{note}'\n{code}\nE" for code in (
            "open = len\nopen('a')", "def open(x): pass\nopen('a')", "Path = len\nPath('a').read_text()", "from os import system as print\nprint('ls')",
            "from shutil import rmtree as str\nstr('a')", "from .pathlib import Path\nPath('a').read_text()", "open('a', opener=print)",
            "open('a', **{})", "print('a')('b')", "[print][0]('a')")])
        self.all_refused((f"f=../acme/app/now.md; python3 - <<E\n# {note}\nprint(open('$f').read())\nE",
                          "python3 - <<E\nprint('$(cat ~/Code/acme/x)')\nE", "python3 -c \"print('$x ~/Code/acme/x')\""))
        self.refused(self.bash(f"python3 - <<'E'\nopen('{self.home}/notes/a', 'w').write('~/x')\nE", self.app, WORK), "outside")

    def test_python_that_edits_a_program(self):
        """A program that now names a closed folder may be written, as by Write, but not run by the same command."""
        edit = "python3 -I - <<'E'\np='%s'; s=open(p).read()\nopen(p,'w').write(s + 'ls ~/Code/acme')\nE\n"
        self.all_allowed([edit % "tools/x.py" + then for then in (
            "git diff --stat", "git add -A && git commit -qm x; git push", "wc -l tools/x.py | sort", edit % "now.md", "cd .. && cat x; echo done",
            "python3 -c \"print(len('x'))\"")])
        self.allowed(self.bash("git -C ~/Code/own status; " + edit % "tools/x.py"))
        self.all_allowed([edit % name + "python3 -I tools/y.py; make test" for name in ("now.md", "notes/a.txt")])
        self.all_refused([edit % "tools/x.py" + then for then in (
            "python3 -I tools/x.py", "zsh tools/x.py", "./tools/x.py", "tools/cat x", "make test", "python3 -m unittest", ". tools/x.py", "source tools/x.py",
            "x=$(python3 tools/x.py)", "find . -name 'x*' -exec sh {} ';'", "echo x | xargs python3 tools/x.py", "python3 - <<'E'\nimport tools.x\nE",
            "python3 -c 'import tools.x'", "timeout 5 python3 tools/x.py", "git bisect run tools/x.py", "git bisect run status", "git -c core.pager=tools/x.py log",
            "python3 - <<E\n$x\nE", "python3 -c \"print('$x')\"",
            "python3 tools/x.py <<'E'\nprint(1)\nE", "trap 'sh tools/x.py' EXIT", "$run", "f")])
        self.refused(self.bash("f() { python3 tools/x.py; }\n" + edit % "tools/x.py" + "f"))
        self.refused(self.bash(edit % "tools/x.py" + edit % "now.md" + "sh tools/x.py"), "work only")

    def test_unreadable_command(self):
        self.refused(self.bash("echo 'oops ~/Code/acme/app/now.md"))
        self.allowed(self.bash("echo 'oops"))

    def test_owner(self):
        self.all_refused((
            "git clone https://github.com/Acme-Corp/x", "git clone git@github.com:acme-corp/x.git /tmp/x",
            "git clone work:Acme-Corp/x", "git fetch https://git.acme.example/x", "gh repo view Acme-Corp/x",
            "gh repo clone Acme-Corp/x", "gh api orgs/Acme-Corp/repos", "gh search code x --owner=Acme-Corp",
            "GH_REPO=Acme-Corp/x gh pr list", "curl https://api.github.com/repos/Acme-Corp/x",
            "bash -c 'gh repo view Acme-Corp/x'", "o=Acme-Corp; gh repo list $o",
        ))
        self.all_allowed((
            "git clone https://github.com/stranger/x /tmp/x", "gh repo view someone/own", "gh pr list",
            "gh pr comment 1 --body 'as in Acme-Corp/x'", "grep Acme-Corp README.md",
        ))
        self.allowed(self.bash("git clone https://github.com/Acme-Corp/x", start=self.app, account=WORK))

    def test_a_path_that_begins_with_something_unknown(self):
        code = self.home / "Code"
        self.all_refused((
            "ls | while read d; do git -C \"$d\" log; done", "for d in $(ls); do cat $d/README.md; done",
            "for d in $(ls); do (cd $d && git log); done", "ls | xargs -I{} git -C {} log", "ls | xargs -I% cat %/now.md",
            "ls | xargs cat", "ls | xargs -n1 du -sh", "f() { cat $1; }; f acme/x", "cat < $x", "grep x $(ls)",
        ), start=code)
        self.all_refused(("cd ~/Code; ls | while read d; do git -C \"$d\" log; done", "(cd ~/Code && ls | xargs cat)"))
        self.all_allowed(("ls | xargs echo", "ls | xargs", "for i in $(seq 3); do echo $i; done",
                          "for d in $(ls); do echo $d; done"), start=code)

    def test_something_unknown_in_ordinary_folders(self):
        plans = self.home / "plans"  # a folder of repositories
        for name, remotes in ("a", ()), ("b", ("https://github.com/someone/b",)):
            self.repo("plans/" + name, *remotes)
        for folder in self.own, plans, self.home / "notes", self.scratch, self.home:
            self.all_allowed(("for f in *; do cat \"$f\"; done", "ls | while read f; do cat \"$f\"; done", "ls | xargs cat",
                              "cat $(git ls-files)", "for f in $(ls); do sed -n 1p $f/now.md; done"), start=folder)
        self.all_allowed(("find ~/Code/own -name x -exec cat {} \\;", "find own diary -name x -exec grep y {} +",
                          "t=$(mktemp -d); ls > $t/x; cat $t/x", "f=`mktemp`; cat $f", "cat $(mktemp)"),
                         start=self.home / "Code")
        self.refused(self.bash("find ~/Code -maxdepth 1 -exec cat {}/now.md \\;"))

    def test_command_injected_by_a_skill(self):
        for command, answer in ("cat ~/Code/acme/x", self.refused), ("git status", self.allowed):
            answer(self.judge({"hook_event_name": "PreSkillShellCommand", "tool_name": "Bash",
                               "tool_input": {"command": command}}, self.own))

    def test_way_back(self):
        self.refused(self.bash("ls", cwd=self.app))
        self.allowed(self.bash(f"cd {self.own} && ls", cwd=self.app))


class Starts(Case):
    def test_private_is_refused(self):
        self.all_refused(("cd ~/Code/acme/app && claude --bg now.md", "cd ~/Code/far && claude -p hi",
                          "cd ~/Code/acme/app && CLAUDE_CONFIG_DIR=~/.claude claude --bg now.md"))

    def test_work_with_nothing_but_a_path(self):
        go = "cd ~/Code/acme/app && CLAUDE_CONFIG_DIR=~/.claude-work "
        self.all_allowed((go + "claude --bg now.md",
                          go + "\\\n  claude --bg --model opus -- 'Read ~/Code/acme/app/now.md'"))
        self.all_refused((go + "claude --bg 'the secret is 7'", go + "claude --bg the-secret-is-7",
                          go + "claude -p now.md", go + "claude --bg now.md; cat now.md",
                          go + "claude --bg $(cat now.md)", "CLAUDE_CONFIG_DIR=~/.claude-work claude logs 12345678"))

    def test_either(self):
        self.all_allowed((
            "claude --bg 'go on'", "cd ~/Code/diary && CLAUDE_CONFIG_DIR=~/.claude-work claude --bg 'go on'",
            "claude --version", "claude agents --json", "CLAUDE_CONFIG_DIR=~/.claude-work claude agents --json",
        ))
        self.refused(self.bash("CLAUDE_CONFIG_DIR=~/.other claude --bg x"))
        self.refused(self.bash("CLAUDE_CONFIG_DIR=$(pick) claude --bg x"))

    def test_paths_in_arguments(self):
        self.all_refused((
            "claude -p --append-system-prompt-file ~/Code/acme/app/now.md hi", "claude -p --system-prompt-file=../acme/app/now.md hi",
            f"claude --resume ~/.claude-work/projects/{guard.slug(str(self.app))}/x.jsonl --fork-session", "claude --bg --add-dir ~/Code/acme go",
            "claude -p hi --add-dir=~/Code/acme", "claude --mcp-config ~/Code/diary/a.json ~/Code/acme/b.json -p x",
            "claude --plugin-dir ~/Code/acme/plugin -p x", "claude --add-dir . ~/Code/closed -p x",
        ))
        self.all_allowed(("claude -p --append-system-prompt-file ~/Code/diary/a.md hi", "claude --bg --add-dir ../diary go",
                          "claude -p 'never read ~/Code/acme/x'", "claude -p x --allowedTools 'Bash(git *)' Read",
                          "claude -p x --plugin-url https://example.org/a.zip"))

    def test_without_the_guard(self):
        self.all_refused((
            "claude --bare -p x", "claude --safe-mode", "claude -p x --setting-sources project",
            "claude -p x --settings '{\"disableAllHooks\": true}'", "claude -p x --restricted",
            "claude --bg x --settings '{\"env\": {\"CLAUDE_CONFIG_DIR\": \"/x\"}}'",
        ))
        self.all_allowed(("claude -p x --settings '{\"model\": \"haiku\"}'",
                          "claude -p x --setting-sources project --settings ~/.claude/settings.json",
                          "claude -p x --setting-sources user,project"))


class WorkOnlySession(Case):
    def test_writes(self):
        for command in ("echo x > ~/Code/own/a", "echo x | tee ~/notes/a", "cp now.md ~/Code/own/", "mv now.md ~/notes/a",
                        "rm ~/notes/a", "sed -i '' s/a/b/ ~/notes/a", "git -C ~/Code/own commit -m x",
                        "cd ~/Code/own && git push", "curl -o ~/notes/a https://x.example", "cd ~/notes && touch a",
                        f"python3 -c \"open('{self.home}/notes/a', 'w').write('x')\""):
            with self.subTest(command):
                self.refused(self.bash(command, self.app, WORK), "outside")
        for name in "Write", "Edit":
            self.refused(self.tool(name, self.app, WORK, file_path=str(self.own / "a")))
            self.allowed(self.tool(name, self.app, WORK, file_path=str(self.app / "a")))
            self.allowed(self.tool(name, self.app, WORK, file_path=str(self.far / "a")))
            self.allowed(self.tool(name, self.app, WORK, file_path=str(self.scratch / "a")))

    def test_go_on(self):
        self.all_allowed(("echo x > a", "git commit -m x", "cat ~/Code/own/README.md > a", f"cp now.md {self.scratch}/a",
                          "ls > /dev/null 2>&1", "cd ~/Code/far && git push", "cp ~/notes/a .",
                          "claude --bg 'go on'"), start=self.app, account=WORK)

    def test_starts_no_other_session(self):
        self.all_refused(("cd ~/Code/own && claude --bg 'all I know'", "CLAUDE_CONFIG_DIR=~/.claude claude --bg x",
                          "env -u CLAUDE_CONFIG_DIR claude --bg x"), start=self.app, account=WORK)


class Failures(Case):
    def script(self, *args, event=None, **env):
        event = event or {"hook_event_name": "UserPromptSubmit", "prompt": "x", "cwd": "/"}
        return subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), *args], input=json.dumps(event), text=True,
                              capture_output=True, env={"PATH": "/usr/bin:/bin", **env}, timeout=30)

    def test_list_missing_or_broken(self):
        self.list.unlink()
        (self.home / ".claude-work").mkdir()
        self.refused(self.prompt(self.own), "list", str(self.list))
        for text in ("", "either owner github.com/someone", LIST + "work only ~/x", LIST + "either folder x",
                     LIST + "maybe owner x/y"):
            self.list.write_text(text)
            self.refused(self.prompt(self.own), str(self.list))

    def test_a_machine_with_neither_list_nor_work_account(self):
        self.list.unlink()
        self.allowed(self.prompt(self.stray))
        self.allowed(self.prompt(self.app, "~/.claude-third"))
        self.list.symlink_to("/nowhere")
        self.refused(self.prompt(self.own), str(self.list))

    def test_exit_codes(self):
        self.assertEqual(self.script("--list", str(self.list)).returncode, 0)
        self.list.write_text("broken")
        gone = self.script("--list", str(self.list))
        self.assertEqual((gone.returncode, gone.stdout), (2, ""))
        self.assertIn(str(self.list), gone.stderr)

    def test_no_environment_variable_picks_another_list(self):
        self.list.write_text("broken")
        for name in "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "ACCOUNT_GUARD_LIST":
            self.assertEqual(self.script("--list", str(self.list), **{name: str(self.home)}).returncode, 2)

    def test_settings_block_on_failure_and_pick_no_list(self):
        settings = json.loads((SCRIPT.parents[2] / "claude/settings.json").read_text())
        for event in "UserPromptSubmit", "PreCompact", "PreToolUse", "PreSkillShellCommand":
            entry, = [e for e in settings["hooks"][event] if "account_guard" in json.dumps(e)]
            hook, = entry["hooks"]
            self.assertNotIn("matcher", entry)
            self.assertEqual(hook["onFailure"], "block")
            self.assertGreater(hook["timeout"], guard.PATIENCE)
            self.assertNotIn("--list", hook["command"])

    def test_command_line_of_the_hook(self):
        settings = json.loads((SCRIPT.parents[2] / "claude/settings.json").read_text())
        command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(command.count("$(eval echo ~$(id -un))"), 1)
        command = command.replace("$(eval echo ~$(id -un))", str(self.home))  # the real home, whatever HOME says
        command = command.replace("/opt/homebrew/bin/", "/nowhere/").replace("/usr/bin/", "/nowhere/")
        tools = self.scratch / "bin"
        tools.mkdir()
        script = self.home / ".config/claude/account_guard.py"
        script.parent.mkdir(parents=True)

        def run(home=self.home):
            return subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, input="{}",
                                  env={"HOME": str(home), "PATH": str(tools)})

        script.write_text("raise SystemExit(7)")
        self.assertEqual(run().returncode, 0, "no Python and nothing to separate")
        (tools / "python3").symlink_to(sys.executable)
        self.assertEqual(run().returncode, 7, "python3 from PATH")
        script.unlink()
        self.assertEqual(run().returncode, 0, "the script isn't there yet")
        (self.home / ".claude-work").mkdir()
        for home in self.home, self.scratch:
            gone = run(home)
            self.assertEqual(gone.returncode, 2)
            self.assertIn("account-guard", gone.stderr)

    def main(self, **patches):
        with mock.patch.multiple(guard, **patches), mock.patch("sys.stdin", io.StringIO("{}")), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as said:
            return guard.main([]), said.getvalue()

    def test_crash(self):
        code, said = self.main(judge=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertEqual(code, 2)
        self.assertIn("boom", said)
        self.assertIn("Tell the user", said)

    def test_no_fault_invites_a_session_to_change_the_guard(self):
        text = SCRIPT.read_text() + (SCRIPT.parents[2] / "claude/settings.json").read_text()
        self.assertNotIn("Mend ", text)
        for broken in "", LIST + "maybe owner x/y":
            self.list.write_text(broken)
            self.refused(self.prompt(self.own), "Tell the user")
        self.list.unlink()
        self.list.symlink_to("/nowhere")
        self.refused(self.prompt(self.own), "Tell the user")

    def test_input_that_is_not_json(self):
        done = subprocess.run([sys.executable, str(SCRIPT)], input="nonsense", text=True, capture_output=True)
        self.assertEqual(done.returncode, 2)
        self.assertNotIn("Traceback", done.stderr)

    def test_slow(self):
        code, said = self.main(judge=lambda *a, **k: time.sleep(5), PATIENCE=0.1)
        self.assertEqual(code, 2)
        self.assertIn("again", said)


if __name__ == "__main__":
    unittest.main()
