#!/usr/bin/env python3
"""Check the context-token counts of the statusline and the succession trigger.

Claude Code 2.1.337 measures context_window.used_percentage against its
auto-compact window (400k here), not the model's 1M window, and auto-compacts
near 368k. The statusline must show the live context, and the Stop hook must
fire before that compaction.

python3 tests/integration_context_tokens.py
"""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
USAGE = {"input_tokens": 2, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 340000, "output_tokens": 500}


class ContextTokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = {**os.environ, "HOME": str(self.home)}
        for k in ("LEX_CLAUDE_DISABLE", "LEX_CLAUDE_HANDOFF_DISABLE", "LEX_CLAUDE_HANDOFF_TOKENS", "LEX_CLAUDE_HANDOFF_TOKENS_GATE"):
            self.env.pop(k, None)

    def tearDown(self):
        self.tmp.cleanup()

    def test_statusline_shows_live_context(self):
        payload = {
            "cwd": str(self.home),
            "context_window": {
                "total_input_tokens": 341002,
                "total_output_tokens": 500,
                "context_window_size": 1000000,
                "current_usage": USAGE,
                "used_percentage": 85,
                "remaining_percentage": 15,
            },
        }
        out = subprocess.run(["bash", str(ROOT / "statusline-command.sh")], input=json.dumps(payload),
                             text=True, capture_output=True, env=self.env, timeout=10)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(re.findall(r"tok:(\d+)k", out.stdout), ["341"], out.stdout)

    def test_handoff_fires_before_auto_compaction(self):
        session = str(uuid.uuid4())
        transcript = self.home / "t.jsonl"
        transcript.write_text(json.dumps({"type": "assistant", "message": {"usage": USAGE}}) + "\n")
        event = {"session_id": session, "transcript_path": str(transcript), "hook_event_name": "Stop"}
        out = subprocess.run(["bash", str(ROOT / "succeed.sh"), "check"], input=json.dumps(event),
                             text=True, capture_output=True, env=self.env, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        decision = json.loads(out.stdout)
        self.assertEqual(decision["decision"], "block")
        self.assertIn("HANDOFF DUE", decision["reason"])

    def test_gate_role_has_its_own_threshold(self):
        repo = self.home / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
        roles = repo / ".git" / "lc-team" / "roles"
        roles.mkdir(parents=True)
        env = {**self.env, "LEX_CLAUDE_HANDOFF_TOKENS": "300000", "LEX_CLAUDE_HANDOFF_TOKENS_GATE": "400000"}

        def check(role, cache_read):
            session = str(uuid.uuid4())
            if role:
                (roles / session.upper()).write_text(role + "\n")
            transcript = self.home / f"{session}.jsonl"
            usage = {**USAGE, "cache_read_input_tokens": cache_read}
            transcript.write_text(json.dumps({"type": "assistant", "message": {"usage": usage}}) + "\n")
            event = {"session_id": session, "transcript_path": str(transcript), "hook_event_name": "Stop", "cwd": str(repo)}
            out = subprocess.run(["bash", str(ROOT / "succeed.sh"), "check"], input=json.dumps(event),
                                 text=True, capture_output=True, env=env, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            return out.stdout.strip()

        self.assertEqual(check("gate", 340000), "")
        self.assertIn("threshold 400k", check("gate", 410000))
        self.assertIn("threshold 300k", check("lane", 340000))
        self.assertIn("threshold 300k", check(None, 340000))


if __name__ == "__main__":
    unittest.main()
