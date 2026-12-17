#!/usr/bin/env python3
"""The first-reads guard on a scratch team repo, run as Claude Code runs it:
hook JSON on stdin, a transcript in Claude Code's JSONL shape.

  python3 tests/integration_first_reads.py
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
GUARD = os.path.join(ROOT, "team", "first-reads-guard.py")
TEAM_MD = os.path.realpath(os.path.join(ROOT, "team", "TEAM.md"))
OPS = "# Ops\n\n## Access\na\nb\n\n## Team\nt1\nt2\nt3\n\n## Deploy\nd\n"


def sh(*cmd, cwd, stdin=None):
    return subprocess.run(cmd, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=30)


def lines(path):
    with open(path) as f:
        return len(f.read().split("\n"))


class FirstReadsGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "scratch")
        os.makedirs(os.path.join(self.repo, ".claude"))
        os.makedirs(os.path.join(self.repo, "docs"))
        with open(os.path.join(self.repo, ".claude", "team.json"), "w") as f:
            json.dump({"firstReads": ["docs/PHILOSOPHY.md", "docs/OPS.md (Team)"]}, f)
        with open(os.path.join(self.repo, "docs", "PHILOSOPHY.md"), "w") as f:
            f.write("".join(f"line {i}\n" for i in range(1, 41)))
        with open(os.path.join(self.repo, "docs", "OPS.md"), "w") as f:
            f.write(OPS)
        for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                    ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"]):
            self.assertEqual(sh(*cmd, cwd=self.repo).returncode, 0)
        common = sh("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.repo).stdout.strip()
        os.makedirs(os.path.join(common, "lc-team"))
        open(os.path.join(common, "lc-team", "on"), "w").close()
        self.marks = os.path.join(common, "lc-team", "first-reads")
        self.transcript = os.path.join(self.tmp, "t.jsonl")
        open(self.transcript, "w").close()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self, path, start, num, total):
        rec = {"type": "user", "toolUseResult": {"type": "text", "file": {
            "filePath": path, "startLine": start, "numLines": num, "totalLines": total}}}
        with open(self.transcript, "a") as f:
            f.write(json.dumps(rec) + "\n")

    def session_start(self, text):
        rec = {"type": "attachment", "attachment": {"type": "hook_success", "hookEvent": "SessionStart",
                                                    "content": text}}
        with open(self.transcript, "a") as f:
            f.write(json.dumps(rec) + "\n")

    def run_guard(self, tool="Edit", tool_input=None, sid="s1", **extra):
        data = {"session_id": sid, "transcript_path": self.transcript, "cwd": self.repo,
                "hook_event_name": "PreToolUse", "tool_name": tool,
                "tool_input": tool_input or {"file_path": "x"}, **extra}
        r = sh("python3", GUARD, cwd=self.repo, stdin=json.dumps(data))
        self.assertEqual(r.stderr, "")
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None

    def test_refuses_until_every_read_is_whole(self):
        out = self.run_guard()
        self.assertEqual(out["permissionDecision"], "deny")
        reason = out["permissionDecisionReason"]
        for label in ("TEAM.md;", "docs/PHILOSOPHY.md;", "docs/OPS.md (Team)"):
            self.assertIn(label, reason)

        self.read(TEAM_MD, 1, lines(TEAM_MD), lines(TEAM_MD))
        phil = os.path.join(self.repo, "docs", "PHILOSOPHY.md")
        self.read(phil, 1, 20, 41)
        out = self.run_guard()
        self.assertIn("docs/PHILOSOPHY.md", out["permissionDecisionReason"])
        self.assertNotIn("TEAM.md;", out["permissionDecisionReason"])

        self.read(phil, 21, 21, 41)
        self.read(os.path.join(self.repo, "docs", "OPS.md"), 1, 8, 15)
        out = self.run_guard()
        self.assertEqual(out["permissionDecisionReason"].count("docs/OPS.md (Team)"), 1)

        self.read(os.path.join(self.repo, "docs", "OPS.md"), 9, 3, 15)
        self.assertIsNone(self.run_guard())
        self.assertTrue(os.path.exists(os.path.join(self.marks, "s1")))

    def test_chunks_to_the_last_numbered_line_are_whole(self):
        # Read's totalLines counts the empty string after the last newline: 41 for 40 lines.
        self.read(TEAM_MD, 1, lines(TEAM_MD), lines(TEAM_MD))
        self.read(os.path.join(self.repo, "docs", "OPS.md"), 1, 15, 15)
        phil = os.path.join(self.repo, "docs", "PHILOSOPHY.md")
        self.read(phil, 1, 20, 41)
        self.read(phil, 21, 19, 41)
        self.assertIn("docs/PHILOSOPHY.md", self.run_guard()["permissionDecisionReason"])
        self.read(phil, 40, 1, 41)
        self.assertIsNone(self.run_guard())

    def test_session_start_injection_counts_as_whole(self):
        self.read(TEAM_MD, 1, lines(TEAM_MD), lines(TEAM_MD))
        self.read(os.path.join(self.repo, "docs", "OPS.md"), 1, 15, 15)
        self.session_start("===== docs/PHILOSOPHY.md =====\nline 1\n")
        self.assertIsNone(self.run_guard())

    def test_only_change_calls_and_main_sessions_are_held(self):
        self.assertIsNone(self.run_guard(tool="Read"))
        self.assertIsNone(self.run_guard(tool="Bash", tool_input={"command": "git status"}))
        self.assertEqual(self.run_guard(tool="Bash", tool_input={"command": "cd x && lc say '#a' hi"})["permissionDecision"], "deny")
        self.assertEqual(self.run_guard(tool="Bash", tool_input={"command": "lc gate file r1 <<'EOF'"})["permissionDecision"], "deny")
        self.assertEqual(self.run_guard(tool="Agent", tool_input={"prompt": "p"})["permissionDecision"], "deny")
        self.assertIsNone(self.run_guard(agent_id="a1"))

    def test_off_outside_team_mode(self):
        common = sh("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.repo).stdout.strip()
        os.remove(os.path.join(common, "lc-team", "on"))
        self.assertIsNone(self.run_guard())


if __name__ == "__main__":
    unittest.main()
