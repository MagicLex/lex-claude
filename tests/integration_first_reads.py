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
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
GUARD = os.path.join(ROOT, "team", "first-reads-guard.py")
TEAM_PY = os.path.join(ROOT, "team", "team.py")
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

    def index_repo(self):
        with open(os.path.join(self.repo, ".claude", "team.json"), "w") as f:
            json.dump({"firstReads": ["docs/PHILOSOPHY.md", "docs/TODO.md (index)"]}, f)
        with open(os.path.join(self.repo, "docs", "TODO.md"), "w") as f:
            f.write("# TODO\n\n## Open\n\n" + "".join(f"- item {i} {'x' * 300}\n  detail\n" for i in range(400))
                    + "\n| Rule | State |\n|---|---|\n| one rule | PASS |\n\n**A term**\nits text\n")
        self.read(TEAM_MD, 1, lines(TEAM_MD), lines(TEAM_MD))
        self.read(os.path.join(self.repo, "docs", "PHILOSOPHY.md"), 1, 41, 41)

    def bash(self, stdout):
        with open(self.transcript, "a") as f:
            f.write(json.dumps({"type": "user", "toolUseResult": {"stdout": stdout, "stderr": ""}}) + "\n")

    def test_index_entry_needs_the_whole_index(self):
        self.index_repo()
        reason = self.run_guard()["permissionDecisionReason"]
        self.assertIn("index of: docs/TODO.md.", reason)
        self.assertNotIn("in full, with the Read tool", reason)

        first = sh("python3", TEAM_PY, "index", "docs/TODO.md", cwd=self.repo)
        second = sh("python3", TEAM_PY, "index", "docs/TODO.md", "2", cwd=self.repo)
        for out in (first, second):
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertLess(len(out.stdout), 30000)
        self.assertIn("\n3: ## Open\n", first.stdout)
        self.assertIn("Next: lc team index docs/TODO.md 2", first.stdout)
        self.assertIn(": one rule", second.stdout)
        self.assertIn(": **A term**", second.stdout)
        self.assertNotIn("Rule | State", second.stdout)
        self.assertEqual((first.stdout + second.stdout).count(": - item "), 400)
        self.assertNotEqual(sh("python3", TEAM_PY, "index", "docs/TODO.md", "3", cwd=self.repo).returncode, 0)

        self.bash(first.stdout)
        self.bash(second.stdout[:5000])
        self.assertIsNotNone(self.run_guard())
        self.bash(second.stdout)
        self.assertIsNone(self.run_guard())

    def test_index_counts_however_the_path_is_written(self):
        self.index_repo()
        todo = os.path.join(self.repo, "docs", "TODO.md")
        for part, form in (("1", "./docs/TODO.md"), ("2", todo)):
            out = sh("python3", TEAM_PY, "index", form, part, cwd=self.repo)
            self.assertIn(f"===== index docs/TODO.md {part}/2 =====\nEntries are cut at 90 characters", out.stdout)
            self.assertIsNotNone(self.run_guard())
            self.bash(out.stdout)
        self.assertIsNone(self.run_guard())
        self.assertNotEqual(sh("python3", TEAM_PY, "index", "../t.jsonl", cwd=self.repo).returncode, 0)

    def test_a_whole_read_serves_an_index_entry(self):
        self.index_repo()
        todo = os.path.join(self.repo, "docs", "TODO.md")
        self.read(todo, 1, 10, lines(todo))
        self.assertIsNotNone(self.run_guard())
        self.read(todo, 1, lines(todo), lines(todo))
        self.assertIsNone(self.run_guard())

    def test_an_index_entry_is_named_and_its_whole_read_is_not_refused(self):
        self.index_repo()
        out = sh("python3", TEAM_PY, "first-reads", cwd=self.repo).stdout
        self.assertIn("docs/TODO.md by its index, lc team index docs/TODO.md, then in full each part the work touches\n", out)
        todo = os.path.join(self.repo, "docs", "TODO.md")
        self.assertIsNone(self.run_guard(tool="Read", tool_input={"file_path": todo}))

    def test_a_whole_read_of_a_sectioned_doc_is_refused(self):
        ops = os.path.join(self.repo, "docs", "OPS.md")
        for whole in ({}, {"allow_large": True}, {"offset": 1, "limit": 500}, {"offset": 3}):
            out = self.run_guard(tool="Read", tool_input={"file_path": ops, **whole})
            self.assertEqual(out["permissionDecision"], "deny", whole)
            self.assertIn("offset 7, limit 5.", out["permissionDecisionReason"])
        for part in ({"offset": 7, "limit": 5}, {"offset": 1, "limit": 11}, {"offset": 12}):
            self.assertIsNone(self.run_guard(tool="Read", tool_input={"file_path": ops, **part}), part)
        self.assertIsNone(self.run_guard(tool="Read", tool_input={
            "file_path": os.path.join(self.repo, "docs", "PHILOSOPHY.md")}))

        self.read(TEAM_MD, 1, lines(TEAM_MD), lines(TEAM_MD))
        self.read(os.path.join(self.repo, "docs", "PHILOSOPHY.md"), 1, 41, 41)
        self.read(ops, 7, 5, 15)
        self.assertIsNone(self.run_guard())
        self.assertIsNotNone(self.run_guard(tool="Read", tool_input={"file_path": ops}))
        self.assertIsNone(self.run_guard(tool="Read", tool_input={"file_path": ops}, agent_id="a1"))

        other = os.path.join(self.tmp, "other", "docs")
        os.makedirs(other)
        shutil.copy(ops, other)
        self.assertEqual(sh("git", "init", "-q", cwd=other).returncode, 0)
        self.assertIsNone(self.run_guard(tool="Read", tool_input={"file_path": os.path.join(other, "OPS.md")}))

    def test_a_briefing_asks_for_the_section_only(self):
        with open(os.path.join(self.repo, ".claude", "team.json"), "w") as f:
            json.dump({"firstReads": ["docs/PHILOSOPHY.md", "docs/OPS.md (Team)", "docs/TODO.md"]}, f)
        printed = sh("python3", TEAM_PY, "first-reads", cwd=self.repo).stdout
        self.assertEqual(printed, "docs/PHILOSOPHY.md\ndocs/OPS.md lines 7 to 11 only, its section Team\ndocs/TODO.md\n")
        path = os.path.join(self.tmp, "b.md")

        def rc(ops, rest=""):
            with open(path, "w") as f:
                f.write(f"First: read TEAM.md, docs/PHILOSOPHY.md, {ops}, docs/TODO.md in full.{rest}\n")
            return sh("python3", TEAM_PY, "check-briefing", path, cwd=self.repo).returncode

        for ops in ("docs/OPS.md", "docs/OPS.md (Team, Limits, every RonDB passage)", "OPS.md lines 1 to 15",
                    "docs/OPS.md Team and Deploy", "docs/OPS.md (Deploy)"):
            self.assertEqual(rc(ops), 1, ops)
        for ops in ("docs/OPS.md (Team)", "OPS.md lines 1 to 12", "docs/OPS.md lines 7-12 (Team)", "OPS.md section Team",
                    "docs/OPS.md lines 7 to 11 only, its section Team"):
            self.assertEqual(rc(ops), 0, ops)
        self.assertEqual(rc("docs/OPS.md (Team)", " Of the rest of OPS.md, read Deploy (line 12 on)."), 0)
        with open(path, "w") as f:
            f.write("The hourly round is OPS.md:9, and its LOWs go to TODO.\n")
        self.assertEqual(sh("python3", TEAM_PY, "check-briefing", path, cwd=self.repo).returncode, 0)

    def test_a_briefing_names_what_a_step_waits_for(self):
        path = os.path.join(self.tmp, "b.md")

        def run(line):
            with open(path, "w") as f:
                f.write(f"State: r98 is built.\n{line}\n")
            return sh("python3", TEAM_PY, "check-briefing", path, cwd=self.repo)

        for line in ("The prod roll is tonight.", "Tomorrow: the RonDB round.", "Land it later today.", "Publish this evening.",
                     "It's the lane's roll tonight, isn't it."):
            r = run(line)
            self.assertEqual(r.returncode, 1, line)
            self.assertIn("line 2", r.stderr, line)
        for line in ("After r98 is on both hosts, at once: the RonDB round.", "19:05 to 19:12: no harness restart, the token renews then.",
                     'Lex: "i dont like that we say shit like tonight and tomorrow".',
                     "Picard quotes him: 'like tonight and tomorrow'."):
            self.assertEqual(run(line).returncode, 0, line)

    def test_session_start_names_the_lines(self):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": self.repo, "LEX_CLAUDE_HOOK_BUDGET": "620"}
        out = subprocess.run(["bash", os.path.join(ROOT, "hook.sh")], cwd=self.repo, env=env, text=True,
                             input=json.dumps({"source": "startup", "session_id": "s9"}), capture_output=True, timeout=60).stdout
        self.assertIn("docs/PHILOSOPHY.md; docs/OPS.md lines 7 to 11 only, its section Team", out)
        self.assertIn(f"- {self.repo}/docs/OPS.md lines 7 to 11 only, its section Team\n", out)
        # A resumed session holds what it read before: neither list asks for it again.
        self.assertEqual(out.count("skip every one whose text this conversation already holds"), 2)

    def test_codex_prompt_fits_one_argument(self):
        # Linux takes 128 KiB in one argument, macOS 1 MiB for all of them.
        with open(os.path.join(self.repo, "docs", "OPS.md"), "a") as f:
            f.write("x" * 79 + "\n" + ("y" * 79 + "\n") * 15000)
        env = {k: v for k, v in os.environ.items() if k != "LEX_CLAUDE_HOOK_BUDGET"}
        env["CLAUDE_PROJECT_DIR"] = self.repo
        r = subprocess.run(["bash", os.path.join(ROOT, "bin", "lex-claude"), "codex", "--print", "do it"],
                           cwd=self.repo, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(subprocess.run(["/usr/bin/true", r.stdout]).returncode, 0)
        self.assertLess(len(r.stdout.encode()), 128 * 1024)
        self.assertIn("===== docs/PHILOSOPHY.md =====\nline 1\n", r.stdout)
        self.assertIn(f"- {self.repo}/docs/OPS.md lines 7 to 11 only, its section Team\n", r.stdout)
        self.assertTrue(r.stdout.endswith("===== user prompt =====\ndo it\n"), r.stdout[-200:])

    def test_codex_start_shows_the_open_lines_that_wait_for_it(self):
        def start(cwd):
            event = {"hook_event_name": "SessionStart", "session_id": str(uuid.uuid4()), "cwd": cwd}
            env = {k: v for k, v in os.environ.items() if not k.startswith(("LEX_CLAUDE_", "LEX_CODEX_"))}
            r = subprocess.run(["python3", os.path.join(ROOT, "codex.py"), "hook"], cwd=self.tmp, input=json.dumps(event),
                               env={**env, "HOME": self.tmp}, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]

        self.assertNotIn("wait for a Codex session", start(self.repo))  # no open doc named
        with open(os.path.join(self.repo, ".claude", "team.json"), "w") as f:
            json.dump({"drift": {"open": "docs/TODO.md"}}, f)
        with open(os.path.join(self.repo, "docs", "TODO.md"), "w") as f:
            f.write("# TODO\n\n- For Codex: is your part live?\n- For Claude: another line\n")
        text = start(self.repo)
        self.assertIn("docs/TODO.md wait for a Codex session", text)
        self.assertIn("\n- For Codex: is your part live?", text)
        self.assertNotIn("another line", text)
        # Main's text holds, not that of a checkout behind it.
        for cmd in (["git", "add", "-A"], ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "todo"],
                    ["git", "update-ref", "refs/remotes/origin/main", "HEAD"]):
            self.assertEqual(sh(*cmd, cwd=self.repo).returncode, 0)
        with open(os.path.join(self.repo, "docs", "TODO.md"), "w") as f:
            f.write("# TODO\n")
        self.assertIn("- For Codex: is your part live?", start(self.repo))
        self.assertNotIn("wait for a Codex session", start(self.tmp))  # outside a repo

    def test_codex_prompt_does_not_wait_on_an_open_stdin(self):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": self.repo}
        r, w = os.pipe()
        try:
            out = subprocess.run(["bash", os.path.join(ROOT, "bin", "lex-claude"), "codex", "--print", "--lite"],
                                 cwd=self.repo, env=env, stdin=r, capture_output=True, text=True, timeout=20)
        finally:
            os.close(r)
            os.close(w)
        self.assertIn("===== team mode =====", out.stdout)

    def test_session_start_injection_counts_as_whole(self):
        self.read(TEAM_MD, 1, lines(TEAM_MD), lines(TEAM_MD))
        self.read(os.path.join(self.repo, "docs", "OPS.md"), 1, 15, 15)
        self.session_start("===== docs/PHILOSOPHY.md =====\nline 1\n")
        self.assertIsNone(self.run_guard())

    def test_only_change_calls_and_main_sessions_are_held(self):
        self.assertIsNone(self.run_guard(tool="Read"))
        self.assertIsNone(self.run_guard(tool="Read", tool_input={"file_path": "/nowhere/docs/OPS.md"}))
        self.assertIsNone(self.run_guard(tool="Bash", tool_input={"command": "git status"}))
        self.assertEqual(self.run_guard(tool="Bash", tool_input={"command": "cd x && lc say '#a' hi"})["permissionDecision"], "deny")
        self.assertEqual(self.run_guard(tool="Bash", tool_input={"command": "lc gate file r1 <<'EOF'"})["permissionDecision"], "deny")
        self.assertEqual(self.run_guard(tool="Agent", tool_input={"prompt": "p"})["permissionDecision"], "deny")
        self.assertIsNone(self.run_guard(agent_id="a1"))

    def test_a_helper_with_a_process_of_its_own_passes(self):
        # A process named claude above the hook, as Claude Code starts it: exec -a sets the name, sh -c stands between.
        for flags, held in (("--agent-id reader@s --agent-name reader", False), ("--name lane-1", True)):
            data = json.dumps({"session_id": f"held-{held}", "transcript_path": self.transcript, "cwd": self.repo,
                               "hook_event_name": "PreToolUse", "tool_name": "Write", "tool_input": {"file_path": "x"}})
            r = sh("bash", "-c", f"exec -a /x/bin/claude bash -c 'python3 {GUARD}; true' {flags}", cwd=self.repo, stdin=data)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertEqual("deny" in r.stdout, held, flags)

    def test_off_outside_team_mode(self):
        common = sh("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.repo).stdout.strip()
        os.remove(os.path.join(common, "lc-team", "on"))
        self.assertIsNone(self.run_guard())


if __name__ == "__main__":
    unittest.main()
