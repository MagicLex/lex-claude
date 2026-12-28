#!/usr/bin/env python3
"""lc winddown on a scratch team repo and a scratch gate dir: arguments, who is
left out, close verdicts matched by session id across renamed close ids and
successors, close refusing lanes without a PASS, and which lanes idle names. Closes no workspace: the
close cases that reach cmux only read its tree. The one room message goes to a
real ngircd on a free port, whose only session is the test's own process.
Needs ngircd (brew install ngircd) and cmux.

  python3 tests/integration_winddown.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
TEAM_DIR = os.path.join(ROOT, "team")
WINDDOWN = os.path.join(TEAM_DIR, "winddown.py")
sys.path[:0] = [TEAM_DIR, os.path.join(ROOT, "tests")]
import winddown  # noqa: E402
from integration_room_irc import IRC, free_port, wait_for  # noqa: E402

A = "AAAAAAAA-1111-4111-8111-111111111111"
B = "BBBBBBBB-2222-4222-8222-222222222222"
C = "CCCCCCCC-3333-4333-8333-333333333333"
D = "DDDDDDDD-4444-4444-8444-444444444444"
E = "EEEEEEEE-5555-4555-8555-555555555555"
E2 = "E2E2E2E2-6666-4666-8666-666666666666"
M = "F0F0F0F0-7777-4777-8777-777777777777"


def sh(*cmd, cwd, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60,
                          env={**os.environ, **(env or {})}, stdin=subprocess.DEVNULL)


def lane(name, sid, ws="00000000-0000-4000-8000-00000000dead"):
    return {"name": name, "session": sid, "pid": 0, "cwd": "/x", "surface": "surface:0",
            "workspace": ws, "workspace_ref": "workspace:0", "title": name, "via": "room", "closed": False}


class Winddown(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "scratch")
        os.makedirs(os.path.join(self.repo, ".claude"))
        with open(os.path.join(self.repo, ".claude", "team.json"), "w") as f:
            json.dump({"gateDir": os.path.join(self.tmp, "gate"), "resources": {}}, f)
        for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                    ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"]):
            self.assertEqual(sh(*cmd, cwd=self.repo).returncode, 0)
        self.gate = os.path.join(self.tmp, "gate")
        for d in ("queue", "done"):
            os.makedirs(os.path.join(self.gate, d))
        self.lineage = os.path.join(self.tmp, "lineage")
        os.makedirs(self.lineage)
        self.state = os.path.join(sh("git", "rev-parse", "--path-format=absolute", "--git-common-dir",
                                     cwd=self.repo).stdout.strip(), "lc-team")
        os.makedirs(os.path.join(self.state, "roles"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def wd(self, *args):
        return sh(sys.executable, WINDDOWN, *args, cwd=self.repo,
                  env={"GATE_DIR": self.gate, "LEX_CLAUDE_LINEAGE_DIR": self.lineage})

    def request(self, where, cid, sid):
        with open(os.path.join(self.gate, where, cid + ".md"), "w") as f:
            f.write(f"Lane: some-name {sid}\n\nRequests: x-1\n")

    def verdicts(self, *lines):
        with open(os.path.join(self.gate, "verdicts.md"), "w") as f:
            f.write("".join(f"{line}\n\n- checked\n\n" for line in lines))

    def record(self, *lanes):
        with open(os.path.join(self.state, "winddown.json"), "w") as f:
            json.dump({"lanes": list(lanes)}, f)

    def role(self, sid, role):
        with open(os.path.join(self.state, "roles", sid), "w") as f:
            f.write(role + "\n")

    def test_arguments(self):
        for args, err in ((["--bogus"], "unknown argument --bogus"), (["--keep"], "unknown argument --keep"),
                          (["--quote"], "unknown argument --quote"), (["status", "x"], "status takes no argument"),
                          (["close"], "close NAME|--all"), (["close", "a", "b"], "close NAME|--all")):
            r = self.wd(*args)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn(err, r.stderr, args)
        r = self.wd("--keep", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("team mode is off", r.stderr)
        self.assertIn("no wind-down recorded", self.wd("status").stdout)
        r = self.wd("close", "nobody")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no recorded lane named nobody", r.stderr)
        self.assertEqual(self.wd("--help").returncode, 0)

    def test_message_carries_the_owner_quote_verbatim(self):
        quote = 'Stop at "noon", then wait.'
        text = winddown.message("memory-1", quote)
        self.assertIn(f'Owner\'s line, relayed verbatim by memory-1: "{quote}"', text)
        for part in ("Finish the item in flight", "open TODO line", "Release your claims",
                     "close request", "Start no new work", "Reply in one line"):
            self.assertIn(part, text)
        self.assertNotIn("Owner", winddown.message("memory-1"))

    def test_gate_memory_caller_keep_are_left_out(self):
        self.role(A, "gate")
        self.role(M, "memory")
        self.role(C, "lead")
        out = sh(sys.executable, "-c", "import winddown; print(' '.join(sorted(winddown.protected())))",
                 cwd=self.repo, env={"PYTHONPATH": TEAM_DIR})
        self.assertEqual(out.stdout.split(), sorted([A, M]))
        rows = [{"name": n, "session": s, "surface": f"surface:{i}"} for i, (n, s) in enumerate(
            [("gate-x", A), ("mem-x", M), ("me", B), ("kept", C), ("gate-x", D), ("lane-e", E), ("lane-f", E2)])]
        rows.append({"name": "lane-g", "session": "G", "surface": "surface:9", "title": "hopsable-9 Memory lane"})
        rows.append({"name": "lane-h", "session": "H", "surface": "surface:10", "title": "hopsable-10 gatekeeper docs"})
        picked, left = winddown.select(rows, keep={"kept"}, skip_sessions={A, M, B},
                                       skip_names={"gate-x", "mem-x"}, skip_surface="surface:6")
        self.assertEqual([r["name"] for r in picked], ["lane-e", "lane-h"])
        self.assertEqual(dict(left), {"gate-x": "shares a name with the gate or the memory lane", "mem-x": "gate, memory lane or caller",
                                      "me": "gate, memory lane or caller", "kept": "--keep", "lane-f": "the gate's surface",
                                      "lane-g": "workspace title names the gate or the memory lane"})
        self.assertEqual([n for n, _ in left], ["gate-x", "mem-x", "me", "kept", "gate-x", "lane-f", "lane-g"])

    def test_status_matches_verdicts_by_session_id(self):
        # A: FIX then a PASS round under a renamed close id, lower case. B: Lane line only.
        # C: filed, no verdict. D: nothing. E: its successor E2 filed and passed. Decoy: another lane's PASS.
        self.request("done", "close-old-aaaaaaaa", A)
        self.request("done", "close-renamed-aaaaaaaa-r2", A)
        self.request("done", "close-b-review", B)
        self.request("queue", "close-c-cccccccc", C)
        self.request("done", "close-succ-E2E2E2E2", E2)
        self.request("done", "close-other-12345678", "12345678-9999-4999-8999-999999999999")
        self.verdicts("close-old-aaaaaaaa: FIX (mode: close)", "close-b-review: REJECT",
                      "close-renamed-aaaaaaaa-r2: PASS (round 2)", "close-succ-E2E2E2E2: PASS",
                      "close-other-12345678: PASS")
        with open(os.path.join(self.lineage, E2), "w") as f:
            f.write(f"2\t{E}")
        self.record(lane("a", A), lane("b", B), lane("c", C), lane("d", D), lane("e", E))
        out = self.wd("status")
        self.assertEqual(out.returncode, 0, out.stderr)
        got = {line.split("\t")[0]: line.split("\t") for line in out.stdout.splitlines() if "\t" in line}
        self.assertIn("docs: entries over their cap: 0 (lc team doc-limits)", out.stdout)
        self.assertEqual(got["a"][3], "close: done/close-old-aaaaaaaa, done/close-renamed-aaaaaaaa-r2")
        self.assertEqual(got["a"][4], "verdict: close-renamed-aaaaaaaa-r2: PASS")
        self.assertEqual(got["b"][4], "verdict: close-b-review: REJECT")
        self.assertEqual(got["c"][3:5], ["close: queue/close-c-cccccccc", "verdict: -"])
        self.assertEqual(got["d"][3:5], ["close: not filed", "verdict: -"])
        self.assertEqual(got["e"][4], "verdict: close-succ-E2E2E2E2: PASS")
        for v in got.values():
            self.assertNotIn("12345678", "\t".join(v))
            self.assertEqual(v[5], "not live")

    def test_close_skips_lanes_without_pass(self):
        self.request("done", "close-b-bbbbbbbb", B)
        self.request("queue", "close-c-cccccccc", C)
        self.verdicts("close-b-bbbbbbbb: FIX")
        closed = {**lane("z", D), "closed": True}
        self.record(lane("b", B), lane("c", C), lane("d", D, ws="11111111-0000-4000-8000-000000000000"), closed)
        out = self.wd("close", "--all")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), [
            "skip b: close verdict FIX, not PASS",
            "skip c: close verdict none, not PASS",
            "skip d: close verdict none, not PASS",
            "skip z: already closed"])
        with open(os.path.join(self.state, "winddown.json")) as f:
            self.assertEqual([e["closed"] for e in json.load(f)["lanes"]], [False, False, False, True])

    def test_close_skips_roles_even_with_pass(self):
        # The cmux tree is read (no send): the recorded workspace does not exist.
        self.role(M, "memory")
        self.request("done", "close-m-f0f0f0f0", M)
        self.request("done", "close-a-aaaaaaaa", A)
        self.verdicts("close-m-f0f0f0f0: PASS", "close-a-aaaaaaaa: PASS")
        self.record(lane("mem", M), lane("a", A))
        out = self.wd("close", "--all", "--dry-run")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.splitlines(), [
            "skip mem: holds the gate or memory role",
            "skip a: recorded workspace workspace:0 is gone"])
        out = self.wd("close", "a", "--dry-run")
        self.assertEqual(out.stdout.splitlines(), ["skip a: recorded workspace workspace:0 is gone"])

    def test_idle_names_only_lanes_with_nothing_open(self):
        claims, sessions = os.path.join(self.tmp, "claims"), os.path.join(self.tmp, "sessions")
        os.makedirs(claims)
        os.makedirs(sessions)
        now = time.time()
        ended = subprocess.Popen(["true"])
        ended.wait()
        # The test's own pid stands for each live session: only the files differ.
        rows = {"done": (A, {}), "claims": (B, {}), "filed": (C, {}), "heir": (E2, {}), "mem": (M, {}), "lead": (D, {}),
                "runs": ("11111111-AAAA-4AAA-8AAA-111111111111", {"status": "shell"}),
                "fresh": ("22222222-AAAA-4AAA-8AAA-222222222222", {"statusUpdatedAt": (now - 19 * 60) * 1000}),
                "elsewhere": ("33333333-AAAA-4AAA-8AAA-333333333333", {"cwd": self.tmp}),
                "gone": ("44444444-AAAA-4AAA-8AAA-444444444444", {"pid": ended.pid}),
                "new": ("55555555-AAAA-4AAA-8AAA-555555555555", {})}
        for name, (sid, extra) in rows.items():
            with open(os.path.join(sessions, name + ".json"), "w") as f:
                json.dump({"sessionId": sid, "pid": os.getpid(), "name": name, "cwd": self.repo, "kind": "interactive", "status": "idle",
                           "statusUpdatedAt": (now - 21 * 60 - 5) * 1000, "startedAt": (now - 3600) * 1000, **extra}, f)
        self.role(M, "memory")
        self.role(D, "picard")
        with open(os.path.join(claims, "train"), "w") as f:
            json.dump({"session": B, "kind": "claude", "pid": 0, "start": "", "since": "", "intent": "x"}, f)
        self.request("queue", "c-1", C)
        self.request("queue", "e-1", E)  # E handed over: its open request is E2's
        with open(os.path.join(self.lineage, E2), "w") as f:
            f.write(f"2\t{E}")
        for i, rid in enumerate(("a-old", "a-new")):
            self.request("done", rid, A)
            os.utime(os.path.join(self.gate, "done", rid + ".md"), (now - 600 + i, now - 600 + i))

        irc = os.path.join(self.tmp, "irc")
        os.makedirs(irc)
        with open(os.path.join(irc, "room.json"), "w") as f:
            json.dump({"status": {A.lower(): {"dev0": ["waiting", 1, "x"], "lex": ["needs", 1, "x"], "train": ["using", 1, "x"]}}}, f)

        def idle(*args):
            r = sh(sys.executable, WINDDOWN, "idle", *args, cwd=self.repo, env={
                "GATE_DIR": self.gate, "LEX_CLAUDE_LINEAGE_DIR": self.lineage, "CLAIM_DIR": claims, "LC_IRC_STATE": irc,
                "CLAIM_SESSIONS": os.path.join(sessions, "*.json")})
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            return r.stdout.splitlines()

        self.assertEqual(idle(), [f"done\t{A}\t21\ta-new\tdev0, lex", f"new\t{rows['new'][0]}\t21\t-\t-"])
        self.assertEqual([line.split("\t")[0] for line in idle("19")], ["done", "fresh", "new"])
        # The claim and the request end: their lanes have nothing open any more.
        os.remove(os.path.join(claims, "train"))
        os.rename(os.path.join(self.gate, "queue", "e-1.md"), os.path.join(self.gate, "done", "e-1.md"))
        self.assertEqual([line.split("\t")[0] for line in idle()], ["claims", "done", "heir", "new"])
        self.assertIn("idle [MINUTES]", self.wd("idle", "x").stderr)

    def test_start_tells_the_lane_records_it_and_ends(self):
        home, state = os.path.join(self.tmp, "home"), os.path.join(self.tmp, "irc")
        sessions = os.path.join(home, ".claude", "sessions")
        os.makedirs(sessions)
        name, sid = f"w{uuid.uuid4().hex[:8]}", str(uuid.uuid4()).upper()
        env = {k: v for k, v in os.environ.items() if k != "LC_ROOM_FROM"}
        env.update(HOME=home, GATE_DIR=self.gate, LEX_CLAUDE_LINEAGE_DIR=self.lineage, LC_IRC_STATE=state, LC_IRC_PORT=str(free_port()),
                   LC_IRC_SESSIONS=os.path.join(sessions, "*.json"), PATH="/opt/homebrew/sbin:" + os.environ["PATH"])
        # The lane's process has no cmux variables and no parent here, so cmux places it in no workspace: not in the one that
        # runs the tests, whose title may name a role, and no wake reaches that one.
        pid = int(subprocess.run(["/bin/sh", "-c", "sleep 120 >/dev/null 2>&1 & echo $!"], start_new_session=True, capture_output=True, text=True,
                                 env={k: v for k, v in env.items() if not k.startswith("CMUX_")}).stdout)
        self.addCleanup(os.kill, pid, 9)
        with open(os.path.join(sessions, f"{pid}.json"), "w") as f:
            json.dump({"sessionId": sid, "pid": pid, "name": name, "cwd": os.path.realpath(self.repo), "kind": "interactive", "status": "busy"}, f)
        with open(os.path.join(self.state, "on"), "w") as f:
            f.write("")
        bridge = subprocess.Popen(["/usr/bin/python3", IRC, "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (bridge.terminate(), bridge.wait(10)))

        def in_room():
            try:
                with open(os.path.join(state, "nicks.json")) as f:
                    return os.path.exists(os.path.join(state, "bridge.sock")) and sid in f.read().upper()
            except OSError:
                return False

        self.assertTrue(wait_for(in_room), "the lane is not in the room")
        out = subprocess.run([sys.executable, WINDDOWN, "--quote", "stop now"], cwd=self.repo, env=env, capture_output=True, text=True,
                             timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual((out.returncode, out.stderr), (0, ""), out.stdout)
        self.assertIn(f"{name}\t{sid}\tno workspace\troom", out.stdout)
        self.assertIn("Next: lc winddown status", out.stdout.splitlines()[-1])
        with open(os.path.join(self.state, "winddown.json")) as f:
            self.assertEqual([(e["name"], e["session"], e["via"], e["closed"]) for e in json.load(f)["lanes"]], [(name, sid, "room", False)])
        said = subprocess.run([sys.executable, IRC, "read", "#general", "-n", "5"], cwd=self.repo, env=env, capture_output=True, text=True, timeout=30)
        self.assertIn("Start no new work", said.stdout + said.stderr)
        self.assertIn('"stop now"', said.stdout)


if __name__ == "__main__":
    unittest.main()
