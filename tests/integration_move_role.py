#!/usr/bin/env python3
"""lc move carries a session's team role to the new session id a copy into
another organization's account gives it, on a scratch git repo and worktree.

  python3 tests/integration_move_role.py
"""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
MOVE = os.path.join(ROOT, "move.sh")


class CarryRole(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "main")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init")
        self.roles = os.path.join(self.repo, ".git", "lc-team", "roles")
        os.makedirs(self.roles)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def git(self, *args):
        r = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)

    def carry(self, old, new, cwd):
        r = subprocess.run(["bash", MOVE, "__carry_role", old, new, cwd], capture_output=True, text=True,
                           timeout=30, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)

    def role(self, sid):
        path = os.path.join(self.roles, sid)
        return open(path).read() if os.path.exists(path) else None

    def test_the_role_follows_the_new_id_from_a_worktree(self):
        with open(os.path.join(self.roles, "AAAA1111-OLD"), "w") as f:
            f.write("gate\n")
        wt = os.path.join(self.tmp, "wt")
        self.git("worktree", "add", "-q", "-b", "side", wt)
        self.carry("aaaa1111-old", "bbbb2222-new", wt)
        self.assertEqual(self.role("BBBB2222-NEW"), "gate\n")
        self.assertEqual(self.role("AAAA1111-OLD"), "gate\n")

    def test_a_session_with_no_role_gets_none(self):
        self.carry("cccc3333-old", "dddd4444-new", self.repo)
        self.assertEqual(sorted(os.listdir(self.roles)), [])

    def test_outside_a_repo_nothing_is_written(self):
        outside = os.path.join(self.tmp, "plain")
        os.makedirs(outside)
        self.carry("aaaa1111-old", "bbbb2222-new", outside)
        self.assertFalse(os.path.exists(os.path.join(outside, "lc-team")))
        self.assertEqual(sorted(os.listdir(self.roles)), [])


if __name__ == "__main__":
    unittest.main()
