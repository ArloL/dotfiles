"""Trust sync tests. Run: python3 -m unittest discover -s config/claude/tests"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sync-trust.sh")
TRUSTED = {"hasTrustDialogAccepted": True}


class SyncTrustTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.private = f"{self.home}/.claude.json"
        self.work = f"{self.home}/.claude-work/.claude.json"
        os.makedirs(f"{self.home}/.claude/sessions")
        os.makedirs(f"{self.home}/.claude-work/sessions")

    def write(self, file, projects, **rest):
        with open(file, "w") as f:
            json.dump({**rest, "projects": projects}, f, indent=2)
        os.chmod(file, 0o600)

    def read(self, file):
        with open(file) as f:
            return json.load(f)

    def sync(self):
        env = dict(os.environ, HOME=self.home, CLAUDE_CONFIG_DIR=f"{self.home}/.claude-work")
        return subprocess.run(["bash", SCRIPT], capture_output=True, text=True, env=env)

    def assert_syncs(self):
        p = self.sync()
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        return p

    def contents(self):
        return [Path(f).read_text() for f in (self.private, self.work)]

    def assert_refuses(self):
        before = self.contents()
        p = self.sync()
        self.assertEqual(p.returncode, 1)
        self.assertNotEqual(p.stderr, "")
        self.assertEqual(self.contents(), before)

    def test_copies_trust_both_ways(self):
        self.write(self.private, {"/a b": TRUSTED})
        self.write(self.work, {"/c": TRUSTED})
        self.assert_syncs()
        want = {"/a b": TRUSTED, "/c": TRUSTED}
        self.assertEqual(self.read(self.private)["projects"], want)
        self.assertEqual(self.read(self.work)["projects"], want)

    def test_copies_nothing_but_the_flag(self):
        self.write(self.private, {"/a": {**TRUSTED, "allowedTools": ["Bash"]}}, oauthAccount="private")
        self.write(self.work, {"/a": {"hasTrustDialogAccepted": False, "lastCost": 1.5}}, oauthAccount="work")
        self.assert_syncs()
        self.assertEqual(self.read(self.private),
                         {"oauthAccount": "private", "projects": {"/a": {**TRUSTED, "allowedTools": ["Bash"]}}})
        self.assertEqual(self.read(self.work),
                         {"oauthAccount": "work", "projects": {"/a": {**TRUSTED, "lastCost": 1.5}}})

    def test_does_not_spread_untrusted_folders(self):
        self.write(self.private, {"/a": {"hasTrustDialogAccepted": False}, "/b": {}})
        self.write(self.work, {})
        self.assert_syncs()
        self.assertEqual(self.read(self.work)["projects"], {})

    def test_backs_up_changed_files_unreadable_to_others(self):
        self.write(self.private, {"/a": TRUSTED})
        self.write(self.work, {"/c": TRUSTED})
        self.assert_syncs()
        for file, old in ((self.private, "/a"), (self.work, "/c")):
            self.assertEqual(self.read(f"{file}.before-trust-sync")["projects"], {old: TRUSTED})
            for name in (file, f"{file}.before-trust-sync"):
                self.assertEqual(os.stat(name).st_mode & 0o777, 0o600)

    def test_leaves_files_in_sync_alone(self):
        self.write(self.private, {"/a": TRUSTED})
        self.write(self.work, {"/a": TRUSTED})
        inodes = [os.stat(f).st_ino for f in (self.private, self.work)]
        self.assert_syncs()
        self.assertEqual([os.stat(f).st_ino for f in (self.private, self.work)], inodes)
        self.assertFalse(os.path.exists(f"{self.private}.before-trust-sync"))

    def test_refuses_while_either_account_has_a_session(self):
        self.write(self.private, {"/a": TRUSTED})
        self.write(self.work, {})
        for account in (".claude", ".claude-work"):
            with self.subTest(account):
                session = f"{self.home}/{account}/sessions/{os.getpid()}.json"
                open(session, "w").close()
                self.assert_refuses()
                os.remove(session)

    def test_ignores_sessions_that_crashed(self):
        self.write(self.private, {"/a": TRUSTED})
        self.write(self.work, {})
        gone = subprocess.Popen(["true"])
        gone.wait()
        open(f"{self.home}/.claude/sessions/{gone.pid}.json", "w").close()
        self.assert_syncs()
        self.assertEqual(self.read(self.work)["projects"], {"/a": TRUSTED})

    def test_refuses_a_file_without_projects(self):
        self.write(self.private, {"/a": TRUSTED})
        for content in ("", "{}", "{broken"):
            with self.subTest(content):
                with open(self.work, "w") as f:
                    f.write(content)
                self.assert_refuses()


if __name__ == "__main__":
    unittest.main()
