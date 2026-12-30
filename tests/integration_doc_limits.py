#!/usr/bin/env python3
"""lc team doc-limits and lc team get on a scratch team repo.

  python3 tests/integration_doc_limits.py
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
TEAM_PY = os.path.join(ROOT, "team", "team.py")

GLOSSARY = """# Glossary

## Terms

**Short**
One line.
_Avoid_: brief.

**Long**
""" + "x" * 120 + """
_Avoid_: lengthy.

## Relationships

- A **Short** is not a **Long**.
"""

TODO = "# TODO\n\n## Open\n\n- a short line\n- " + "y" * 80 + "\n"

TABLE = "# Invariants\n\n| Invariant | State | Evidence |\n|---|---|---|\n| small | PASS | a.ts |\n| " + "z" * 90 + " | PASS | b.ts |\n"


def run(*args, cwd):
    return subprocess.run(["python3", TEAM_PY, *args], cwd=cwd, capture_output=True, text=True, timeout=30)


class DocLimits(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        os.makedirs(os.path.join(self.repo, ".claude"))
        os.makedirs(os.path.join(self.repo, "docs"))
        for name, text in (("CONTEXT.md", GLOSSARY), ("TODO.md", TODO), ("INVARIANTS.md", TABLE)):
            with open(os.path.join(self.repo, "docs", name), "w") as f:
                f.write(text)
        self.limits({"docs/CONTEXT.md": 100, "docs/TODO.md": 60, "docs/INVARIANTS.md": 80})

    def tearDown(self):
        shutil.rmtree(self.repo)

    def limits(self, caps):
        with open(os.path.join(self.repo, ".claude", "team.json"), "w") as f:
            json.dump({"docLimits": caps}, f)

    def test_names_each_entry_over_its_cap_and_exits_1(self):
        r = run("doc-limits", cwd=self.repo)
        self.assertEqual(r.returncode, 1, r.stderr)
        out = r.stdout.splitlines()
        self.assertEqual(len(out), 3, r.stdout)
        self.assertTrue(any(o.startswith("docs/CONTEXT.md:9: ") and "**Long**" in o for o in out), r.stdout)
        self.assertTrue(any(o.startswith("docs/TODO.md:6: ") for o in out), r.stdout)
        self.assertTrue(any(o.startswith("docs/INVARIANTS.md:6: ") for o in out), r.stdout)
        self.assertFalse(any("**Short**" in o or "header" in o for o in out), r.stdout)

    def test_a_term_counts_its_lines_up_to_the_next_heading(self):
        # **Long** is its line, 120 x's and the _Avoid_ line: 8 + 1 + 120 + 1 + 17 = 147 characters.
        r = run("doc-limits", "docs/CONTEXT.md", cwd=self.repo)
        self.assertIn("147 > 100", r.stdout)
        self.limits({"docs/CONTEXT.md": 147})
        self.assertEqual(run("doc-limits", cwd=self.repo).returncode, 0)

    def test_passes_with_no_entry_over(self):
        self.limits({"docs/CONTEXT.md": 1000, "docs/TODO.md": 1000, "docs/INVARIANTS.md": 1000})
        r = run("doc-limits", cwd=self.repo)
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_a_push_to_main_that_brings_an_entry_over_its_cap_is_refused(self):
        def git(*args, ok=True):
            r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.repo, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode == 0, ok, r.stderr)
            return r

        def todo(text):
            with open(os.path.join(self.repo, "docs", "TODO.md"), "w") as f:
                f.write(text)
            git("commit", "-qam", "todo")

        remote = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, remote)
        git("init", "-q", "--bare", remote)
        git("remote", "add", "origin", remote)
        git("add", ".")
        git("commit", "-qm", "docs with entries over their caps")
        git("push", "-q", "origin", "HEAD:main")
        on = run("on", cwd=self.repo)
        self.assertEqual(on.returncode, 0, on.stderr)
        head = lambda: git("ls-remote", "origin", "main").stdout.split()[0]
        todo(TODO + "- short\n")
        git("push", "-q", "origin", "HEAD:main")  # What stands on main already stops nobody.
        before = head()
        todo(TODO + "- " + "w" * 80 + "\n")
        r = git("push", "-q", "origin", "HEAD:main", ok=False)
        self.assertIn("docs/TODO.md:7: 82 > 60 characters: - www", r.stderr)
        self.assertNotIn("yyy", r.stderr)
        self.assertEqual(head(), before)
        git("push", "-q", "origin", "HEAD:side")  # A branch is work in hand.
        with open(os.path.join(self.repo, "docs", "TODO.md"), "w") as f:
            f.write(TODO)
        git("push", "-q", "origin", "HEAD:main", ok=False)  # The commit counts, not the working tree.
        self.assertEqual(head(), before)

        # A check that breaks says so and stops nobody.
        hook = os.path.join(self.repo, ".git", "hooks", "pre-push")
        with open(hook) as f:
            body = f.read()
        broken = os.path.join(self.repo, "broken.py")
        with open(broken, "w") as f:
            f.write("def (\n")
        with open(hook, "w") as f:
            f.write(body.replace(os.path.join(ROOT, "team", "pre-push.py"), broken))
        r = git("push", "-q", "origin", "HEAD:main")
        self.assertIn("the check of doc caps did not run, the push goes on", r.stderr)
        self.assertNotEqual(head(), before)

    def test_off_takes_away_the_hook_that_on_wrote(self):
        path = os.path.join(self.repo, ".git", "hooks", "pre-push")
        run("on", cwd=self.repo)
        self.assertTrue(os.access(path, os.X_OK))
        self.assertEqual(run("off", cwd=self.repo).returncode, 0)
        self.assertFalse(os.path.exists(path))

    def test_on_leaves_a_pre_push_hook_that_somebody_else_wrote(self):
        path = os.path.join(self.repo, ".git", "hooks", "pre-push")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        self.assertIn("is not ours and stays", run("on", cwd=self.repo).stdout)
        with open(path) as f:
            self.assertEqual(f.read(), "#!/bin/sh\nexit 0\n")
        run("off", cwd=self.repo)
        self.assertTrue(os.path.exists(path))

    def test_get_prints_a_term_with_its_lines_and_a_line_by_number(self):
        r = run("get", "docs/CONTEXT.md", "short", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "5: **Short**\n6: One line.\n7: _Avoid_: brief.\n")
        r = run("get", "docs/TODO.md", "5", cwd=self.repo)
        self.assertEqual(r.stdout, "5: - a short line\n")

    def test_get_refuses_an_unknown_entry(self):
        r = run("get", "docs/CONTEXT.md", "Missing", cwd=self.repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn("lc team index docs/CONTEXT.md", r.stderr)


if __name__ == "__main__":
    unittest.main()
