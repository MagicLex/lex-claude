#!/usr/bin/env python3
"""lc team drift on a scratch team repo, a scratch gate dir, scratch transcripts
and a scratch room. The pr and jira cases read GitHub (gh) and Jira (acli) for
real: a merged pull request of this repo and a Done ticket.

  python3 tests/integration_drift.py
"""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
TEAM_PY = os.path.join(ROOT, "team", "team.py")
WINDDOWN = os.path.join(ROOT, "team", "winddown.py")
MERGED_PR = "MagicLex/lex-claude#1"
DONE_KEY = "HABLE-386"
KICKOFF = open(os.path.join(ROOT, "team", "LANE.md")).readline().strip()


class Drift(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.repo = os.path.join(self.tmp, "scratch")
        self.gate = os.path.join(self.tmp, "gate")
        self.evidence = os.path.join(self.tmp, "evidence")
        self.home = os.path.join(self.tmp, "claude-home")
        self.room = os.path.join(self.tmp, "room")
        for d in (os.path.join(self.repo, ".claude"), os.path.join(self.repo, "docs"), os.path.join(self.gate, "queue"),
                  os.path.join(self.gate, "done"), os.path.join(self.evidence, "kept"),
                  os.path.join(self.evidence, "private"), self.room):
            os.makedirs(d)
        self.config()
        self.doc("TODO.md", "# TODO\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def git(self, *args):
        r = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)

    def config(self, **drift):
        cfg = {"gateDir": self.gate, "drift": {
            "docs": ["docs/TODO.md"], "open": "docs/TODO.md", "evidence": [self.evidence + "/"],
            "skip": [self.evidence + "/private/"], "repos": {"lc": "MagicLex/lex-claude"}, "jira": ["HABLE"], **drift}}
        with open(os.path.join(self.repo, ".claude", "team.json"), "w") as f:
            json.dump(cfg, f)

    def doc(self, name, text):
        with open(os.path.join(self.repo, "docs", name), "w") as f:
            f.write(text)

    def drift(self, *args):
        env = {**os.environ, "LC_DRIFT_CLAUDE_HOMES": self.home, "LC_IRC_STATE": self.room, "LC_IRC_OWNER": "Lex"}
        return subprocess.run(["python3", TEAM_PY, "drift", *args], cwd=self.repo, capture_output=True, text=True,
                              timeout=300, env=env, stdin=subprocess.DEVNULL)

    def transcript(self, *rows, of=None):
        slug = "".join(c if c.isalnum() else "-" for c in of or self.repo)
        os.makedirs(os.path.join(self.home, "projects", slug), exist_ok=True)
        with open(os.path.join(self.home, "projects", slug, "s.jsonl"), "a") as f:
            for row in rows:
                f.write(json.dumps(row, separators=(",", ":")) + "\n")

    def test_evidence_paths_that_are_gone_and_never_a_skipped_one(self):
        open(os.path.join(self.evidence, "kept", "run.log"), "w").close()
        self.doc("TODO.md", f"# TODO\n\n- kept (`{self.evidence}/kept/run.log`), the folder {self.evidence}/kept/.\n"
                 f"- gone: {self.evidence}/gone/run.log, and {self.evidence}/kept/other.log.\n"
                 f"- patterns {self.evidence}/<YYYYMMDD>-<key>/, {self.evidence}/gone/probe-*.log and a private one {self.evidence}/private/none.md\n")
        r = self.drift("--only", "evidence")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            f"docs/TODO.md:4: evidence: {self.evidence}/gone/run.log does not exist",
            f"docs/TODO.md:4: evidence: {self.evidence}/kept/other.log does not exist"])

    def test_worktrees_that_are_gone_in_the_open_doc_only(self):
        os.makedirs(os.path.join(self.tmp, "worktrees"))
        self.git("worktree", "add", "-q", "-b", "kept", os.path.join(self.tmp, "worktrees", "scratch-kept"))
        self.doc("TODO.md", "# TODO\n\n- parked in worktrees/scratch-kept and in `worktrees/scratch-gone`.\n"
                 f"- by full path {self.tmp}/worktrees/scratch-kept, {self.tmp}/worktrees/scratch-lost; "
                 "a pattern worktrees/scratch-<topic>\n")
        self.doc("LOG.md", "# Log\n\n- built in worktrees/scratch-old\n")
        self.config(docs=["docs/TODO.md", "docs/LOG.md"])
        r = self.drift("--only", "worktree")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "docs/TODO.md:3: worktree: worktrees/scratch-gone does not exist",
            f"docs/TODO.md:4: worktree: {self.tmp}/worktrees/scratch-lost does not exist"])

    def test_gate_ids_with_no_verdict_and_a_pass_that_is_not_one(self):
        for where, rid in (("done", "feat-a-1234567"), ("done", "feat-b-1234567"), ("queue", "feat-c-1234567"),
                           ("done", "feat-d-1234567"), ("done", "feat-d-1234567-r2")):
            open(os.path.join(self.gate, where, rid + ".md"), "w").close()
        with open(os.path.join(self.gate, "verdicts.md"), "w") as f:
            f.write("feat-a-1234567: PASS (mode: code read)\n- ok\n\nfeat-d-1234567: FIX\n- MED\n\n"
                    "feat-d-1234567-r2: PASS\n\nold-form abcdef1234: FIX (mode: code read)\n")
        self.doc("TODO.md", "# TODO\n\n- live (gate feat-a-1234567 PASS; `feat-d-1234567-r2` PASS).\n"
                 "- waits (feat-b-1234567, feat-c-1234567), and feat-d-1234567 PASS, old-form PASS.\n"
                 "- a word like code-read or feat-z-0000000 that the gate dir does not hold.\n")
        r = self.drift("--only", "gate")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "docs/TODO.md:4: gate: feat-b-1234567 has no verdict (done/)",
            "docs/TODO.md:4: gate: feat-c-1234567 has no verdict (queue/)",
            "docs/TODO.md:4: gate: feat-d-1234567 is cited as PASS and its last verdict is FIX",
            "docs/TODO.md:4: gate: old-form is cited as PASS and its last verdict is FIX"])

    def test_a_merged_pull_request_on_an_open_line(self):
        self.doc("TODO.md", f"# TODO\n\n- waits for {MERGED_PR} and lc#2.\n- {MERGED_PR} merged, and other#3 is no repo we know.\n")
        r = self.drift("--only", "pr")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            f"docs/TODO.md:3: pr: {MERGED_PR} is merged on GitHub (MagicLex/lex-claude)",
            "docs/TODO.md:3: pr: lc#2 is merged on GitHub (MagicLex/lex-claude)"])

    def test_a_pull_request_github_does_not_answer_for_exits_2(self):
        self.doc("TODO.md", f"# TODO\n\n- waits for {MERGED_PR} and MagicLex/lex-claude#999999.\n")
        r = self.drift("--only", "pr")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn(f"docs/TODO.md:3: pr: {MERGED_PR} is merged", r.stdout)
        self.assertIn("drift could not run pr: GitHub did not answer for MagicLex/lex-claude#999999", r.stderr)

    def test_a_done_ticket_on_an_open_line(self):
        self.doc("TODO.md", f"# TODO\n\n- [{DONE_KEY}](https://x/browse/{DONE_KEY}) waits for a train, and OTHER-1 too.\n"
                 f"- {DONE_KEY} is Done; what is left: the upstream draft.\n- Theme ({DONE_KEY} Done): the rest.\n")
        r = self.drift("--only", "jira")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [f"docs/TODO.md:3: jira: {DONE_KEY} is Done in Jira"])

    def test_owner_quotes_are_checked_against_the_owners_own_lines(self):
        self.transcript(
            {"type": "user", "message": {"role": "user", "content": "we   always need a state of now rule. than build archive"}},
            {"type": "queue-operation", "operation": "enqueue", "content": "typed mid turn, verbatim"},
            {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": 'she said "quoted" here'}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]},
             "toolUseResult": {"answers": {"May it?": "Yes, chat-only (Recommended)"}}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "only a tool said this"}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "the model said this"}]}},
            {"type": "queue-operation", "operation": "enqueue", "content": "<task-notification>\na hook said this\n</task-notification>"},
            {"type": "queue-operation", "operation": "enqueue", "content": "feedback\n<system-reminder>\na reminder said this\n</system-reminder>"},
            {"type": "user", "isSidechain": True, "message": {"role": "user", "content": "a subagent prompt said this"}},
            {"type": "user", "message": {"role": "user", "content": KICKOFF + '\nTask: Lex 2026-12-01: "relayed in a kickoff"'}})
        self.transcript({"type": "user", "message": {"role": "user", "content": "said in a worktree's session"}},
                        of=os.path.join(self.tmp, "worktrees", "scratch-gone"))
        self.transcript({"type": "user", "message": {"role": "user", "content": "said in another repo"}},
                        of=self.repo + "-other")
        con = sqlite3.connect(os.path.join(self.room, "events.sqlite3"))
        con.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, channel TEXT, sender TEXT, nick TEXT, verb TEXT, topic TEXT, thread TEXT, text TEXT)")
        con.executemany("INSERT INTO events (channel, sender, nick, verb, topic, thread, text) VALUES ('#g', ?, ?, '', '', '', ?)",
                        [("irc-Lex", "Lex", "said in the room"), ("s1", "lane-1", "a lane said this in the room")])
        con.commit()
        con.close()
        self.doc("TODO.md", "# TODO\n\n"
                 '- A rule (Lex 2026-12-18 07:59Z, in a chat: "we always need a state of now rule. than build archive"). "not his"\n'
                 '- Two (Lex 2026-12-01: "typed mid turn, verbatim", then "said in the room" and "never said"; owner, 2026-12-02: "only a tool said this")\n'
                 '- Asked (Lex 2026-12-03, to "the model said this": "Yes, chat-only (Recommended)"), cut (Lex 2026-12-04: "she said \\"quoted\\" ... here")\n'
                 '- Not his own (Lex 2026-12-05: "a subagent prompt said this", "relayed in a kickoff", "a lane said this in the room", "a hook said this", "a reminder said this")\n'
                 '- A command `set --reason "Lex 2026-12-07 rate raise"` answered "set: 60", and a card (Lex 2026-12-08, on a card\'s "Then it is told": "said in the room")\n'
                 '- Elsewhere (Lex 2026-12-06: "said in a worktree\'s session", "said in another repo")\n')
        r = self.drift("--only", "quote")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            'docs/TODO.md:4: quote: Lex 2026-12-01 "never said" is not in the owner\'s own chat lines',
            'docs/TODO.md:4: quote: Lex 2026-12-02 "only a tool said this" is not in the owner\'s own chat lines',
            'docs/TODO.md:6: quote: Lex 2026-12-05 "a subagent prompt said this" is not in the owner\'s own chat lines',
            'docs/TODO.md:6: quote: Lex 2026-12-05 "relayed in a kickoff" is not in the owner\'s own chat lines',
            'docs/TODO.md:6: quote: Lex 2026-12-05 "a lane said this in the room" is not in the owner\'s own chat lines',
            'docs/TODO.md:6: quote: Lex 2026-12-05 "a hook said this" is not in the owner\'s own chat lines',
            'docs/TODO.md:6: quote: Lex 2026-12-05 "a reminder said this" is not in the owner\'s own chat lines',
            'docs/TODO.md:8: quote: Lex 2026-12-06 "said in another repo" is not in the owner\'s own chat lines'])

    def test_a_clean_repo_passes_and_arguments_are_checked(self):
        r = self.drift("--only", "evidence,worktree,gate,quote")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        r = self.drift("--only", "bogus")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--only takes evidence, worktree, gate, pr, jira, quote", r.stderr)
        r = self.drift("docs/OTHER.md")
        self.assertEqual(r.returncode, 1)
        self.assertIn("docs/OTHER.md is not in drift.docs", r.stderr)

    def test_no_gate_dir_exits_2(self):
        shutil.rmtree(self.gate)
        r = self.drift("--only", "gate")
        self.assertEqual(r.returncode, 2)
        self.assertIn("drift could not run gate: no gate dir", r.stderr)

    def test_winddown_status_ends_with_the_doc_checks(self):
        self.doc("TODO.md", f"# TODO\n\n- gone: {self.evidence}/gone.log\n- {'y' * 400}\n")
        path = os.path.join(self.repo, ".claude", "team.json")
        with open(path) as f:
            cfg = json.load(f)
        with open(path, "w") as f:
            json.dump({**cfg, "docLimits": {"docs/TODO.md": 300}}, f)
        r = subprocess.run(["python3", WINDDOWN, "status"], cwd=self.repo, capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("docs: entries over their cap: 1 (lc team doc-limits)", r.stdout)
        self.assertIn("docs: drift 1 evidence, 0 worktree, 0 gate (lc team drift --only evidence,worktree,gate)", r.stdout)
        self.assertIn("lc team drift --only pr,jira,quote", r.stdout)


if __name__ == "__main__":
    unittest.main()
