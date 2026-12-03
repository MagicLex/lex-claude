#!/usr/bin/env python3
"""Run `lc handoff` and the Claude Stop hook (succeed.sh check) in a throwaway repo and home.

python3 tests/integration_handoff.py
No model requests are made. The transcript line is test input in Claude Code's format.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]


class HandoffIntegration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="lc-handoff-test-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo, self.tree = self.home / "repo", self.home / "tree"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "init"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", str(self.tree)], check=True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("LEX_CLAUDE_", "CLAUDE_", "CMUX_"))}
        self.env.update(HOME=str(self.home), CLAUDE_CONFIG_DIR=str(self.home / ".claude"),
                        LEX_CLAUDE_NO_AUTO_UPDATE="1", LEX_CLAUDE_NO_USAGE="1")
        self.transcript = self.home / "session.jsonl"
        usage = {"input_tokens": 1000, "cache_read_input_tokens": 700000, "cache_creation_input_tokens": 0}
        self.transcript.write_text(json.dumps({"type": "assistant", "message": {"usage": usage}}) + "\n")

    def lc(self, *args):
        result = subprocess.run(["bash", str(ROOT / "bin/lex-claude"), "handoff", *args], cwd=self.tree,
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def stop(self):
        event = {"session_id": str(uuid.uuid4()), "transcript_path": str(self.transcript),
                 "cwd": str(self.tree), "hook_event_name": "Stop"}
        result = subprocess.run(["bash", str(ROOT / "succeed.sh"), "check"], input=json.dumps(event),
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def test_switch_is_shared_by_worktrees(self):
        self.assertEqual(self.lc(), "handoff: on")
        self.assertEqual(self.stop()["decision"], "block")
        self.assertEqual(self.lc("off"), f"handoff: off for {self.repo.resolve()}")
        self.assertTrue((self.repo / ".git/lc-handoff-off").exists())
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.lc("on"), "handoff: on")
        self.assertEqual(self.stop()["decision"], "block")


if __name__ == "__main__":
    unittest.main()
