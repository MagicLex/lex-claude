#!/usr/bin/env python3
"""An account with .lc-off in its dir is listed by nobody, and no lane or move starts on it.

python3 tests/integration_account_off.py
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AccountOff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for d in (".claude/lex-claude/state", ".claude-alt", ".claude-alt2"):
            (self.home / d).mkdir(parents=True)
        (self.home / ".claude-alt/.lc-off").touch()
        self.env = {**os.environ, "HOME": str(self.home)}
        self.env.pop("LEX_CLAUDE_ALT_DIR", None)

    def run_it(self, *cmd):
        return subprocess.run(cmd, cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=120)

    def test_list_leaves_it_out(self):
        r = self.run_it("python3", "accounts.py", "--json")
        self.assertEqual([a["name"] for a in json.loads(r.stdout)], ["main", "alt2"], r.stderr)

    def test_no_lane_starts_on_it(self):
        r = self.run_it("bash", "lane.sh", "--account", "alt", "--help")
        self.assertEqual(r.returncode, 1)
        self.assertIn("account alt is out of use", r.stderr)
        self.assertIn("usage: lc lane", self.run_it("bash", "lane.sh", "--account", "alt2", "--help").stderr)

    def test_no_session_moves_to_it(self):
        r = self.run_it("bash", "move.sh", "--to", "alt", "--dry-run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("account alt is out of use", r.stderr)
        self.assertNotIn("out of use", self.run_it("bash", "move.sh", "--to", "alt2", "--dry-run").stderr)


if __name__ == "__main__":
    unittest.main()
