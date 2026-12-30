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

    def run_it(self, *cmd, stdin=""):
        return subprocess.run(cmd, cwd=ROOT, env=self.env, input=stdin, capture_output=True, text=True, timeout=120)

    def test_list_leaves_it_out(self):
        r = self.run_it("python3", "accounts.py", "--json")
        self.assertEqual([a["name"] for a in json.loads(r.stdout)], ["main", "alt2"], r.stderr)

    def test_pick_skips_it_in_the_stored_rows(self):
        rows = [{"name": n, "live": 0, "limits": [{"label": "week", "scoped": False, "percent": p}]}
                for n, p in (("main", 50), ("alt", 0), ("alt2", 60))]
        (self.home / ".claude/lex-claude/state/accounts.json").write_text(json.dumps(rows))
        self.assertEqual(self.run_it("python3", "accounts.py", "pick", "claude-opus-5-6").stdout.strip(), "main")

    def test_its_session_leaves_at_a_limit(self):
        self.env["CLAUDE_CONFIG_DIR"] = str(self.home / ".claude-alt")
        r = self.run_it("python3", "accounts.py", "on-limit", stdin='{"session_id": "s1", "error": "rate_limit"}')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("s1 alt - error=rate_limit full=True", (self.home / ".claude/lex-claude/state/accounts-moves.log").read_text())

    def test_login_names_the_file(self):
        r = self.run_it("python3", "accounts.py", "login", "alt")
        self.assertEqual(r.returncode, 1)
        self.assertIn("account alt is out of use", r.stderr)

    def test_no_lane_starts_on_it(self):
        self.env["PATH"] = "/usr/bin:/bin"  # no cmux: a lane that is not refused stops there and opens nothing
        r = self.run_it("bash", "lane.sh", "--account", "alt", "a task")
        self.assertEqual(r.returncode, 1)
        self.assertIn("account alt is out of use", r.stderr)
        self.assertIn("cmux missing", self.run_it("bash", "lane.sh", "--account", "alt2", "a task").stderr)
        self.assertIn("usage: lc lane", self.run_it("bash", "lane.sh", "--account", "alt", "--help").stderr)

    def test_no_session_moves_to_it(self):
        r = self.run_it("bash", "move.sh", "--to", "alt", "--dry-run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("account alt is out of use", r.stderr)
        self.assertNotIn("out of use", self.run_it("bash", "move.sh", "--to", "alt2", "--dry-run").stderr)


if __name__ == "__main__":
    unittest.main()
