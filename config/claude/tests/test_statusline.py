"""Status line tests. Run: python3 -m unittest discover -s config/claude/tests"""

import json
import os
import subprocess
import tempfile
import unittest

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(SRC, "sample.json")
LINE = "cw:8% 5h:24% 5hr:0h00m 7d:41%\n"


class StatuslineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = self.tmp.name
        self.env = dict(os.environ, HOME=self.home, CLAUDE_CONFIG_DIR=self.home)

    def render(self):
        with open(SAMPLE) as sample:
            return subprocess.run(["bash", f"{SRC}/statusline-command.sh"], stdin=sample, capture_output=True,
                                  text=True, env=self.env)

    def test_passes_its_input_to_cclogged(self):
        os.makedirs(f"{self.home}/.local/bin")
        stub = f"{self.home}/.local/bin/cclogged"
        with open(stub, "w") as f:
            f.write('#!/bin/sh\necho "$@" > "$HOME/args"\ncat > "$HOME/input"\necho noise\nexit 1\n')
        os.chmod(stub, 0o755)
        self.assertEqual(self.render().stdout, LINE)
        with open(f"{self.home}/args") as args, open(f"{self.home}/input") as got, open(SAMPLE) as sample:
            self.assertEqual(args.read(), "pct\n")
            self.assertEqual(json.load(got), json.load(sample))

    def test_works_without_cclogged(self):
        p = self.render()
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, LINE, ""))


if __name__ == "__main__":
    unittest.main()
