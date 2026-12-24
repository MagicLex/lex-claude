#!/usr/bin/env python3
"""A successor keeps one session name from its verification to its resume.

  python3 tests/integration_succession_name.py

The live case makes four short model requests with the real claude CLI, in a scratch folder,
and deletes the two transcripts it made.
"""

import glob
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
LIB = os.path.join(ROOT, "room-lib.sh")
ASK = "Call the ListAgents tool once, then reply with only the session name its first line gives for this session."


def pick(home, prefix):
    env = dict(os.environ, HOME=home)
    return subprocess.run(["bash", "-c", '. "$1"; free_lane_name "$2"', "_", LIB, prefix],
                          env=env, capture_output=True, text=True, timeout=30)


def workspace_title():
    """The list row of the cmux workspace the test runs in, or "" outside cmux."""
    ws = os.environ.get("CMUX_WORKSPACE_ID")
    if not ws:
        return ""
    rows = subprocess.run(["cmux", "workspace", "list", "--id-format", "both"], capture_output=True, text=True, timeout=30).stdout
    return next((row.replace("  [selected]", "") for row in rows.splitlines() if ws in row), "")


class LaunchLine(unittest.TestCase):
    """The kickoff reaches claude as one argument, whatever it holds: a broken line opens a tab that never runs."""

    def parts(self, *kick, folder=ROOT):
        r = subprocess.run(["bash", os.path.join(ROOT, "succeed.sh"), "launch-line", "ID-1", folder, *kick],
                           capture_output=True, text=True, timeout=30, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        for shell in ("bash", "zsh"):
            self.assertEqual(subprocess.run([shell, "-n", "-c", r.stdout], capture_output=True, text=True).stderr, "")
        # The real shells split it: zsh -lic's argument, then the words claude gets.
        inner = subprocess.run(["bash", "-c", r.stdout.replace("exec /bin/zsh -lic", "printf %s", 1)],
                               capture_output=True, text=True, check=True).stdout
        self.assertEqual(subprocess.run(["zsh", "-n", "-c", inner], capture_output=True, text=True).stderr, "")
        raw = inner.split("; else ", 1)[1].rsplit("; fi", 1)[0]
        self.assertIn("then lc " + raw + ";", inner)
        out = subprocess.run(["zsh", "-c", "print -rN -- " + raw], capture_output=True, text=True, check=True).stdout
        return out.split("\0")[:-1]

    def test_the_kickoff_is_one_argument(self):
        for kick in ("Go on.", "title it '<your name> <work>', then go", 'say "hi" to $HOME `id` \\ é; fi & (x)', "two\nlines"):
            self.assertEqual(self.parts(kick), ["claude", "--resume", "ID-1", kick])
        self.assertEqual(self.parts(""), ["claude", "--resume", "ID-1"])

    def test_the_kickoff_a_successor_gets(self):
        words = self.parts()
        self.assertEqual(words[:3], ["claude", "--resume", "ID-1"])
        self.assertEqual(len(words), 4)
        self.assertTrue(words[3].startswith("Resumed after the handover:"))

    def test_a_folder_with_a_quote(self):
        with tempfile.TemporaryDirectory(prefix="it's a ") as d:
            self.assertEqual(self.parts("Go on.", folder=d)[3], "Go on.")


class FreeLaneName(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.used = os.path.join(self.home, ".claude", "lex-claude", "state", "lane", "names")

    def tearDown(self):
        shutil.rmtree(self.home)

    def test_returns_the_one_name_left_and_records_it(self):
        today = time.strftime("%Y%m%d")
        os.makedirs(os.path.dirname(self.used))
        left = "scratch-7f"
        with open(self.used, "w") as f:
            f.writelines(f"{today} scratch-{i:02x}\n" for i in range(256) if f"scratch-{i:02x}" != left)
        r = pick(self.home, "scratch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), left)
        with open(self.used) as f:
            self.assertEqual(f.read().splitlines()[-1], f"{today} {left}")

    def test_fails_when_every_name_is_taken(self):
        today = time.strftime("%Y%m%d")
        os.makedirs(os.path.dirname(self.used))
        with open(self.used, "w") as f:
            f.writelines(f"{today} scratch-{i:02x}\n" for i in range(256))
        r = pick(self.home, "scratch")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")

    def test_a_name_from_another_day_is_free_again(self):
        os.makedirs(os.path.dirname(self.used))
        with open(self.used, "w") as f:
            f.writelines(f"20200101 scratch-{i:02x}\n" for i in range(256))
        r = pick(self.home, "scratch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout.strip(), r"^scratch-[0-9a-f]{2}$")


class WorkspaceTitle(unittest.TestCase):
    """cmux-name.sh on a real cmux workspace. The registry records are test inputs, in Claude Code 2.1.358's shape."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.home, ".claude", "sessions"))
        self.ws = json.loads(subprocess.run(
            ["cmux", "--json", "--id-format", "uuids", "workspace", "create", "--name", "scratch-aa lane",
             "--command", "/bin/sleep 60", "--focus", "false"],
            capture_output=True, text=True, check=True, timeout=10).stdout)["workspace_id"]

    def tearDown(self):
        subprocess.run(["cmux", "workspace", "close", self.ws, "--force"], capture_output=True, timeout=10)
        shutil.rmtree(self.home)

    def title(self):
        rows = json.loads(subprocess.run(["cmux", "--json", "--id-format", "uuids", "workspace", "list"],
                                         capture_output=True, text=True, check=True, timeout=10).stdout)["workspaces"]
        return next(row["custom_title"] for row in rows if row["id"].lower() == self.ws.lower())

    def start(self, name, entrypoint):
        sid = str(uuid.uuid4())
        with open(os.path.join(self.home, ".claude", "sessions", f"{name}.json"), "w") as f:
            json.dump({"sessionId": sid, "name": name, "nameSource": "user", "kind": "interactive", "entrypoint": entrypoint}, f)
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "LEX_CLAUDE_DISABLE")}
        subprocess.run(["bash", os.path.join(ROOT, "cmux-name.sh")], input=json.dumps({"session_id": sid, "cwd": ROOT}),
                       env={**env, "HOME": self.home, "CMUX_WORKSPACE_ID": self.ws.upper()},
                       capture_output=True, text=True, check=True, timeout=10)

    def test_only_an_interactive_session_names_the_workspace(self):
        self.start("scratch-bb", "sdk-cli")  # a successor under verification, in its predecessor's terminal
        time.sleep(5)  # the hook looks for a name for 3 s, detached
        self.assertEqual(self.title(), "scratch-aa lane")
        self.start("scratch-cc", "cli")
        deadline = time.monotonic() + 10
        while self.title() != "scratch-cc lane" and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(self.title(), "scratch-cc lane")


class NameAcrossProcesses(unittest.TestCase):
    """succeed.sh's calls: a verification turn with --session-id, then later processes on --resume."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="succname")
        # Without the cmux variables the child sessions cannot rename the workspace the test runs in (cmux-name.sh).
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION") and not k.startswith("CMUX_")}
        self.made = []
        self.title = workspace_title()

    def tearDown(self):
        config = self.env.get("CLAUDE_CONFIG_DIR") or os.path.join(os.environ["HOME"], ".claude")
        slug = "".join(c if c.isalnum() else "-" for c in os.path.realpath(self.dir))
        for sid in self.made:
            for path in glob.glob(os.path.join(config, "projects", slug, f"{sid}.jsonl")):
                os.remove(path)
        shutil.rmtree(self.dir)
        self.assertEqual(workspace_title(), self.title)

    def ask(self, *args):
        r = subprocess.run(["claude", "-p", "--output-format", "json", *args, ASK], cwd=self.dir, env=self.env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        return json.loads(r.stdout)["result"].strip()

    def test_a_fixed_name_holds_and_a_derived_one_does_not(self):
        named, plain = str(uuid.uuid4()), str(uuid.uuid4())
        self.made += [named, plain]
        name = f"succname-{uuid.uuid4().hex[:6]}"
        self.assertEqual(self.ask("--session-id", named, "--name", name), name)
        self.assertEqual(self.ask("--resume", named), name)
        # The repro: without --name each process derives its own random name (1 in 256 to match by chance).
        first = self.ask("--session-id", plain)
        self.assertNotEqual(self.ask("--resume", plain), first)


if __name__ == "__main__":
    unittest.main(verbosity=2)
