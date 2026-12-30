#!/usr/bin/env python3
"""Tests for room-irc.py: a real ngircd on a free port, a scratch state dir, and
session files of two scratch accounts that name real processes.

Needs ngircd (brew install ngircd). No real lane is reached: the test sessions
have names no live session has, so a wake's ring finds nobody.

  python3 tests/integration_room_irc.py
"""

import json
import glob
from concurrent.futures import ThreadPoolExecutor
import os
import re
import shutil
import signal
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
IRC = os.path.join(ROOT, "room-irc.py")
TAG = uuid.uuid4().hex[:6]
PIECE_GAP = 3.0  # room-irc.py PIECE_GAP_S
WAKE_S = 2  # the test bridge's wake window (LC_IRC_WAKE_S); production runs 120


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(check, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        got = check()
        if got:
            return got
        time.sleep(0.2)
    return check()


class Room(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.state = os.path.join(cls.tmp, "state")
        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(os.path.join(cls.repo, ".claude"))
        with open(os.path.join(cls.repo, ".claude", "team.json"), "w") as f:
            f.write("{}")
        subprocess.run(["git", "init", "-q", cls.repo], check=True)
        cls.port = free_port()
        cls.env = {**os.environ, "LC_IRC_STATE": cls.state, "LC_IRC_PORT": str(cls.port),
                   "LC_IRC_SESSIONS": os.path.join(cls.tmp, "acct*", "sessions", "*.json"),
                   "LC_IRC_FEED": "all", "LC_IRC_WAKE_S": str(WAKE_S),
                   "PATH": "/opt/homebrew/sbin:" + os.environ["PATH"]}
        cls.env.pop("LC_ROOM_FROM", None)
        cls.procs = []
        # Eight sessions on two accounts: one long name, one idle, one busy, one gate.
        cls.names = [f"t{TAG}-{i}" for i in range(5)] + [f"t{TAG}-a-name-of-24-chars-x"[:24], f"t{TAG}-idle", f"t{TAG}-gate"]
        cls.sids = {}
        for i, name in enumerate(cls.names):
            cls.sids[name] = cls.session(name, "acct1" if i % 2 else "acct2", "idle" if name.endswith(("idle", "gate")) else "busy")
        roles = os.path.join(cls.repo, ".git", "lc-team", "roles")
        os.makedirs(roles)
        with open(os.path.join(roles, cls.sids[cls.names[4]]), "w") as f:
            f.write("lead\n")
        with open(os.path.join(roles, cls.sids[cls.names[-1]]), "w") as f:
            f.write("gate\n")
        cls.out = open(os.path.join(cls.tmp, "bridge.out"), "w")
        # The interpreter lc irc up gives launchd: the bridge must run on it, whatever runs the test.
        cls.bridge = subprocess.Popen(["/usr/bin/python3", IRC, "serve"], env=cls.env, stdout=cls.out, stderr=subprocess.STDOUT)
        assert wait_for(lambda: len(cls.nicks()) >= len(cls.names)), "the bridge did not bring every session in"
        # The bridge writes its session list before it opens its socket.
        assert wait_for(lambda: os.path.exists(os.path.join(cls.state, "bridge.sock"))), "the bridge opened no socket"

    @classmethod
    def tearDownClass(cls):
        cls.bridge.terminate()
        cls.bridge.wait(10)
        cls.out.close()
        for p in cls.procs:
            p.kill()
            p.wait()

    @classmethod
    def session(cls, name, acct, status="busy", sid=None, cwd=None):
        # No cmux variables: a wake must never reach the surface that runs the tests.
        p = subprocess.Popen(["sleep", "600"], env={k: v for k, v in os.environ.items() if not k.startswith("CMUX_")})
        cls.procs.append(p)
        sid = sid or str(uuid.uuid4())
        d = os.path.join(cls.tmp, acct, "sessions")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{p.pid}.json"), "w") as f:
            json.dump({"sessionId": sid.upper(), "pid": p.pid, "name": name, "cwd": cwd or cls.repo, "kind": "interactive", "status": status}, f)
        return sid

    @classmethod
    def nicks(cls):
        try:
            with open(os.path.join(cls.state, "nicks.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def lc(self, *args, sender=None, cwd=None):
        # A script says from the test repo, so its calls go to that repo's channels (#repo, #repo-gate).
        env = {**self.env, **({"LC_ROOM_FROM": sender} if sender else {})}
        return subprocess.run([sys.executable, IRC, *args], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              cwd=cwd or self.repo)

    def ask(self, name, op, text, chan="#general"):
        out = self.raw_ask(name, op, text, chan)
        self.assertTrue(out["ok"], out)
        return out

    def raw_ask(self, name, op, text, chan="#general"):
        s = socket.socket(socket.AF_UNIX)
        s.connect(os.path.join(self.state, "bridge.sock"))
        s.sendall((json.dumps({"op": op, "key": self.sids[name], "name": name, "chan": chan, "text": text}) + "\n").encode())
        with s, s.makefile() as f:
            out = json.loads(f.readline())
        return out

    def say_as(self, name, text, chan="#general"):
        return self.ask(name, "say", text, chan)["nick"]

    def new_reader(self):
        name = "r" + uuid.uuid4().hex[:8]
        self.sids[name] = self.session(name, "acct2")
        self.assertTrue(wait_for(lambda: self.sids[name] in self.nicks()))
        self.ask(name, "cmd", "feed focused")
        self.lc("hook", self.sids[name], "--force")
        return name

    def test_0_owner_missing_role_is_reported_on_phone_and_irc(self):
        result = self.raw_ask(self.names[0], "owner-say", "@memory please answer")
        self.assertFalse(result["ok"])
        self.assertIn("no live recipient for @memory", result["err"])
        self.assertIn("@lead", result["err"])
        self.assertTrue(self.raw_ask(self.names[0], "owner-say", "@leads this role exists")["ok"])
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as client:
            client.sendall(b"NICK Lex\r\nUSER owner 0 * :Owner\r\nJOIN #general\r\n")
            client.sendall(b"PRIVMSG #general :@memory please answer\r\n")
            received = b""
            while b"no live recipient for @memory" not in received:
                block = client.recv(65536)
                self.assertTrue(block, received)
                received += block
            self.assertIn(b"Available roles:", received)

    def test_0b_a_scratch_bridge_never_notifies_the_owner(self):
        """The suite's asks to the owner reach no desktop: the bridge on LC_IRC_STATE logs notify off."""
        asker = self.new_reader()
        self.ask(asker, "say", "Need: Lex NOTIFYMARK may this reach a desktop?", "")
        self.ask(asker, "say", "@Lex NOTIFYMARK a line to the owner", "#general")
        self.assertTrue(wait_for(lambda: f"notify off (scratch state): {asker} needs Lex" in self.bridge_out()
                                 and f"notify off (scratch state): {asker} to Lex" in self.bridge_out()), self.bridge_out()[-2000:])
        self.ask(asker, "say", "Released: lex", "")

    def test_delayed_owner_reply_uses_durable_speaker_after_log_rotation(self):
        import sqlite3
        name = self.new_reader()
        channel = "#late-" + uuid.uuid4().hex[:8]
        asked = self.ask(name, "say", "Please confirm this choice", channel)
        original = int(asked["event"][1:], 16)
        earlier = time.time_ns() - 3600 * 10**9
        with sqlite3.connect(os.path.join(self.state, "events.sqlite3")) as db:
            db.execute("UPDATE events SET id=? WHERE id=?", (earlier, original))
            db.execute("UPDATE deliveries SET event=? WHERE event=?", (earlier, original))
        with open(os.path.join(self.state, channel[1:] + ".log"), "w"):
            pass
        renamed = "Mira-" + uuid.uuid4().hex[:6]
        path = os.path.join(self.tmp, "acct2", "sessions", f"{self.procs[-1].pid}.json")
        with open(path) as f:
            session = json.load(f)
        session["name"] = renamed
        with open(path, "w") as f:
            json.dump(session, f)
        self.assertTrue(wait_for(lambda: self.nicks().get(self.sids[name], {}).get("nick") == renamed))
        start = len(self.bridge_out())
        self.ask(name, "owner-say", "Yes, go ahead", channel)
        self.assertTrue(wait_for(lambda: f"wake {renamed}: {channel} Lex" in self.bridge_out()[start:], 10))
        received = self.lc("hook", self.sids[name], "--force").stdout
        self.assertIn("Yes, go ahead", received)
        self.assertIn("this answers your line before it", received)
        self.ask(name, "owner-say", "@" + renamed + " new name reaches the same session", channel)
        self.assertIn("new name reaches the same session", self.lc("hook", self.sids[name], "--force").stdout)

    def test_a_scoped_subscription_expires_after_one_matching_event(self):
        reader, sender = self.new_reader(), self.names[1]
        self.ask(reader, "cmd", "sub Update:@exact-topic --once --ttl 60")
        self.say_as(sender, "Update: wrong-topic must not arrive")
        self.say_as(sender, "Using: exact-topic wrong verb")
        self.say_as(sender, "Update: exact-topic first version")
        self.say_as(sender, "Update: exact-topic second version")
        got = self.lc("hook", self.sids[reader], "--force").stdout
        self.assertIn("first version", got)
        self.assertNotIn("wrong-topic", got)
        self.assertNotIn("wrong verb", got)
        self.assertNotIn("second version", got)
        self.assertNotIn("Update:@exact-topic", self.ask(reader, "cmd", "subs")["info"])
        self.ask(reader, "cmd", "sub Update:@expired-topic --ttl 1")
        self.assertTrue(wait_for(lambda: "Update:@expired-topic" not in self.ask(reader, "cmd", "subs")["info"], 10))
        self.say_as(sender, "Update: expired-topic must not arrive")
        self.assertEqual(self.lc("hook", self.sids[reader], "--force").stdout, "")

    def test_b_requests_route_replies_and_receipts_without_broadcast(self):
        requester, owner, bystander = self.new_reader(), self.new_reader(), self.new_reader()
        topic = "request-" + uuid.uuid4().hex[:8]
        full = "A failed build. " + "Evidence detail. " * 80 + "See /tmp/build-report.log"
        command = shlex.join(["request", topic, "@" + owner, "build-resource", full])
        result = self.ask(requester, "cmd", command)["info"]
        ref = re.search(r"\be[0-9a-f]{16}\b", result).group()
        self.assertIn("queued for hook", self.ask(requester, "cmd", "receipts " + ref)["info"])
        got = self.lc("hook", self.sids[owner], "--force").stdout
        self.assertIn(ref, got)
        self.assertIn(topic, got)
        self.assertNotIn(full, got)
        self.assertIn(full, self.ask(owner, "cmd", "get " + ref)["info"])
        self.assertIn("emitted to hook", self.ask(requester, "cmd", "receipts " + ref)["info"])
        self.assertEqual(self.lc("hook", self.sids[bystander], "--force").stdout, "")
        self.assertIn("unclaimed", self.ask(requester, "cmd", "board build-resource")["info"])
        self.say_as(owner, "Taking: " + topic + " checking disk")
        self.assertIn("accepted, " + owner, self.ask(requester, "cmd", "board build-resource")["info"])
        self.say_as(owner, "Reply: " + topic + " the report is ready")
        self.say_as(owner, "Done: " + topic + " passed; evidence /tmp/build-report.log")
        got = self.lc("hook", self.sids[requester], "--force").stdout
        self.assertIn("Taking: " + topic, got)
        self.assertIn("the report is ready", got)
        self.assertIn("Done: " + topic, got)
        self.assertEqual(self.lc("hook", self.sids[bystander], "--force").stdout, "")
        self.assertNotIn(topic + " [", self.ask(requester, "cmd", "board")["info"])
        self.assertIn("Done: " + topic, self.ask(requester, "cmd", "thread " + topic)["info"])

    def sid_of(self, proc):
        try:
            with open(os.path.join(self.tmp, "acct2", "sessions", f"{proc.pid}.json")) as f:
                return json.load(f)["sessionId"]
        except OSError:
            return None

    def test_b2_the_board_drops_a_request_once_everyone_in_it_is_gone(self):
        requester, target, reader = self.new_reader(), self.new_reader(), self.new_reader()
        topic = "gone-" + uuid.uuid4().hex[:8]
        self.ask(requester, "cmd", shlex.join(["request", topic, "@" + target, "gone-resource", "look at it"]))
        on_board = lambda: topic + " [" in self.ask(reader, "cmd", "board")["info"]
        for name in (requester, target):
            self.assertTrue(on_board())
            proc = next(p for p in self.procs if self.sid_of(p) == self.sids[name].upper())
            os.remove(os.path.join(self.tmp, "acct2", "sessions", f"{proc.pid}.json"))
            proc.kill()
            proc.wait()
            self.assertTrue(wait_for(lambda: self.sids[name] not in self.nicks(), 40))
        self.assertFalse(on_board())

    def test_c_only_updates_coalesce_and_full_events_survive_log_rotation(self):
        reader, sender = self.new_reader(), self.names[1]
        self.ask(reader, "cmd", "sub Update:@progress")
        refs = []
        for i in range(3):
            result = self.ask(sender, "say", f"Update: progress revision {i}")
            refs.append(result["event"])
        first = self.ask(sender, "say", f"Need: {reader} preserve first request")["event"]
        self.ask(sender, "say", f"Need: {reader} preserve second request")
        with open(os.path.join(self.state, "general.log"), "w") as f:
            f.write("")
        got = self.lc("hook", self.sids[reader], "--force").stdout
        self.assertIn("revision 2", got)
        self.assertNotIn("revision 0", got)
        self.assertNotIn("revision 1", got)
        self.assertIn("preserve first request", got)
        self.assertIn("preserve second request", got)
        self.assertIn("superseded by", self.ask(reader, "cmd", "receipts " + refs[0])["info"])
        self.assertIn("preserve first request", self.ask(reader, "cmd", "get " + first)["info"])
        self.assertEqual(self.lc("hook", self.sids[reader], "--force").stdout, "")
        self.say_as(sender, "Update: progress revision 2")
        self.assertEqual(self.lc("hook", self.sids[reader], "--force").stdout, "")
        self.say_as(sender, "Update: progress revision 3")
        self.assertIn("revision 3", self.lc("hook", self.sids[reader], "--force").stdout)

    def test_d_focused_feed_keeps_mentions_and_resource_talk(self):
        reader, sender = self.new_reader(), self.names[1]
        self.say_as(sender, "plain unrelated room chatter")
        self.say_as(sender, "Reply: untracked unrelated status")
        self.say_as(sender, reader + " please check this fact")
        self.ask(reader, "join", "", "#focused-resource")
        self.say_as(sender, "relevant resource talk", "#focused-resource")
        got = self.lc("hook", self.sids[reader], "--force").stdout
        self.assertIn("please check this fact", got)
        self.assertIn("relevant resource talk", got)
        self.assertNotIn("unrelated", got)
        self.ask(reader, "cmd", "feed all")
        self.say_as(sender, "plain room chatter after opting in")
        self.assertIn("after opting in", self.lc("hook", self.sids[reader], "--force").stdout)

    def test_d2_a_line_to_one_lane_stays_out_of_the_other_inboxes(self):
        reader, target, sender = self.new_reader(), self.new_reader(), self.new_reader()
        # One line said in the repo's channels makes the reader a member of both.
        self.say_as(reader, "Filed: d2-id", "")
        self.say_as(reader, "Taking: d2-work a fix", "")
        self.assertTrue(wait_for(lambda: {"#repo", "#repo-gate"} <= set(self.nicks()[self.sids[reader]]["chans"])))
        self.say_as(sender, f"@{target} d2-verdict: PASS.", "#repo-gate")
        self.say_as(sender, f"@{target} d2-aside", "#repo")
        self.say_as(sender, f"Need: @{target} d2-need", "")
        self.say_as(sender, "Need: Lex d2-owner-ask", "")
        self.say_as(sender, "d2-for-everyone", "#repo")
        self.say_as(sender, "Need: d2-open-ask from anyone", "")
        self.say_as(sender, f"Need: every lane d2-broadcast @{target} @{self.names[1]}", "")
        got, theirs = (self.lc("hook", self.sids[n], "--force").stdout for n in (reader, target))
        for word in ("d2-verdict", "d2-aside", "d2-need", "d2-owner-ask"):
            self.assertNotIn(word, got)
        for word in ("d2-for-everyone", "d2-open-ask", "d2-broadcast"):
            self.assertIn(word, got)
        for word in ("d2-verdict", "d2-aside", "d2-need"):
            self.assertIn(word, theirs)
        self.lc("say", f"@{sender} noted", sender="Lex")  # ends the sender's hold

    def test_d3_a_line_to_the_reader_is_whole_and_an_ack_wakes_nobody(self):
        reader, sender = self.new_reader(), self.new_reader()
        self.ask(reader, "join", "", "#d3-topic")
        self.say_as(sender, f"@{reader} " + "detail " * 100 + "own-end")
        self.say_as(sender, "detail " * 100 + "talk-end", "#d3-topic")
        got = self.lc("hook", self.sids[reader], "--force").stdout
        self.assertIn("own-end", got)
        self.assertNotIn("talk-end", got)
        time.sleep(WAKE_S + 1)
        start = len(self.bridge_out())
        self.say_as(sender, f"@{reader} Heard: d3-ack the restart")
        self.say_as(sender, f"Update: d3-progress half done @{reader}")
        time.sleep(WAKE_S + 1)
        self.assertNotIn(f"wake {reader}:", self.bridge_out()[start:])
        got = self.lc("hook", self.sids[reader], "--force").stdout
        self.assertIn("d3-ack", got)
        self.assertIn("d3-progress", got)
        self.say_as(sender, f"@{reader} Heard: d3-ask the restart. Which host?")
        self.assertTrue(wait_for(lambda: f"wake {reader}:" in self.bridge_out()[start:], 10))

    def test_d4_a_block_stays_under_the_hook_limit_and_loses_no_line(self):
        reader, sender = self.new_reader(), self.new_reader()
        for i in range(14):
            self.say_as(sender, f"@{reader} d4-{i:02d}. " + "detail " * 150)
        blocks = []
        while len(blocks) < 6:
            got = self.lc("hook", self.sids[reader], "--force").stdout
            if not got:
                break
            blocks.append(got)
        self.assertGreater(len(blocks), 1)
        self.assertLess(max(len(b) for b in blocks), 10000)
        self.assertIn("unread lines remain", blocks[0])
        self.assertEqual(re.findall(r"d4-(\d\d)\.", "".join(blocks)), [f"{i:02d}" for i in range(14)])

    def test_d5_a_line_to_the_reader_passes_a_backlog_of_talk(self):
        reader, sender = self.new_reader(), self.new_reader()
        self.ask(reader, "join", "", "#room-backlog")
        self.lc("hook", self.sids[reader], "--force")
        for i in range(36):
            self.say_as(sender, f"d5-{i:02d}. " + "talk " * 70, "#room-backlog")
        self.say_as(sender, f"@{reader} d5-ask: is the build done?")
        blocks = []
        while len(blocks) < 6:
            got = self.lc("hook", self.sids[reader], "--force").stdout
            if not got:
                break
            blocks.append(got)
        self.assertIn("d5-ask", blocks[0])
        self.assertIn("unread lines remain", blocks[0])
        text = "".join(blocks)
        self.assertEqual(text.count("d5-ask"), 1)
        self.assertEqual(re.findall(r"d5-(\d\d)\.", text), [f"{i:02d}" for i in range(36)])

    def test_d6_a_notice_to_all_is_whole_and_wakes_nobody(self):
        reader, sender = self.new_reader(), self.new_reader()
        start = len(self.bridge_out())
        self.say_as(sender, "@all Update: d6-notice " + "detail " * 100 + "notice-end")
        time.sleep(WAKE_S + 1)
        self.assertNotIn(f"wake {reader}:", self.bridge_out()[start:])
        self.assertIn("notice-end", self.lc("hook", self.sids[reader], "--force").stdout)
        self.say_as(sender, "detail " * 100 + "@all stop the d6 builds")
        self.assertTrue(wait_for(lambda: f"wake {reader}:" in self.bridge_out()[start:], 10))
        self.assertIn("stop the d6 builds", self.lc("hook", self.sids[reader], "--force").stdout)

    def test_d7_only_an_ask_or_an_answer_wakes_a_lane_and_the_sender_is_told(self):
        asker, idle = self.new_reader(), "i" + uuid.uuid4().hex[:8]
        self.sids[idle] = self.session(idle, "acct2", status="idle")
        self.assertTrue(wait_for(lambda: self.sids[idle] in self.nicks()))
        def woken(name, start):
            time.sleep(WAKE_S + 1)
            return self.bridge_out()[start:].count(f"wake {name}:")
        start = len(self.bridge_out())
        out = self.ask(asker, "say", f"@{idle} please build d7 first")
        self.assertIn(f"idle, not woken by this line: {idle}", out["info"])
        out = self.ask(asker, "say", f"Landed: d7-sha the fix @{idle}")
        self.assertNotIn("not woken", out["info"])
        self.assertEqual(woken(idle, start), 0)
        self.assertIn("please build d7 first", self.lc("hook", self.sids[idle], "--force").stdout)
        # A Need: wakes, and so does a script's line, since a script reads no answer.
        out = self.ask(asker, "say", f"Need: @{idle} build d7 first")
        self.assertNotIn("not woken", out["info"])
        self.assertEqual(woken(idle, start), 1)
        self.lc("hook", self.sids[idle], "--force")
        self.lc("say", "#general", f"@{idle} d7-id: PASS.", sender="t-leash")
        self.assertEqual(woken(idle, start), 2)
        self.lc("hook", self.sids[idle], "--force")
        # The first line back to a lane that asked is its answer; an acknowledgement is none, and later lines are talk.
        self.say_as(idle, f"@{asker} is the d7 host free?")
        self.lc("hook", self.sids[asker], "--force")
        start = len(self.bridge_out())
        self.say_as(asker, f"@{idle} Heard: the d7 host")
        self.assertEqual(woken(idle, start), 0)
        self.say_as(asker, f"@{idle} it is free")
        self.assertEqual(woken(idle, start), 1)
        self.lc("hook", self.sids[idle], "--force")
        self.say_as(asker, f"@{idle} and it has 64 GB")
        self.assertEqual(woken(idle, start), 1)

    def test_d9_to_counts_before_and_after_the_text(self):
        reader = self.new_reader()
        for i, args in enumerate((("--to", reader, "#general", "d9-0 text"), ("#general", "d9-1 text", "--to", reader))):
            out = self.lc("say", *args, sender="t-script")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn(f"to: {reader}", out.stdout)
            self.assertIn(f"\t@{reader} d9-{i} text\n", self.log())
        out = self.lc("say", "#general", "d9-2 text", "--to", sender="t-script")
        self.assertNotEqual(out.returncode, 0)
        self.assertNotIn("d9-2", self.log())

    def test_d8_a_successor_takes_over_the_open_waits_and_requests(self):
        old, worker, new = self.new_reader(), self.new_reader(), "s" + uuid.uuid4().hex[:8]
        request, topic = "heir-" + uuid.uuid4().hex[:8], "heirbox" + uuid.uuid4().hex[:6]
        self.ask(old, "cmd", f"request {request} @{worker} {topic} report the result")
        self.ask(old, "say", f"Waiting: {topic} for my build", "")
        sid = str(uuid.uuid4())
        lineage = os.path.join(os.path.dirname(self.state), "lineage")
        os.makedirs(lineage, exist_ok=True)
        with open(os.path.join(lineage, sid.upper()), "w") as f:
            f.write(f"2\t{self.sids[old].upper()}\n")
        self.sids[new] = self.session(new, "acct2", sid=sid)
        self.assertTrue(wait_for(lambda: f"handover {new}: waits ['{topic}'], requests ['{request}']" in self.bridge_out()), self.bridge_out()[-600:])
        who = self.lc("who", topic, sender="t-script").stdout
        self.assertIn(f"waiting {new} (", who)
        self.assertNotIn(old, who)
        start = len(self.bridge_out())
        self.ask(worker, "say", f"Released: {topic} done", "")
        self.assertTrue(wait_for(lambda: f"wake {new}:" in self.bridge_out()[start:], 10))
        self.lc("hook", self.sids[new], "--force")
        time.sleep(WAKE_S + 1)
        self.say_as(worker, f"Taking: {request} started")
        self.say_as(worker, f"Done: {request} checked /tmp/evidence")
        self.assertTrue(wait_for(lambda: self.bridge_out()[start:].count(f"wake {new}:") == 2, 10))
        self.assertNotIn(f"wake {old}:", self.bridge_out()[start:])
        # The successor can close what its predecessor asked.
        second = "heir-" + uuid.uuid4().hex[:8]
        self.ask(new, "cmd", f"request {second} @{worker} {topic} one more")
        self.assertTrue(self.raw_ask(new, "say", f"Cancel: {second}")["ok"])

    def test_e_ownership_conflicts_restart_and_unread_recovery(self):
        requester, target = self.new_reader(), self.new_reader()
        name = "race-" + uuid.uuid4().hex[:8]
        result = self.ask(requester, "cmd", f"request {name} @{target} shared-resource check the report")
        ref = re.search(r"\be[0-9a-f]{16}\b", result["info"]).group()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.raw_ask, lane, "say", f"Taking: {name} accepted") for lane in (requester, target)]
            results = [f.result() for f in futures]
        self.assertEqual(sum(r["ok"] for r in results), 1, results)
        winner = requester if results[0]["ok"] else target
        loser = target if winner == requester else requester
        rejected = self.raw_ask(loser, "say", f"Done: {name} no evidence from owner")
        self.assertFalse(rejected["ok"])
        duplicate = self.raw_ask(requester, "cmd", f"request {name} @{target} shared-resource duplicate")
        self.assertFalse(duplicate["ok"])
        self.bridge.terminate()
        self.bridge.wait(10)
        type(self).bridge = subprocess.Popen(["/usr/bin/python3", IRC, "serve"], env=self.env,
                                            stdout=self.out, stderr=subprocess.STDOUT)
        self.assertTrue(wait_for(lambda: self.lc("status").returncode == 0))
        self.assertTrue(wait_for(lambda: self.sids[target] in self.nicks()))
        board = self.ask(requester, "cmd", "check shared-resource")["info"]
        self.assertIn("accepted, " + winner, board)
        self.assertIn("check the report", self.ask(target, "cmd", "get " + ref)["info"])
        self.assertIn(name, self.lc("hook", self.sids[target], "--force").stdout)
        self.say_as(winner, f"Done: {name} passed; evidence /tmp/report")
        self.assertFalse(self.raw_ask(winner, "say", f"Taking: {name} again")["ok"])

    def test_e1_the_owners_line_wakes_at_once_and_takes_a_queued_wake_along(self):
        name, asker = self.names[3], self.names[1]
        time.sleep(WAKE_S)
        base = len(self.bridge_out())
        def count():
            return self.bridge_out()[base:].count(f"wake {name}:")
        self.say_as(asker, f"@{name} does this open the window? " + uuid.uuid4().hex[:8])
        self.assertTrue(wait_for(lambda: count() == 1, 10))
        first = time.time()
        self.say_as(asker, f"@{name} does this wait for the window? " + uuid.uuid4().hex[:8])
        time.sleep(0.3)
        self.assertEqual(count(), 1)
        self.ask(name, "owner-say", f"@{name} are you there " + uuid.uuid4().hex[:8], "#general")
        self.assertTrue(wait_for(lambda: count() == 2, 10))
        self.assertLess(time.time() - first, WAKE_S - 0.5)
        # The queued wake went along: none is left at the end of the window.
        time.sleep(WAKE_S + 1)
        self.assertEqual(count(), 2)

    def test_e2_one_wake_per_window_carries_later_asks_and_survives_a_restart(self):
        # An existing lane: a new one would push other tests' rows out of the lanes table's window.
        name, asker = self.names[3], self.names[1]
        time.sleep(WAKE_S)
        base = len(self.bridge_out())
        def count():
            return self.bridge_out()[base:].count(f"wake {name}:")
        def ask(n):
            self.say_as(asker, f"@{name} ask {n} " + uuid.uuid4().hex[:8] + "?")
        # Asks inside the window ride one wake at its end.
        ask(1)
        self.assertTrue(wait_for(lambda: count() == 1, 10))
        first = time.time()
        ask(2)
        ask(3)
        self.assertTrue(wait_for(lambda: count() == 2, 10))
        self.assertGreaterEqual(time.time() - first, WAKE_S - 0.5)
        time.sleep(WAKE_S + 1)
        self.assertEqual(count(), 2)
        # A queued wake whose lines the session read at a hook is dropped.
        ask(4)
        self.assertTrue(wait_for(lambda: count() == 3, 10))
        ask(5)
        self.assertIn("ask 5", self.lc("hook", self.sids[name], "--force").stdout)
        time.sleep(WAKE_S + 1)
        self.assertEqual(count(), 3)
        # A queued wake survives a bridge restart: the new bridge sends it.
        ask(6)
        self.assertTrue(wait_for(lambda: count() == 4, 10))
        ask(7)
        self.bridge.terminate()
        self.bridge.wait(10)
        self.assertEqual(count(), 4)
        type(self).bridge = subprocess.Popen(["/usr/bin/python3", IRC, "serve"], env=self.env,
                                            stdout=self.out, stderr=subprocess.STDOUT)
        self.assertTrue(wait_for(lambda: self.lc("status").returncode == 0))
        self.assertTrue(wait_for(lambda: count() == 5, 20), self.bridge_out()[-2000:])

    def test_e3_sendmessage_to_a_room_nick_goes_to_the_room(self):
        sender, target = self.names[1], self.names[2]
        def hook(to, cwd=None):
            data = {"hook_event_name": "PreToolUse", "tool_name": "SendMessage", "session_id": self.sids[sender].upper(),
                    "cwd": cwd or self.repo, "tool_input": {"to": to, "message": "build is on main " + uuid.uuid4().hex[:8]}}
            r = subprocess.run([sys.executable, IRC, "sendmessage"], input=json.dumps(data), env=self.env,
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout, data["tool_input"]["message"]
        out, message = hook(target)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        ref = re.search(r"\b(e[0-9a-f]+)\b", decision["permissionDecisionReason"])[1]
        self.assertIn(f"#general {sender}: @{target} {message}", self.ask(target, "cmd", "get " + ref)["info"])
        self.assertIn(message, self.lc("hook", self.sids[target], "--force").stdout)
        # A target outside the room, or a sender outside a team repo, keeps SendMessage.
        self.assertEqual(hook(f"t{TAG}-subagent")[0], "")
        self.assertEqual(hook(target, cwd=self.tmp)[0], "")

    def test_f_role_lookup_recovers_when_git_becomes_available(self):
        repo = os.path.join(self.tmp, "late-repo")
        os.makedirs(os.path.join(repo, ".claude"))
        with open(os.path.join(repo, ".claude", "team.json"), "w") as f:
            f.write("{}")
        name = "late-role-" + uuid.uuid4().hex[:6]
        sid = self.session(name, "acct2")
        self.sids[name] = sid
        for path in glob.glob(os.path.join(self.tmp, "acct2", "sessions", "*.json")):
            with open(path) as f:
                data = json.load(f)
            if data["sessionId"].lower() == sid:
                data["cwd"] = repo
                with open(path, "w") as f:
                    json.dump(data, f)
                break
        self.assertTrue(wait_for(lambda: sid in self.nicks()))
        self.assertEqual(self.nicks()[sid]["role"], "")
        subprocess.run(["git", "init", "-q", repo], check=True)
        roles = os.path.join(repo, ".git", "lc-team", "roles")
        os.makedirs(roles)
        with open(os.path.join(roles, sid.upper()), "w") as f:
            f.write("lead\n")
        self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("role") == "lead", 12))

    def test_g_native_owner_messages_and_request_handoff(self):
        target, successor, reader = self.new_reader(), self.new_reader(), self.new_reader()
        name = "native-" + uuid.uuid4().hex[:8]
        self.lc("leave", sender="Lex")
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as c:
            c.sendall(b"NICK Lex\r\nUSER lex 0 * :Lex\r\nJOIN #general\r\n")
            with c.makefile("rb") as stream:
                while b" 366 " not in stream.readline():
                    pass
                c.sendall(f"PRIVMSG #general :Need: {name} @{target} check /tmp/evidence\r\n".encode())
                self.assertTrue(wait_for(lambda: name in self.ask(reader, "cmd", "board")["info"]))
                result = self.lc("hook", self.sids[reader], "--force")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(name, result.stdout, result.stderr)
                self.assertIn(name, self.lc("hook", self.sids[target], "--force").stdout)
                self.say_as(target, f"Taking: {name} reading evidence")
                self.say_as(target, f"Assign: {name} @{successor}")
                self.assertIn("unclaimed", self.ask(reader, "cmd", "board " + name)["info"])
                self.assertFalse(self.raw_ask(target, "say", f"Taking: {name} reclaim")["ok"])
                self.say_as(successor, f"Taking: {name} continuing")
                self.say_as(successor, f"Done: {name} verified /tmp/evidence")
                c.sendall(b"PRIVMSG #general :please acknowledge this owner message\r\n")
                self.assertTrue(wait_for(lambda: "please acknowledge this owner message" in self.log()))
                self.assertIn("please acknowledge this owner message", self.lc("hook", self.sids[reader], "--force").stdout)

    def test_owner_mentions_isolate_inboxes_even_with_full_feed(self):
        target, reader = self.new_reader(), self.new_reader()
        self.ask(reader, "cmd", "feed all")
        self.say_as(reader, "owner-isolation previous speaker")
        for address, expected in (("@" + target, True), ("@unknown-lane", False), ("@all", True)):
            message = address + " owner-isolation " + uuid.uuid4().hex
            self.assertEqual(self.lc("say", message, sender="Lex").returncode, 0)
            got = self.lc("hook", self.sids[target], "--force").stdout
            self.assertEqual(message in got, expected)
            got = self.lc("hook", self.sids[reader], "--force").stdout
            self.assertEqual(message in got, address == "@all")

    def test_short_mentions_and_phone_owner_keep_targeted_delivery(self):
        target, other = self.names[1], self.new_reader()
        suffix = target.partition("-")[2]
        for address in (suffix, target[:-1]):
            marker = "short-name-" + uuid.uuid4().hex
            if address == suffix:
                result = self.ask(other, "owner-say", "@" + address + " " + marker)
                self.assertEqual(result["nick"], "Lex-phone")
                event = self.ask(other, "cmd", "get " + result["event"])["info"]
                self.assertIn("Lex", event)
                self.assertIn("@" + target, event)
                self.assertIn(marker, self.lc("hook", self.sids[target], "--force").stdout)
                self.assertNotIn(marker, self.lc("hook", self.sids[other], "--force").stdout)
            else:
                result = self.raw_ask(other, "owner-say", "@" + address + " " + marker)
                self.assertFalse(result["ok"])
                self.assertIn("ambiguous", result["err"])
                self.assertNotIn(marker, self.lc("hook", self.sids[target], "--force").stdout)
        marker = "unique-prefix-" + uuid.uuid4().hex
        self.ask(other, "owner-say", "@" + other[:-1] + " " + marker)
        self.assertIn(marker, self.lc("hook", self.sids[other], "--force").stdout)

    def test_observer_copies_are_durable_without_agent_delivery(self):
        sender, reader = self.names[1], self.new_reader()
        self.ask(reader, "join", "", "#steps")
        self.ask(reader, "cmd", "feed all")
        marker = "observer-" + uuid.uuid4().hex
        payload = json.dumps({"tool_id": marker, "to": reader, "message": "Need: " + marker + " @all"})
        first = self.ask(sender, "observe", payload)["event"]
        self.assertEqual(self.ask(sender, "observe", payload)["event"], first)
        self.assertIn(marker, self.ask(reader, "cmd", "get " + first)["info"])
        self.assertNotIn(marker, self.lc("hook", self.sids[reader], "--force").stdout)
        reply = "observer-reply-" + uuid.uuid4().hex
        self.ask(sender, "owner-say", "@" + reader + " " + reply, "#steps")
        delivered = self.lc("hook", self.sids[reader], "--force").stdout
        self.assertIn(reply, delivered)
        self.assertNotIn(marker, delivered)
        import sqlite3
        with sqlite3.connect(os.path.join(self.state, "events.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM deliveries WHERE event=?", (int(first[1:], 16),)).fetchone()[0], 0)
        hook = {"hook_event_name": "PostToolUse", "tool_name": "SendMessage", "session_id": self.sids[sender],
                "tool_use_id": marker + "-hook", "tool_input": {"to": reader, "message": marker + "-hook"}}
        result = subprocess.run([sys.executable, IRC, "observe"], input=json.dumps(hook), env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn(marker, self.lc("hook", self.sids[reader], "--force").stdout)
        with sqlite3.connect(os.path.join(self.state, "events.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM observations WHERE sender=?", (self.sids[sender],)).fetchone()[0], 2)

    def test_weechat_preserves_wrapped_text_and_input_on_reload(self):
        probe = os.path.join(self.tmp, "client-probe.py")
        result = os.path.join(self.tmp, "client-result.json")
        script = r'''import json, time
import weechat as w
w.register("room_probe", "lc", "1", "MIT", "Room rendering integration", "", "")
phase = 0
original = "@Lex " + "padding αβ 中文 " * 24 + "ENDMARK"
def check(data, remaining):
    global phase
    b = w.buffer_search("irc", "room.#general")
    if not b:
        return w.WEECHAT_RC_OK
    try:
        if phase == 0:
            keys = w.infolist_get("key", "", "mouse")
            bound = {}
            while w.infolist_next(keys):
                bound[w.infolist_string(keys, "key")] = w.infolist_string(keys, "command")
            w.infolist_free(keys)
            assert bound.get("@chat(irc.room.*):button1") == "hsignal:room_reply", "old click binding survived script load"
            w.command(b, "/buffer " + w.buffer_get_string(b, "full_name"))
            w.buffer_set(b, "input", "draft @Lex survives")
            nick = w.buffer_get_string(b, "localvar_nick")
            w.prnt_date_tags(b, int(time.time()), "irc_privmsg,nick_leash", "leash\t@probe-7b GRAYMARK: PASS.")
            w.prnt_date_tags(b, int(time.time()), "irc_privmsg,nick_" + LIVE, LIVE + "\t[[@Picard|using dev0]] HDRMARK")
            w.prnt_date_tags(b, int(time.time()), "irc_privmsg,nick_" + nick + ",notify_highlight", nick + "\t" + original)
            phase = 1
            return w.WEECHAT_RC_OK
        hd = w.hdata_get("line_data")
        lines = w.hdata_pointer(w.hdata_get("buffer"), b, "own_lines")
        line = w.hdata_pointer(w.hdata_get("lines"), lines, "last_line")
        found = ""
        for _ in range(30):
            if not line: break
            ptr = w.hdata_pointer(w.hdata_get("line"), line, "data")
            msg = w.string_remove_color(w.hdata_string(hd, ptr, "message"), "")
            if "ENDMARK" in msg:
                found = msg
                break
            line = w.hdata_pointer(w.hdata_get("line"), line, "prev_line")
        assert found, "wrapped message tail missing at phase " + str(phase)
        assert " ".join(found.split()) == original, "text changed while wrapping"
        assert "\n" in found, "message did not use explicit rows: " + repr((phase, w.buffer_get_string(b, "localvar_nick"), found[:80]))
        assert len({w.strlen_screen(row) for row in found.split("\n")}) == 1, "background rows have unequal widths"
        assert w.buffer_get_integer(b, "input_multiline") == 0, "paste behavior changed"
        assert w.buffer_get_string(b, "input") == "draft @Lex survives", "input draft changed"
        if phase == 1:
            shown, line2 = [], w.hdata_pointer(w.hdata_get("lines"), lines, "last_line")
            for _ in range(30):
                if not line2: break
                shown.append(w.string_remove_color(w.hdata_string(hd, w.hdata_pointer(w.hdata_get("line"), line2, "data"), "message"), ""))
                line2 = w.hdata_pointer(w.hdata_get("line"), line2, "prev_line")
            assert any("Picard (" + LIVE + ")" in m and "using dev0" in m and "@Picard" not in m for m in shown), "identity header missing: " + repr(shown[:8])
            # A script sender's line (the leash) is set in the quiet gray; a lane's line is not.
            raw, line2 = {}, w.hdata_pointer(w.hdata_get("lines"), lines, "last_line")
            for _ in range(30):
                if not line2: break
                m = w.hdata_string(hd, w.hdata_pointer(w.hdata_get("line"), line2, "data"), "message")
                for mark in ("GRAYMARK", "HDRMARK"):
                    if mark in w.string_remove_color(m, ""):
                        raw[mark] = m
                line2 = w.hdata_pointer(w.hdata_get("line"), line2, "prev_line")
            gray = w.color("244")
            assert gray in raw.get("GRAYMARK", ""), "script line is not gray: " + repr(raw.get("GRAYMARK"))
            assert gray not in raw.get("HDRMARK", gray), "a lane's line is gray: " + repr(raw.get("HDRMARK"))
            phase = 2
            w.command(b, "/python reload room_at")
            return w.WEECHAT_RC_OK
        if phase == 2:
            phase = 3
            w.command(b, "/window splitv 50")
            return w.WEECHAT_RC_OK
        width = w.window_get_integer(w.window_search_with_buffer(b), "win_chat_width") - 1
        assert w.strlen_screen(found.split("\n")[0]) == width, "message did not reflow after resize"
        focus = {"_chat_line": line, "_chat_line_tags": "irc_privmsg"}
        w.hook_hsignal_send("room_reply", focus)
        assert w.buffer_get_string(b, "input") == "draft @Lex survives", "single click changed draft"
        w.hook_hsignal_send("room_reply", focus)
        assert w.buffer_get_string(b, "input") == "@" + w.buffer_get_string(b, "localvar_nick") + " draft @Lex survives", "double click did not preserve draft"
        with open(RESULT, "w") as f: json.dump({"ok": True}, f)
    except Exception as e:
        with open(RESULT, "w") as f: json.dump({"error": str(e)}, f)
    w.command("", "/quit")
    return w.WEECHAT_RC_OK
w.hook_timer(300, 0, 0, "check", "")
'''
        with open(probe, "w") as f:
            # A lane the bridge holds: a nick it does not hold is drawn as a lane that left.
            f.write("RESULT = " + repr(result) + "\nLIVE = " + repr(self.new_reader()) + "\n" + script)
        import pty, fcntl, termios, struct, select
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        client = subprocess.Popen(["weechat", "-d", os.path.join(self.tmp, "weechat"), "-a",
            "-r", "/server add room 127.0.0.1/" + str(self.port) + " -notls -nicks=Lex -autojoin=#general",
            "-r", "/key bindctxt mouse @chat(irc.room.*):button1 hsignal:room_go",
            "-r", "/python load " + os.path.join(ROOT, "room-client.py"),
            "-r", "/set plugins.var.python.room_at.state " + self.state,
            "-r", "/python load " + probe, "-r", "/connect room"],
            stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm-256color"})
        os.close(slave)
        deadline = time.time() + 30
        try:
            while client.poll() is None and time.time() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try: os.read(master, 65536)
                    except OSError: break
            self.assertEqual(client.poll(), 0)
        finally:
            if client.poll() is None:
                client.kill()
            client.wait()
            os.close(master)
        with open(result) as f:
            self.assertEqual(json.load(f), {"ok": True})

    def test_weechat_marks_a_lane_that_left(self):
        """A lane's lines turn gray with one "gone" badge once its session ends, in #general and #lex."""
        leaver, live = f"t{TAG}-leaver", self.new_reader()
        self.sids[leaver] = self.session(leaver, "acct1")
        process = self.procs[-1]
        self.assertTrue(wait_for(lambda: self.sids[leaver] in self.nicks()))
        probe = os.path.join(self.tmp, "gone-probe.py")
        sig = os.path.join(self.tmp, "gone-")
        script = r'''import json, os, time
import weechat as w
w.register("gone_probe", "lc", "1", "MIT", "Gone lane integration", "", "")
started = time.time()
def rows(b):
    """mark -> (body, header): the header is the row printed just above the body."""
    hd, found, above = w.hdata_get("line_data"), {}, []
    line = w.hdata_pointer(w.hdata_get("lines"), w.hdata_pointer(w.hdata_get("buffer"), b, "own_lines"), "last_line")
    while line:
        above.append(w.hdata_string(hd, w.hdata_pointer(w.hdata_get("line"), line, "data"), "message"))
        line = w.hdata_pointer(w.hdata_get("line"), line, "prev_line")
    above.reverse()
    for i, m in enumerate(above):
        for mark in ("LEAVEMARK", "LIVEMARK"):
            if mark in w.string_remove_color(m, ""):
                found[mark] = (m, above[i - 1] if i else "")
    return found
def done(result):
    with open(SIG + "result", "w") as f: json.dump(result, f)
    w.command("", "/quit")
def check(data, remaining):
    try:
        g, lex = w.buffer_search("irc", "room.#general"), w.buffer_search("irc", "room.#lex")
        if time.time() - started > 40:
            return done({"error": "timeout", "general": g and rows(g), "lex": lex and rows(lex)})
        if not g or not lex:
            return w.WEECHAT_RC_OK
        if not os.path.exists(SIG + "ready"):
            if w.nicklist_search_nick(g, "", LEAVER):
                open(SIG + "ready", "w").close()
            return w.WEECHAT_RC_OK
        gray = w.color("244")
        seen = {name: rows(b) for name, b in (("general", g), ("lex", lex))}
        if not os.path.exists(SIG + "seen"):
            if all("LEAVEMARK" in r for r in seen.values()) and "LIVEMARK" in seen["general"]:
                for r in seen.values():
                    body, head = r["LEAVEMARK"]
                    assert "using light" in w.string_remove_color(head, "") and gray not in head and gray not in body, "a live lane is drawn gone: " + repr(head)
                open(SIG + "seen", "w").close()
            return w.WEECHAT_RC_OK
        heads = {name: r["LEAVEMARK"] for name, r in seen.items()}
        if not all(gray in head and gray in body for body, head in heads.values()) or w.nicklist_search_nick(g, "", LEAVER):
            return w.WEECHAT_RC_OK
        for name, (body, head) in heads.items():
            plain = w.string_remove_color(head, "")
            assert "gone" in plain and "using light" not in plain, name + " header keeps its status: " + repr(plain)
            assert w.color("default," + w.config_get_plugin("owner_mention_bg")) not in body, name + " body keeps the owner highlight"
        body, head = seen["general"]["LIVEMARK"]
        assert gray not in head and gray not in body and "gone" not in w.string_remove_color(head, ""), "a live lane turned gray: " + repr(head)
        return done({"ok": True})
    except Exception as e:
        return done({"error": str(e)})
w.hook_timer(300, 0, 0, "check", "")
'''
        with open(probe, "w") as f:
            f.write(f"SIG = {sig!r}\nLEAVER = {leaver!r}\n" + script)
        import pty, fcntl, termios, struct, select
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
        client = subprocess.Popen(["weechat", "-d", os.path.join(self.tmp, "weechat-gone"), "-a",
            "-r", "/server add room 127.0.0.1/" + str(self.port) + " -notls -nicks=Lex -autojoin=#general,#lex",
            "-r", "/python load " + os.path.join(ROOT, "room-client.py"),
            "-r", "/set plugins.var.python.room_at.state " + self.state,
            "-r", "/python load " + probe, "-r", "/connect room"],
            stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm-256color"})
        os.close(slave)
        deadline, said, killed = time.time() + 50, False, False
        try:
            while client.poll() is None and time.time() < deadline:
                if not said and os.path.exists(sig + "ready"):
                    self.say_as(leaver, "Using: light gone probe")
                    self.say_as(leaver, "@Lex LEAVEMARK the plan is on prod")
                    self.say_as(live, "LIVEMARK still here")
                    said = True
                if said and not killed and os.path.exists(sig + "seen"):
                    process.kill()
                    process.wait()
                    killed = True
                if select.select([master], [], [], 0.1)[0]:
                    try: os.read(master, 65536)
                    except OSError: break
            self.assertEqual(client.poll(), 0)
        finally:
            if client.poll() is None:
                client.kill()
            client.wait()
            os.close(master)
        self.assertTrue(killed)
        self.assertNotIn(self.sids[leaver], self.nicks())
        with open(sig + "result") as f:
            self.assertEqual(json.load(f), {"ok": True}, f.name)

    def test_weechat_draws_an_answered_ask_as_solved(self):
        """A Need: Lex line shows "solved" in place of "needs lex" once the lane says Solved: Lex."""
        asker = self.new_reader()
        probe = os.path.join(self.tmp, "solved-probe.py")
        sig = os.path.join(self.tmp, "solved-")
        script = r"""import json, os, time
import weechat as w
w.register("solved_probe", "lc", "1", "MIT", "Solved ask integration", "", "")
started = time.time()
def heads(b):
    # mark -> the header row printed just above the body that holds the mark
    hd, found, above = w.hdata_get("line_data"), {}, []
    line = w.hdata_pointer(w.hdata_get("lines"), w.hdata_pointer(w.hdata_get("buffer"), b, "own_lines"), "last_line")
    while line:
        above.append(w.string_remove_color(w.hdata_string(hd, w.hdata_pointer(w.hdata_get("line"), line, "data"), "message"), ""))
        line = w.hdata_pointer(w.hdata_get("line"), line, "prev_line")
    above.reverse()
    for i, m in enumerate(above):
        for mark in ("ASKMARK", "WAITMARK"):
            if mark in m and i:
                found[mark] = above[i - 1]
    return found
def done(result):
    with open(SIG + "result", "w") as f: json.dump(result, f)
    w.command("", "/quit")
def check(data, remaining):
    try:
        g, lex = w.buffer_search("irc", "room.#general"), w.buffer_search("irc", "room.#lex")
        seen = heads(lex) if lex else {}
        if time.time() - started > 40:
            return done({"error": "timeout", "seen": seen})
        if not g or not lex:
            return w.WEECHAT_RC_OK
        if not os.path.exists(SIG + "ready"):
            if w.nicklist_search_nick(g, "", ASKER):
                open(SIG + "ready", "w").close()
            return w.WEECHAT_RC_OK
        ask, wait = seen.get("ASKMARK", ""), seen.get("WAITMARK", "")
        if not os.path.exists(SIG + "seen"):
            if "needs lex" in ask and "needs lex" in wait:
                open(SIG + "seen", "w").close()
            return w.WEECHAT_RC_OK
        if "solved" not in ask or "needs lex" in wait:
            return w.WEECHAT_RC_OK
        assert "needs lex" not in ask, "the answered ask keeps its hold: " + repr(ask)
        assert "solved" not in wait, "a line said while waiting reads solved: " + repr(wait)
        return done({"ok": True})
    except Exception as e:
        return done({"error": str(e)})
w.hook_timer(300, 0, 0, "check", "")
"""
        with open(probe, "w") as f:
            f.write(f"SIG = {sig!r}\nASKER = {asker!r}\n" + script)
        import pty, fcntl, termios, struct, select
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
        client = subprocess.Popen(["weechat", "-d", os.path.join(self.tmp, "weechat-solved"), "-a",
            "-r", "/server add room 127.0.0.1/" + str(self.port) + " -notls -nicks=Lex -autojoin=#general,#lex",
            "-r", "/python load " + os.path.join(ROOT, "room-client.py"),
            "-r", "/set plugins.var.python.room_at.state " + self.state,
            "-r", "/python load " + probe, "-r", "/connect room"],
            stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm-256color"})
        os.close(slave)
        deadline, said, solved = time.time() + 50, False, False
        try:
            while client.poll() is None and time.time() < deadline:
                if not said and os.path.exists(sig + "ready"):
                    self.ask(asker, "say", "Need: Lex ASKMARK may the probe run?", "")
                    self.say_as(asker, "WAITMARK still waiting", chan="#lex")
                    said = True
                if said and not solved and os.path.exists(sig + "seen"):
                    self.say_as(asker, "Solved: Lex he said yes in my chat")
                    solved = True
                if select.select([master], [], [], 0.1)[0]:
                    try: os.read(master, 65536)
                    except OSError: break
            self.assertEqual(client.poll(), 0)
        finally:
            if client.poll() is None:
                client.kill()
            client.wait()
            os.close(master)
        with open(sig + "result") as f:
            self.assertEqual(json.load(f), {"ok": True}, f.name)
        self.assertNotIn(asker, self.lc("who", "lex", sender="t-script").stdout)
        self.assertNotIn("#lex", self.nicks().get(self.sids[asker], {}).get("chans", []))

    def test_weechat_draws_a_long_message_as_one_block(self):
        """A message cut into IRC pieces shows as one block: one body, no gap, no cut inside a sentence, also after a reload."""
        speaker = self.new_reader()
        words = " ".join(f"word{i:03d}." if i % 9 == 8 else f"word{i:03d}" for i in range(200))
        long = "@Lex STARTLONG " + words + " ENDLONG"
        rows = "STARTROWS the first row\nthe second row " + words[:600] + " ENDROWS"
        self.assertGreater(len(long), 1500)
        probe, sig = os.path.join(self.tmp, "block-probe.py"), os.path.join(self.tmp, "block-")
        script = r'''import json, os, time
import weechat as w
w.register("block_probe", "lc", "1", "MIT", "One block integration", "", "")
started, phase = time.time(), [0]
def shown(b):
    """The displayed rows of the speaker's messages, oldest first, each with its tags."""
    hd, out = w.hdata_get("line_data"), []
    line = w.hdata_pointer(w.hdata_get("lines"), w.hdata_pointer(w.hdata_get("buffer"), b, "own_lines"), "last_line")
    while line:
        ptr = w.hdata_pointer(w.hdata_get("line"), line, "data")
        tags = [w.hdata_string(hd, ptr, str(i) + "|tags_array") for i in range(w.hdata_integer(hd, ptr, "tags_count"))]
        if "nick_" + SPEAKER in tags and "irc_privmsg" in tags and w.hdata_char(hd, ptr, "displayed"):
            out.append(w.string_remove_color(w.hdata_string(hd, ptr, "message"), ""))
        line = w.hdata_pointer(w.hdata_get("line"), line, "prev_line")
    return out[::-1]
def done(result):
    with open(SIG + "result", "w") as f: json.dump(result, f)
    w.command("", "/quit")
def flat(text):
    return " ".join(text.split())
def check(data, remaining):
    try:
        b = w.buffer_search("irc", "room.#general")
        if time.time() - started > 40:
            return done({"error": "timeout", "rows": b and shown(b)})
        if not b:
            return w.WEECHAT_RC_OK
        if not os.path.exists(SIG + "ready"):
            if w.nicklist_search_nick(b, "", SPEAKER):
                open(SIG + "ready", "w").close()
            return w.WEECHAT_RC_OK
        bodies = shown(b)
        if not any("ENDROWS" in m for m in bodies):
            return w.WEECHAT_RC_OK
        stage = ("live", "after reload", "old pieces")[phase[0]]
        if phase[0] == 2:
            assert len(bodies) == 3 and flat(bodies[2]) == "OLDSTART first piece second piece OLDEND", stage + ": " + repr(bodies[2:])
            return done({"ok": True})
        assert len(bodies) == 2, stage + ": a message is drawn as more than one body: " + repr([m[:60] for m in bodies])
        one, two = bodies
        assert flat(one) == flat(LONG), stage + ": the long message changed: " + repr(flat(one)[-200:])
        assert all(row.strip() for row in one.split("\n")[:-1]), stage + ": a gap inside the long message"
        assert flat(two) == flat(ROWS), stage + ": the message of two rows changed: " + repr(flat(two)[:200])
        assert any(row.strip().startswith("the second row") for row in two.split("\n")), stage + ": the row break is lost"
        if phase[0] == 1:
            # Pieces an older script drew as bodies of their own (no piece tag, the cut space dropped).
            w.command(b, "/python unload room_at")
            now = int(time.time())
            w.prnt_date_tags(b, now, "irc_privmsg,nick_" + SPEAKER, SPEAKER + "\tOLDSTART first piece")
            w.prnt_date_tags(b, now, "irc_privmsg,nick_" + SPEAKER, SPEAKER + "\t\u2060second piece OLDEND")
            w.command(b, "/python load " + CLIENT)
        else:
            w.command(b, "/python reload room_at")
        phase[0] += 1
        return w.WEECHAT_RC_OK
    except Exception as e:
        return done({"error": str(e)})
w.hook_timer(300, 0, 0, "check", "")
'''
        with open(probe, "w") as f:
            f.write(f"SIG = {sig!r}\nSPEAKER = {speaker!r}\nLONG = {long!r}\nROWS = {rows!r}\nCLIENT = {os.path.join(ROOT, 'room-client.py')!r}\n" + script)
        import pty, fcntl, termios, struct, select
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
        client = subprocess.Popen(["weechat", "-d", os.path.join(self.tmp, "weechat-block"), "-a",
            "-r", "/server add room 127.0.0.1/" + str(self.port) + " -notls -nicks=Lex -autojoin=#general",
            "-r", "/python load " + os.path.join(ROOT, "room-client.py"),
            "-r", "/set plugins.var.python.room_at.state " + self.state,
            "-r", "/python load " + probe, "-r", "/connect room"],
            stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm-256color"})
        os.close(slave)
        deadline, said = time.time() + 50, False
        try:
            while client.poll() is None and time.time() < deadline:
                if not said and os.path.exists(sig + "ready"):
                    self.say_as(speaker, long)
                    self.say_as(speaker, rows)
                    said = True
                if select.select([master], [], [], 0.1)[0]:
                    try: os.read(master, 65536)
                    except OSError: break
            self.assertEqual(client.poll(), 0)
        finally:
            if client.poll() is None:
                client.kill()
            client.wait()
            os.close(master)
        with open(sig + "result") as f:
            self.assertEqual(json.load(f), {"ok": True}, f.name)

    def row_as(self, name, *args):
        """lc irc row run under a live session: the session file names the shell that starts it."""
        shell = subprocess.Popen(["sh", "-c", 'read go; exec "$0" "$@"', sys.executable, IRC, "row", *args],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        self.procs.append(shell)
        sid = str(uuid.uuid4())
        d = os.path.join(self.tmp, "acct1", "sessions")
        with open(os.path.join(d, f"{shell.pid}.json"), "w") as f:
            json.dump({"sessionId": sid.upper(), "pid": shell.pid, "name": name, "cwd": self.repo, "kind": "interactive", "status": "busy"}, f)
        self.assertTrue(wait_for(lambda: sid in self.nicks()))
        out, err = shell.communicate("\n", timeout=20)
        self.assertEqual(shell.returncode, 0, err)
        return sid, out, os.path.join(d, f"{shell.pid}.json")

    def test_lanes_table_shows_live_rows_only(self):
        rows_path = os.path.join(self.state, "rows.json")
        bad = self.lc("row", "140", "x", "-")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("usage", bad.stderr)
        self.assertNotEqual(self.lc("row", "10", "x", "-", sender="script").returncode, 0)
        logs = {f: os.path.getsize(f) for f in glob.glob(os.path.join(self.state, "*.log"))}
        sid, out, session_file = self.row_as(f"t{TAG}-rower", "40", "wire the lanes table " + "long " * 40, "-")
        self.assertIn("40%", out)
        with open(rows_path) as f:
            rows = json.load(f)
        self.assertEqual(rows[sid]["pct"], 40)
        self.assertEqual(rows[sid]["blocker"], "")
        # "-" is a standing lane: no percent, "standing" in the table.
        stander, out, _ = self.row_as(f"t{TAG}-stander", "-", "reads the docs", "-")
        self.assertIn("standing | reads the docs", out)
        with open(rows_path) as f:
            rows = json.load(f)
        self.assertIsNone(rows[stander]["pct"])
        # A row says nothing in the room: no channel log grows.
        self.assertEqual({f: os.path.getsize(f) for f in logs}, logs)
        dead = str(uuid.uuid4())
        rows[dead] = {"name": "ghost", "pct": 90, "next": "GHOSTMARK", "blocker": "", "at": 0}
        with open(rows_path, "w") as f:
            json.dump(rows, f)

        # More session files than the window has lines; their process is gone, so the bridge skips them.
        crowd = os.path.join(self.tmp, "acct-crowd", "sessions")
        os.makedirs(crowd, exist_ok=True)
        for i in range(45):
            with open(os.path.join(crowd, f"{i}.json"), "w") as f:
                json.dump({"sessionId": str(uuid.uuid4()).upper(), "pid": 99999999, "name": f"a{TAG}-crowd-{i:02}", "kind": "interactive"}, f)
        self.addCleanup(shutil.rmtree, os.path.dirname(crowd))

        probe = os.path.join(self.tmp, "lanes-probe.py")
        result = os.path.join(self.tmp, "lanes-result.json")
        script = r'''import json
import weechat as w
w.register("lanes_probe", "lc", "1", "MIT", "Lanes table integration", "", "")
def check(data, remaining):
    b = w.buffer_search("python", "lanes")
    if not b:
        return w.WEECHAT_RC_OK
    w.command("", "/buffer lanes")
    w.command("", "/wait 1 /python reload room_at")
    w.hook_timer(2500, 0, 1, "read", "")
    return w.WEECHAT_RC_OK
def read(data, remaining):
    b = w.buffer_search("python", "lanes")
    window = w.window_search_with_buffer(b)
    lines = []
    infolist = w.infolist_get("buffer_lines", b, "")
    while w.infolist_next(infolist):
        lines.append(w.string_remove_color(w.infolist_string(infolist, "message"), ""))
    w.infolist_free(infolist)
    with open(RESULT, "w") as f:
        json.dump({"lines": lines, "width": w.window_get_integer(window, "win_chat_width") if window else 0,
                   "height": w.window_get_integer(window, "win_chat_height") if window else 0,
                   "widths": [w.strlen_screen(l) for l in lines]}, f)
    w.command("", "/quit")
    return w.WEECHAT_RC_OK
w.hook_timer(500, 1, 1, "check", "")
'''
        with open(probe, "w") as f:
            f.write("RESULT = " + repr(result) + "\n" + script)
        import pty, fcntl, termios, struct, select
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 90, 0, 0))
        client = subprocess.Popen(["weechat", "-d", os.path.join(self.tmp, "weechat-lanes"), "-a",
            "-r", "/set plugins.var.python.room_at.state " + self.state,
            "-r", "/set plugins.var.python.room_at.sessions " + self.env["LC_IRC_SESSIONS"],
            "-r", "/python load " + os.path.join(ROOT, "room-client.py"),
            "-r", "/python load " + probe],
            stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm-256color"})
        os.close(slave)
        deadline = time.time() + 30
        try:
            while client.poll() is None and time.time() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try: os.read(master, 65536)
                    except OSError: break
            self.assertEqual(client.poll(), 0)
        finally:
            if client.poll() is None:
                client.kill()
            client.wait()
            os.close(master)
        with open(result) as f:
            got = json.load(f)
        text = "\n".join(got["lines"])
        self.assertIn(f"t{TAG}-rower", text)
        self.assertRegex(text, rf"t{TAG}-stander +standing +reads the docs")
        self.assertIn("wire the lanes table", text)
        self.assertIn("…", text)
        self.assertNotIn("GHOSTMARK", text)
        self.assertIn("no row yet", text)
        self.assertLessEqual(len(got["lines"]), got["height"])
        # The crowd sorts before them by name, yet the lanes with a row show first.
        self.assertIn("more lanes", text)
        self.assertLess(text.index(f"t{TAG}-stander"), text.index("no row yet"))
        self.assertTrue(all(width <= got["width"] for width in got["widths"]), got)

        # The session ends: Claude Code removes its session file, and the next row write drops its row.
        os.remove(session_file)
        other, _, _ = self.row_as(f"t{TAG}-rower2", "5", "start", "waiting on dev0")
        with open(rows_path) as f:
            rows = json.load(f)
        self.assertNotIn(sid, rows)
        self.assertNotIn(dead, rows)
        self.assertEqual(rows[other]["blocker"], "waiting on dev0")

    def test_reactions_are_deliberate_durable_and_actor_scoped(self):
        sender, actor, other = self.new_reader(), self.new_reader(), self.new_reader()
        ref = self.ask(sender, "say", "@all reaction-test")['event']
        self.lc("hook", self.sids[actor], "--force")
        self.assertEqual(self.ask(sender, "cmd", "reactions " + ref)['info'], "No reactions.")
        for _ in range(2):
            self.ask(actor, "cmd", "react " + ref + " 👀")
        self.assertEqual(self.ask(sender, "cmd", "reactions " + ref)['info'], "👀 " + actor)
        self.ask(other, "cmd", "unreact " + ref + " 👀")
        self.assertEqual(self.ask(sender, "cmd", "reactions " + ref)['info'], "👀 " + actor)
        self.assertFalse(self.raw_ask(actor, "cmd", "react e1 ✅")['ok'])
        self.assertFalse(self.raw_ask(actor, "cmd", "react " + ref + " nope")['ok'])
        self.ask(other, "cmd", "react " + ref + " ✅")
        self.ask(actor, "cmd", "unreact " + ref + " 👀")
        self.assertEqual(self.ask(sender, "cmd", "reactions " + ref)['info'], "✅ " + other)
        self.assertEqual(self.lc("hook", self.sids[actor], "--force").stdout, "")
        import sqlite3
        with sqlite3.connect(os.path.join(self.state, "events.sqlite3")) as db:
            rows = db.execute("SELECT actor,nick,emoji FROM reactions WHERE event=?", (int(ref[1:], 16),)).fetchall()
        self.assertEqual(rows, [(self.sids[other], other, "✅")])

    def test_native_nudge_reads_unread_room_context_once(self):
        reader = self.new_reader()
        marker = "native-context-" + uuid.uuid4().hex
        self.lc("say", "@" + reader + " " + marker, sender="Lex")
        nudge = "[room] Pending IRC asks. Run lc irc poll; reply to the asks in the room. If the inbox is empty, the hooks already delivered them; no duplicate ACK is needed."
        envelope = "[cmux agent message] from room-test\nMessage id: 123\n---\n[room 1] Ring from Lex\n\n" + nudge + "\n--- end of message 123 ---"
        def receive():
            result = subprocess.run([sys.executable, IRC, "native-context", self.sids[reader]],
                                    env=self.env, input=envelope, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        self.assertIn(marker, receive())
        self.assertEqual(receive(), "")

    def test_h_concurrent_hooks_and_claim_state_read(self):
        reader, requester = self.new_reader(), self.new_reader()
        name = "check-" + uuid.uuid4().hex[:8]
        self.ask(requester, "cmd", f"request {name} @{reader} claim-topic blocked by /tmp/report")
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.lc, "hook", self.sids[reader], "--force") for _ in range(2)]
            results = [f.result() for f in futures]
        self.assertEqual(sum(name in r.stdout for r in results), 1)
        env = {**self.env, "LC_ROOM_FROM": "claim-check"}
        env.pop("CLAIM_DIR", None)
        env.pop("CLAIM_HOLDER", None)
        result = subprocess.run([sys.executable, "-c", "from team.claim import room_state; room_state('claim-topic')"],
                                cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(name, result.stdout)
        self.assertIn("/tmp/report", result.stdout)
        bad = self.raw_ask(requester, "say", "sk-abcdefghijklmnopqrstuvwx")
        self.assertFalse(bad["ok"])
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwx", self.ask(requester, "cmd", "check claim-topic")["info"])

    def test_i_owner_bypasses_a_full_batch_without_losing_older_messages(self):
        reader, sender = self.new_reader(), self.names[1]
        self.ask(reader, "cmd", "feed all")
        for i in range(45):
            self.say_as(sender, f"owner-burst-{i:02d}")
        self.assertEqual(self.lc("say", "owner needs an answer now", sender="Lex").returncode, 0)
        first = self.lc("hook", self.sids[reader], "--force").stdout
        self.assertIn("owner needs an answer now", first)
        second = self.lc("hook", self.sids[reader], "--force").stdout
        self.assertNotIn("owner needs an answer now", second)
        received = re.findall(r"owner-burst-\d\d", first + second)
        self.assertEqual(received, [f"owner-burst-{i:02d}" for i in range(45)])
        self.assertEqual(self.lc("hook", self.sids[reader], "--force").stdout, "")

    def test_j_role_snapshot_survives_real_read_denial_and_reconciles(self):
        reader = self.new_reader()
        sid = self.sids[reader]
        path = os.path.join(self.repo, ".git", "lc-team", "roles", sid.upper())
        for role in ("lead", "memory", ""):
            with open(path, "w") as f:
                f.write(role + "\n")
            self.assertEqual(self.lc("roles-sync", sid).returncode, 0)
            os.chmod(path, 0)
            try:
                self.assertFalse(os.access(path, os.R_OK), "this integration test needs an unprivileged user")
                self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("role") == role))
                self.assertEqual(self.lc("hook", sid, "--force").returncode, 0)
                with open(os.path.join(self.state, "roles", sid + ".json")) as f:
                    self.assertEqual(json.load(f)["role"], role)
            finally:
                os.chmod(path, 0o600)

    def test_j2_every_team_role_from_a_denied_read_is_a_mention_group(self):
        # The launchd bridge cannot read roles under ~/Documents (EPERM) and falls back to the snapshot.
        sys.path.insert(0, ROOT)
        from room_events import ROLES
        reader = self.new_reader()
        sid = self.sids[reader]
        path = os.path.join(self.repo, ".git", "lc-team", "roles", sid.upper())
        try:
            for role in ROLES:
                with open(path, "w") as f:
                    f.write(role + "\n")
                self.assertEqual(self.lc("roles-sync", sid).returncode, 0)
                os.chmod(path, 0)
                try:
                    self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("role") == role), role)
                    if role in ("lane", "gate"):  # a lane is no group; the gate is never rung
                        continue
                    nick = self.nicks()[sid]["nick"]
                    start = len(self.bridge_out())
                    said = self.lc("say", f"@{role.capitalize()} probe " + uuid.uuid4().hex[:8], sender="probe-roles")
                    self.assertEqual(said.returncode, 0, said.stderr)
                    self.assertTrue(wait_for(lambda: f"wake {nick}:" in self.bridge_out()[start:], 10), role)
                    time.sleep(1)
                    woken = re.findall(r"(?m)^wake (\S+):", self.bridge_out()[start:])
                    self.assertIn(nick, woken, role)
                finally:
                    os.chmod(path, 0o600)
        finally:
            with open(path, "w") as f:
                f.write("\n")
            self.lc("roles-sync", sid)

    def test_j3_a_role_with_a_team_identity_shows_its_name_beside_the_nick(self):
        reader = self.new_reader()
        sid = self.sids[reader]
        path = os.path.join(self.repo, ".git", "lc-team", "roles", sid.upper())
        try:
            with open(path, "w") as f:
                f.write("picard\n")
            self.assertEqual(self.lc("roles-sync", sid).returncode, 0)
            self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("label") == "Picard"), self.nicks().get(sid))
            self.assertEqual(self.nicks()[sid]["nick"], reader)
            self.assertIn(":[[@Picard]] ", self.wire(lambda: self.say_as(reader, "a line from the general lead")))
            # A role with no identity file shows the role and no name.
            with open(path, "w") as f:
                f.write("lead\n")
            self.assertEqual(self.lc("roles-sync", sid).returncode, 0)
            self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("role") == "lead"))
            self.assertEqual(self.nicks()[sid]["label"], "")
            self.assertIn(":[[lead]] ", self.wire(lambda: self.say_as(reader, "a lead's line")))
        finally:
            with open(path, "w") as f:
                f.write("\n")
            self.lc("roles-sync", sid)

    def bridge_out(self):
        with open(self.out.name) as f:
            return f.read()

    def log(self, chan="general"):
        try:
            with open(os.path.join(self.state, chan + ".log")) as f:
                return f.read()
        except OSError:
            return ""

    def test_1_every_session_on_both_accounts_has_its_nick(self):
        nicks = self.nicks()
        for name in self.names:
            self.assertEqual(nicks[self.sids[name]]["nick"], name)
            self.assertIn("#general", nicks[self.sids[name]]["chans"])
        self.assertEqual(len(self.names[5]), 24)
        for name in self.names[:6]:
            self.assertEqual(self.say_as(name, f"line from {name}"), name)
        for name in self.names[:6]:
            self.assertIn(f"\t{name}\tline from {name}\n", self.log())

    def test_2_codex_title_and_script_sender(self):
        r = self.lc("say", "hello from codex", sender="Codex · Admin UX")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("\tCodex___Admin_UX\thello from codex\n", self.log())

    def test_2b_codex_threads_join_and_receive_their_own_inbox(self):
        sid, other = str(uuid.uuid4()), str(uuid.uuid4())
        env = {**self.env, "CODEX_THREAD_ID": sid}

        def command(*args, environment=env):
            return subprocess.run([sys.executable, IRC, *args], env=environment,
                                  capture_output=True, text=True, timeout=10)

        def hook(**fields):
            event = {"hook_event_name": "UserPromptSubmit", "session_id": sid, **fields}
            received = subprocess.run([sys.executable, os.path.join(ROOT, "codex.py"), "hook"],
                                      env={**env, "CODEX_THREAD_ID": other}, input=json.dumps(event),
                                      capture_output=True, text=True, timeout=10)
            self.assertEqual(received.returncode, 0, received.stderr)
            return json.loads(received.stdout)

        self.assertEqual(hook(), {})
        joined = command("join", "#codex-test")
        self.assertEqual(joined.returncode, 0, joined.stderr)
        key = "codex-" + sid
        self.assertIn(key, self.nicks())
        nick = self.nicks()[key]["nick"]
        self.assertEqual(command("join", "#general", environment={**env, "CODEX_THREAD_ID": other}).returncode, 0)
        self.assertNotEqual(nick, self.nicks()["codex-" + other]["nick"])
        self.assertEqual(command("poll").returncode, 0)
        self.assertEqual(command("say", "#codex-test", "my own Codex line").returncode, 0)
        self.say_as(self.names[1], f"{nick} this is for this thread", "#codex-test")
        seen = os.path.join(self.state, "seen", key)
        os.utime(seen, (time.time() - 61, time.time() - 61))
        context = hook()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("this is for this thread", context)
        self.assertNotIn("my own Codex line", context)
        self.assertEqual(command("poll").stdout, "")

        self.bridge.terminate()
        self.bridge.wait(10)
        self.assertEqual(hook(), {})
        type(self).bridge = subprocess.Popen(["/usr/bin/python3", IRC, "serve"], env=self.env,
                                            stdout=self.out, stderr=subprocess.STDOUT)
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(self.state, "bridge.sock"))))
        # A dormant thread must be a recipient before its next hook reconnects.
        self.assertTrue(wait_for(lambda: self.lc("status").returncode == 0))
        self.lc("say", "Codex restart delivery probe", sender="Lex")
        context = command("poll").stdout
        self.assertIn("Codex restart delivery probe", context)
        self.assertEqual(command("poll").returncode, 0)
        self.assertIn("#codex-test", self.nicks()[key]["chans"])
        self.assertEqual(command("leave").returncode, 0)
        self.assertNotIn(key, self.nicks())
        self.assertFalse(os.path.exists(os.path.join(self.state, "codex", sid + ".json")))
        self.assertEqual(hook(), {})
        self.assertEqual(command("leave", environment={**env, "CODEX_THREAD_ID": other}).returncode, 0)

    def test_codex_child_hook_cannot_claim_parent_inbox(self):
        sid, child = str(uuid.uuid4()), str(uuid.uuid4())
        env = {**self.env, "CODEX_THREAD_ID": sid}
        joined = subprocess.run([sys.executable, IRC, "join", "#general"], env=env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(joined.returncode, 0, joined.stderr)
        key = "codex-" + sid
        nick = self.nicks()[key]["nick"]
        marker = "child-inbox-" + uuid.uuid4().hex
        self.lc("say", "@" + nick + " " + marker, sender="Lex")
        event = {"hook_event_name": "UserPromptSubmit", "session_id": sid, "agent_id": child, "agent_type": "default"}
        consumed = subprocess.run([sys.executable, os.path.join(ROOT, "codex.py"), "hook"], env=env,
                                  input=json.dumps(event), capture_output=True, text=True, timeout=10)
        self.assertEqual(consumed.returncode, 0, consumed.stderr)
        self.assertEqual(json.loads(consumed.stdout), {})
        received = subprocess.run([sys.executable, IRC, "poll"], env=env, capture_output=True, text=True, timeout=10)
        self.assertIn(marker, received.stdout)
        subprocess.run([sys.executable, IRC, "leave"], env=env, capture_output=True, timeout=10, check=True)

    def test_2c_codex_membership_survives_idle_expiry_and_leave(self):
        sid = str(uuid.uuid4())
        env = {**self.env, "CODEX_THREAD_ID": sid}
        key = "codex-" + sid

        def command(*args):
            return subprocess.run([sys.executable, IRC, *args], env=env,
                                  capture_output=True, text=True, timeout=10)

        self.assertEqual(command("join", "#general").returncode, 0)
        self.assertEqual(command("say", "Using: idle-probe a mark").returncode, 0)
        self.assertIn("idle-probe", self.lc("who").stdout)
        other = {**self.env, "CODEX_THREAD_ID": str(uuid.uuid4())}
        subprocess.run([sys.executable, IRC, "join", "#general"], env=other, capture_output=True, timeout=10, check=True)
        self.assertTrue(wait_for(lambda: "codex-" + other["CODEX_THREAD_ID"] in self.nicks()))
        asked = command("request", "idle-request", "@" + self.nicks()["codex-" + other["CODEX_THREAD_ID"]]["nick"], "idle-topic", "one word")
        self.assertEqual(asked.returncode, 0, asked.stderr)
        self.assertIn("idle-request [", self.lc("board").stdout)
        nick = self.nicks()[key]["nick"]
        self.ask(self.names[0], "cmd", f"request held-request @{nick} held-topic 'one more word'")
        self.assertEqual(command("say", "Taking: held-request").returncode, 0)
        self.bridge.terminate()
        self.bridge.wait(10)
        # Shorten only the clock thresholds, using the real bridge and IRC server.
        script = (f"import sys, importlib; sys.path.insert(0, {ROOT!r}); "
                  "m=importlib.import_module('room-irc'); m.GONE_S=0.1; m.SCAN_S=0.1; m.serve()")
        type(self).bridge = subprocess.Popen(["/usr/bin/python3", "-c", script], env=self.env,
                                            stdout=self.out, stderr=subprocess.STDOUT)
        try:
            self.assertTrue(wait_for(lambda: self.lc("status").returncode == 0))
            self.assertEqual(self.lc("say", "ephemeral sender", sender="expiry-control").returncode, 0)
            self.assertTrue(wait_for(lambda: "from-expiry-control" not in self.nicks()))
            self.assertIn(key, self.nicks())
            # An idle Codex member leaves the lists and IRC channels and keeps its deliveries.
            self.assertTrue(wait_for(lambda: self.nicks().get(key, {}).get("present") is False), self.nicks().get(key))
            self.assertNotIn(self.nicks()[key]["nick"] + "\t", self.lc("status").stdout)
            self.assertNotIn("idle-probe", self.lc("who").stdout)
            # A request between members that sleep leaves the board, and nothing of it is lost.
            self.assertTrue(wait_for(lambda: "idle-request [" not in self.lc("board").stdout), self.lc("board").stdout)
            self.assertIn("one word", self.lc("thread", "idle-request").stdout)
            # One that a present lane asked stays, and names its sleeping owner.
            self.assertIn(f"held-request [held-topic]: accepted, {nick} (offline);", self.lc("board").stdout)
            self.assertEqual(self.lc("say", "Codex idle delivery probe", sender="Lex").returncode, 0)
            self.assertIn("Codex idle delivery probe", command("poll").stdout)
            # A line addressed to it is kept too, and the sender hears that it sleeps.
            self.assertTrue(wait_for(lambda: self.nicks().get(key, {}).get("present") is False), self.nicks().get(key))
            nick = self.nicks()[key]["nick"]
            said = self.lc("say", "--to", nick, "Need: a word from the sleeping thread", sender="Lex")
            self.assertEqual(said.returncode, 0, said.stderr)
            self.assertIn(f"to: {nick} (asleep", said.stdout)
            self.assertIn("a word from the sleeping thread", command("poll").stdout)
            self.assertEqual(command("leave").returncode, 0)
            self.assertNotIn(key, self.nicks())
            self.assertFalse(os.path.exists(os.path.join(self.state, "codex", sid + ".json")))
        finally:
            self.bridge.terminate()
            self.bridge.wait(10)
            type(self).bridge = subprocess.Popen(["/usr/bin/python3", IRC, "serve"], env=self.env,
                                                stdout=self.out, stderr=subprocess.STDOUT)
            self.assertTrue(wait_for(lambda: self.lc("status").returncode == 0))
        self.assertNotIn(key, self.nicks())

    def test_codex_name_persists_and_rejects_irc_collisions(self):
        sid = str(uuid.uuid4())
        key, name = "codex-" + sid, "Rowan-" + uuid.uuid4().hex[:6]
        env = {**self.env, "CODEX_THREAD_ID": sid}
        def command(*args):
            return subprocess.run([sys.executable, IRC, *args], env=env, capture_output=True, text=True, timeout=10)
        try:
            self.assertEqual(command("join", "#general").returncode, 0)
            renamed = command("name", name)
            self.assertEqual(renamed.returncode, 0, renamed.stderr)
            self.assertEqual(renamed.stdout.strip(), name)
            self.assertEqual(command("poll").returncode, 0)
            self.assertEqual(command("name").stdout.strip(), name)
            self.assertIn("as " + name, command("say", "named Codex sender").stdout)
            self.lc("say", "@" + name + " same inbox after rename", sender="Lex")
            self.assertIn("same inbox after rename", command("poll").stdout)
            occupied = self.nicks()[self.sids[self.names[0]]]["nick"]
            for unavailable in (occupied, "all", "name with spaces"):
                self.assertNotEqual(command("name", unavailable).returncode, 0)
                self.assertEqual(command("name").stdout.strip(), name)
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as outside:
                taken = "Taken-" + uuid.uuid4().hex[:6]
                outside.sendall(f"NICK {taken}\r\nUSER outside 0 * :Outside\r\n".encode())
                received = b""
                while b" 001 " not in received:
                    received += outside.recv(65536)
                refused = command("name", taken)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("IRC refused", refused.stderr)
                self.assertEqual(command("name").stdout.strip(), name)
            self.bridge.terminate()
            self.bridge.wait(10)
            type(self).bridge = subprocess.Popen(["/usr/bin/python3", IRC, "serve"], env=self.env,
                                                stdout=self.out, stderr=subprocess.STDOUT)
            self.assertTrue(wait_for(lambda: self.lc("status").returncode == 0))
            self.assertTrue(wait_for(lambda: self.nicks().get(key, {}).get("nick") == name))
            self.assertEqual(command("name").stdout.strip(), name)
            self.assertIn("as " + name, command("say", "name survives restart").stdout)
        finally:
            command("leave")

    def test_3_secret_is_refused_and_not_logged(self):
        r = self.lc("say", "the key is sk-abcdefghijklmnopqrstuvwx", sender="t-script")
        self.assertEqual(r.returncode, 3)
        self.assertIn("refused", r.stderr)
        self.assertNotIn("sk-abcdefghij", self.log())
        # A client outside the bridge (Lex's) is filtered at the log.
        c = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(b"NICK Lex\r\nUSER lex 0 * :Lex\r\nJOIN #general\r\nPRIVMSG #general :password=hunter2hunter2\r\nPRIVMSG #general :plain line from Lex\r\n")
        self.assertTrue(wait_for(lambda: "\tLex\tplain line from Lex\n" in self.log()))
        self.assertIn("\tLex\t[refused: the line looked like a secret]\n", self.log())
        self.assertNotIn("hunter2", self.log())
        c.close()

    def test_4_channel_opened_by_an_outside_client_is_logged(self):
        c = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(b"NICK Lex2\r\nUSER lex 0 * :Lex\r\nJOIN #lead-x\r\n")

        def said():
            c.sendall(b"PRIVMSG #lead-x :lead line with PONG in its text\r\n")
            time.sleep(1)
            return "\tLex2\tlead line with PONG in its text\n" in self.log("lead-x")
        self.assertTrue(wait_for(said, 30))
        c.close()

    def test_5_move_keeps_the_identity(self):
        name, sid = self.names[0], self.sids[self.names[0]]
        self.say_as(name, "before the move")
        # lc move: the same session id under a new pid, on the other account, with another name.
        for f in os.listdir(os.path.join(self.tmp, "acct2", "sessions")):
            path = os.path.join(self.tmp, "acct2", "sessions", f)
            with open(path) as fh:
                moved = json.load(fh)["sessionId"].lower() == sid
            if moved:
                os.remove(path)
        new = f"t{TAG}-moved"
        self.session(new, "acct1", sid=sid)
        self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("nick") == new))
        self.sids[new] = sid
        self.assertEqual(self.say_as(new, "after the move"), new)
        self.assertIn(f"\t{name}\tbefore the move\n", self.log())
        self.assertIn(f"\t{new}\tafter the move\n", self.log())

    def end(self, process, sid):
        """Ends a session this test made: the tests that count live lanes must not see it."""
        process.kill()
        process.wait()
        self.assertTrue(wait_for(lambda: sid not in self.nicks(), 15))

    def test_5b_a_lane_gets_its_plain_name_back(self):
        nick = lambda sid: self.nicks().get(sid, {}).get("nick")
        # The old session's file is gone and its process lives: the grace holds its nick.
        name = f"t{TAG}-taken"
        old = self.session(name, "acct1")
        first = self.procs[-1]
        self.assertTrue(wait_for(lambda: nick(old) == name))
        os.remove(os.path.join(self.tmp, "acct1", "sessions", f"{first.pid}.json"))
        new = self.session(name, "acct2")
        self.addCleanup(self.end, self.procs[-1], new)
        self.assertTrue(wait_for(lambda: (nick(new) or "").startswith(name + "-")))
        first.kill()
        first.wait()
        self.assertTrue(wait_for(lambda: nick(new) == name, 15), self.nicks().get(new))
        self.assertNotIn(old, self.nicks())

    def test_5c_a_process_that_runs_a_new_session_frees_the_old_nick(self):
        # /new and lc move: the same process, another session id, the same name.
        nick = lambda sid: self.nicks().get(sid, {}).get("nick")
        name = f"t{TAG}-reborn"
        old, new = self.session(name, "acct1"), str(uuid.uuid4())
        self.addCleanup(self.end, self.procs[-1], new)
        self.assertTrue(wait_for(lambda: nick(old) == name))
        path = os.path.join(self.tmp, "acct1", "sessions", f"{self.procs[-1].pid}.json")
        with open(path) as f:
            data = json.load(f)
        with open(path, "w") as f:
            json.dump({**data, "sessionId": new.upper()}, f)
        self.assertTrue(wait_for(lambda: nick(new) == name, 25), self.nicks().get(new))
        self.assertNotIn(old, self.nicks())

    def test_5d_a_line_to_a_former_name_reaches_the_lane(self):
        before, after = f"t{TAG}-title-of-a-copy", f"t{TAG}-restored"
        sid = self.session(before, "acct1")
        self.addCleanup(self.end, self.procs[-1], sid)
        path = os.path.join(self.tmp, "acct1", "sessions", f"{self.procs[-1].pid}.json")
        self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("nick") == before))
        with open(path) as f:
            data = json.load(f)
        with open(path, "w") as f:
            json.dump({**data, "name": after}, f)
        self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("nick") == after))
        marker = "registry released " + uuid.uuid4().hex[:6]
        self.say_as(self.names[1], f"@{before} {marker}")
        self.assertIn(f"@{after} {marker}", self.log())

    def test_5e_a_busy_moved_lane_keeps_its_launch_name(self):
        # lc move resumes with --name, and the copy's title replaces it while the lane stays busy.
        for title in ("Branched session (Branch 2)", "This repo runs in team mode. First read (Branch)"):
            name = f"t{TAG}-moved-{uuid.uuid4().hex[:4]}"
            p = subprocess.Popen(["/usr/bin/python3", "-c", "import time; time.sleep(600)", "--resume", "X", "--name", name,
                                  "Moved to the other Claude account: the lane's work goes on"],
                                 env={k: v for k, v in os.environ.items() if not k.startswith("CMUX_")})
            self.procs.append(p)
            sid = str(uuid.uuid4())
            path = os.path.join(self.tmp, "acct1", "sessions", f"{p.pid}.json")
            with open(path, "w") as f:
                json.dump({"sessionId": sid.upper(), "pid": p.pid, "name": title, "cwd": self.repo,
                           "kind": "interactive", "status": "busy"}, f)
            # Claude Code removes a session's file at exit; a file left here would stay a live lane row.
            self.addCleanup(os.remove, path)
            self.addCleanup(self.end, p, sid)
            self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("nick") == name), self.nicks().get(sid))

    def test_5f_a_copy_title_without_a_launch_name_stays(self):
        title = f"t{TAG} plain title (Branch)"
        sid = self.session(title, "acct1")
        self.addCleanup(os.remove, os.path.join(self.tmp, "acct1", "sessions", f"{self.procs[-1].pid}.json"))
        self.addCleanup(self.end, self.procs[-1], sid)
        self.assertTrue(wait_for(lambda: self.nicks().get(sid, {}).get("name") == title), self.nicks().get(sid))

    def test_6_a_lane_started_later_reads_back(self):
        self.say_as(self.names[1], "Using: hopsabl2 the test user, filming")
        self.say_as(self.names[1], "small talk nobody needs")
        late = f"t{TAG}-late"
        self.sids[late] = self.session(late, "acct2")
        self.assertTrue(wait_for(lambda: self.sids[late] in self.nicks()))
        r = self.lc("hook", self.sids[late])
        self.assertIn(f"hopsabl2: using {self.names[1]} (", r.stdout)
        self.assertNotIn("small talk", r.stdout)
        self.assertIn("small talk nobody needs", self.lc("read").stdout)
        # Inside the minute nothing more is shown, a mention included.
        self.say_as(self.names[1], f"{late} please look")
        self.say_as(self.names[1], "plain talk every lane hears")
        self.say_as(self.names[1], "Landed: abc1234 bookkeeping", chan="#work")
        self.say_as(self.names[1], "Taking: the sidebar bug", chan="#work")
        self.assertEqual(self.lc("hook", self.sids[late]).stdout, "")
        os.utime(os.path.join(self.state, "seen", self.sids[late]), (time.time() - 61, time.time() - 61))
        r = self.lc("hook", self.sids[late])
        self.assertIn(f"{late} please look", r.stdout)
        self.assertIn("plain talk every lane hears", r.stdout)
        self.assertIn("#repo", r.stdout)
        self.assertIn("Taking: the sidebar bug", r.stdout)
        self.assertNotIn("bookkeeping", r.stdout)
        self.assertIn("Using: hopsabl2 the test user, filming [earlier line, for context]", r.stdout)

    def test_7_named_native_lanes_are_woken_never_the_gate(self):
        idle, gate, busy = f"t{TAG}-idle", f"t{TAG}-gate", self.names[2]
        start = len(self.bridge_out())
        def wakes():
            return re.findall(r"(?m)^wake (\S+):", self.bridge_out()[start:])
        self.say_as(self.names[1], "Landed: abc1234 a line that names nobody")
        self.say_as(self.names[1], f"Need: {idle} {gate} {busy} answer this")
        self.assertTrue(wait_for(lambda: f"wake {idle}: #general" in self.bridge_out()))
        time.sleep(2)
        self.assertCountEqual(wakes(), [idle, busy], self.bridge_out())
        # lc say --to opens the line with an @ for each live session named, and wakes them; a name not live
        # is reported, and a line that reaches nobody is refused.
        r = self.lc("say", "--to", idle, "--to", f"t{TAG}-nobody", "#gate", "some-id: PASS.", sender="t-leash")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"to: {idle}; not live: t{TAG}-nobody", r.stdout)
        self.assertIn(f"\tt-leash\t@{idle} some-id: PASS.\n", self.log("repo-gate"))
        self.assertTrue(wait_for(lambda: len(wakes()) == 3))
        time.sleep(2)
        self.assertCountEqual(wakes(), [idle, busy, idle], self.bridge_out())
        self.assertIn("some-id: PASS.", self.lc("hook", self.sids[idle], "--force").stdout)
        r = self.lc("say", "--to", f"t{TAG}-nobody", "#gate", "other-id: PASS.", sender="t-leash")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"not live in the room: t{TAG}-nobody", r.stderr)

    def test_7b_the_leash_counts_a_ring_by_its_receipts(self):
        lane = self.new_reader()
        gate = os.path.join(self.tmp, "gate-leash")
        os.makedirs(os.path.join(gate, "done"))
        open(os.path.join(gate, "rung.txt"), "w").close()
        with open(os.path.join(gate, "verdicts.md"), "w") as f:
            f.write(f"leash-{TAG}: PASS\n\nleash-gone-{TAG}: FIX\n\nleash-sent-{TAG}: PASS\n\nleash-heir-{TAG}: FIX\n")
        # The lane of leash-heir handed over twice since it filed: its verdict goes to the session that lives now.
        heir, filed, between = self.new_reader(), str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()
        lineage = os.path.join(self.tmp, "leash-lineage")
        os.makedirs(lineage)
        for child, parent in ((between, filed), (self.sids[heir].upper(), between)):
            with open(os.path.join(lineage, child), "w") as f:
                f.write(f"2\t{parent}")
        with open(os.path.join(gate, "done", f"leash-heir-{TAG}.md"), "w") as f:
            f.write(f"Lane: t{TAG}-before {filed}\n")
        # A lane idle for 25 minutes with nothing open is asked for its close, once in all rounds. One that said
        # what it waits for is listed with it and not asked.
        finished, waiting = self.new_reader(), self.new_reader()
        self.say_as(waiting, "Waiting: leash-train the build")
        for path in glob.glob(self.env["LC_IRC_SESSIONS"]):
            with open(path) as f:
                d = json.load(f)
            if d["name"] in (finished, waiting):
                with open(path, "w") as f:
                    json.dump({**d, "status": "idle", "statusUpdatedAt": (time.time() - 25 * 60 - 5) * 1000}, f)
        for rid in (f"leash-{TAG}", f"leash-sent-{TAG}"):
            with open(os.path.join(gate, "done", f"{rid}.md"), "w") as f:
                f.write(f"Lane: {lane}\n")
        # A ring already sent for leash-sent, as an event whose receipts do not list the lane:
        # the leash re-reads those receipts and never says the verdict line again.
        other = re.search(r"\((e[0-9a-f]+)\)", self.lc("say", "--to", self.new_reader(), "#gate", "earlier ring", sender="t-leash").stdout).group(1)
        with open(os.path.join(gate, "ring-sent.txt"), "w") as f:
            f.write(f"verdict-leash-sent-{TAG}\t{lane}\t{other}\n")
        with open(os.path.join(gate, "done", f"leash-gone-{TAG}.md"), "w") as f:
            f.write(f"Lane: t{TAG}-nobody\n")
        bin_dir = os.path.join(self.tmp, "leash-bin")
        os.makedirs(bin_dir, exist_ok=True)
        if not os.path.exists(os.path.join(bin_dir, "lc")):
            # A wrapper, not a symlink: lc finds room-irc.py beside the script it runs as, so a symlink here
            # would run the installed copy instead of this checkout's.
            with open(os.path.join(bin_dir, "lc"), "w") as f:
                f.write(f"#!/bin/bash\nexec {shlex.quote(os.path.join(ROOT, 'bin', 'lex-claude'))} \"$@\"\n")
            os.chmod(os.path.join(bin_dir, "lc"), 0o755)
        env = {**self.env, "GATE_DIR": gate, "GATE_LEASH_INTERVAL": "1", "GATE_LEASH_IDLE_EVERY": "2", "GATE_LEASH_MEMORY": f"t{TAG}-nobody",
               "CLAIM_DIR": os.path.join(self.tmp, "leash-claims"), "CLAIM_SESSIONS": self.env["LC_IRC_SESSIONS"], "LEX_CLAUDE_LINEAGE_DIR": lineage,
               "LEX_CLAUDE_NO_AUTO_UPDATE": "1", "PATH": bin_dir + ":" + self.env["PATH"]}
        # A copy of team/, so the test can change the script under a running leash.
        team = os.path.join(self.tmp, "leash-team")
        shutil.copytree(os.path.join(ROOT, "team"), team, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("room.sh", "room-lib.sh", "room_events.py"):
            shutil.copy(os.path.join(ROOT, name), self.tmp)
        script = os.path.join(team, "gate", "leash.sh")
        log = open(os.path.join(self.tmp, "leash.out"), "w")
        leash = subprocess.Popen(["bash", script], cwd=self.repo, env=env,
                                 stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        try:
            def out():
                with open(os.path.join(self.tmp, "leash.out")) as f:
                    return f.read()
            self.assertTrue(wait_for(lambda: f"rang {lane}: leash-{TAG} PASS" in out(), 30), out())
            self.assertTrue(wait_for(lambda: f"rang {heir}: leash-heir-{TAG} FIX" in out(), 30), out())
            self.assertTrue(wait_for(lambda: f"ring 1/3 for leash-gone-{TAG}" in out(), 30), out())
            self.assertTrue(wait_for(lambda: f"gave up ringing {lane} for leash-sent-{TAG} after 3 tries: PASS sent before as {other}" in out(), 30), out())
            self.assertEqual(self.log("repo-gate").count(f"leash-{TAG}: PASS"), 1)
            self.assertTrue(wait_for(lambda: f"alerted {finished}: idle-" in out(), 30), out())
            with open(os.path.join(gate, "idle.txt")) as f:
                self.assertCountEqual(f.read().splitlines(), [f"{finished}: idle 25 min, no open request, claim or run",
                                                              f"{waiting}: idle 25 min, waits for leash-train"])
            os.remove(os.path.join(gate, "idle.txt"))
            self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(gate, "idle.txt")), 15), "no second round")
            self.assertEqual(self.log().count("Need: idle-close"), 1)
            self.assertNotIn(f"leash-sent-{TAG}", self.log("repo-gate"))
            event = re.search(r"\((e[0-9a-f]+)\)", self.lc("say", "--to", lane, "#gate", "probe", sender="t-leash").stdout).group(1)
            self.assertIn(f"{lane}: ", self.lc("receipts", event).stdout)
            # lc update rewrites the script: the running leash takes the new one, same pid.
            time.sleep(1.1)
            with open(script, "a") as f:
                f.write("# changed\n")
            self.assertTrue(wait_for(lambda: "leash.sh changed: running the new script" in out(), 15), out())
            self.assertIsNone(leash.poll())
            with open(os.path.join(gate, "leash.flock")) as f:
                self.assertEqual(f.read().strip(), str(leash.pid))
        finally:
            leash.terminate()
            leash.wait(10)
            log.close()

    def test_7d_a_lane_outside_a_team_repo_stays_while_its_process_lives(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside, exist_ok=True)
        name = f"t{TAG}-outside"
        p = subprocess.Popen(["sleep", "600"], env={k: v for k, v in os.environ.items() if not k.startswith("CMUX_")})
        self.procs.append(p)
        sid = str(uuid.uuid4())
        self.sids[name] = sid
        with open(os.path.join(self.tmp, "acct1", "sessions", f"{p.pid}.json"), "w") as f:
            json.dump({"sessionId": sid.upper(), "pid": p.pid, "name": name, "cwd": outside, "kind": "interactive", "status": "idle"}, f)
        time.sleep(6)
        self.assertNotIn(sid, self.nicks(), "a session outside a team repo joins at its first line, not before")
        self.say_as(name, "hello from outside a team repo")
        time.sleep(6)  # the next presence scan ties the nick to its process
        start = len(self.bridge_out())
        self.say_as(self.names[1], f"@{name} are you there?")
        self.assertTrue(wait_for(lambda: f"wake {name}:" in self.bridge_out()[start:]), self.bridge_out()[start:])
        # It stays while its process lives, and leaves at the scan after the process ends.
        time.sleep(6)
        self.assertIn(sid, self.nicks())
        p.kill()
        p.wait()
        self.assertTrue(wait_for(lambda: sid not in self.nicks(), 15))

    def test_7c_a_lone_help_flag_sends_nothing(self):
        before = self.log()
        for args in (["say", "--help"], ["say", "#general", "-h"], ["say", "--to", self.names[0], "-help"]):
            r = self.lc(*args, sender="t-help")
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn("usage: lc say", r.stderr)
        r = subprocess.run(["bash", os.path.join(ROOT, "bin", "lex-claude"), "room", "--help"], env={**self.env, "LEX_CLAUDE_NO_AUTO_UPDATE": "1"},
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("usage: lc say", r.stderr)
        r = subprocess.run(["bash", os.path.join(ROOT, "lane.sh"), "--account", "alt", "--help"], cwd=self.repo,
                           env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("usage: lc lane", r.stderr)
        time.sleep(1)
        self.assertEqual(self.log(), before)

    def test_9_a_long_line_is_logged_whole_and_sent_in_pieces(self):
        c = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(b"NICK Lex3\r\nUSER lex 0 * :Lex\r\nJOIN #general\r\n")
        time.sleep(1)
        long = "Using: " + "word " * 150
        self.assertEqual(self.lc("say", "#general", long, sender="t-long").returncode, 0)
        self.assertIn(f"\tt-long\t{long.strip()}\n", self.log())
        c.settimeout(5)
        got = b""
        while got.count(b"t-long!") < 3:
            got += c.recv(65536)
        said = [l.split(" :", 1)[1] for l in got.decode().splitlines() if " PRIVMSG #general :" in l and "t-long" in l]
        self.assertTrue(all(len(l) < 420 for l in said))
        self.assertTrue(all(l.startswith("\u2060") for l in said[1:]))
        self.assertTrue(all(l.endswith("word") for l in said))
        c.close()

    def test_9_long_message_weechat_splits_is_one_event_and_one_ring(self):
        target, sender = "split" + TAG, "wsplit" + TAG
        self.sids[target] = self.session(target, "acct1")
        self.assertTrue(wait_for(lambda: self.sids[target] in self.nicks()))
        original = f"@{target} " + " ".join(f"word{i:03d}" for i in range(120)) + " ENDMARK"
        self.assertGreater(len(original.encode()), 2 * 385)
        probe, result = os.path.join(self.tmp, "split-probe.py"), os.path.join(self.tmp, "split-result.txt")
        with open(probe, "w") as f:
            f.write(f'''import weechat as w
w.register("split_probe", "lc", "1", "MIT", "", "", "")
sent = []
def tick(data, remaining):
    b = w.buffer_search("irc", "room.#general")
    if b and not sent and w.buffer_get_integer(b, "nicklist_nicks_count") > 1:
        w.command(b, {original!r})
        sent.append(1)
    elif sent:
        sent.append(1)
        if len(sent) > 40:
            open({result!r}, "w").write("sent")
            w.command("", "/quit")
    return w.WEECHAT_RC_OK
w.hook_timer(200, 0, 0, "tick", "")
''')
        client = subprocess.Popen(["weechat-headless", "-d", os.path.join(self.tmp, "weechat-split"), "-a",
            "-r", f"/server add room 127.0.0.1/{self.port} -notls -nicks={sender} -autojoin=#general",
            "-r", "/python load " + probe, "-r", "/connect room"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.assertEqual(client.wait(40), 0)
        finally:
            if client.poll() is None:
                client.kill()
                client.wait()
        self.assertTrue(os.path.exists(result), "weechat did not send the line")
        rows = [row for row in self.log().splitlines() if row.split("\t")[1:2] == [sender]]
        self.assertEqual([row.split("\t", 2)[2] for row in rows], [original])
        nick = self.nicks()[self.sids[target]]["nick"]
        self.assertEqual(self.bridge_out().count(f"wake {nick}: #general {sender}\n"), 1)

    def test_8c_the_owner_client_completes_a_lowercase_role_name(self):
        # The completion settings lc irc client gives weechat, and the client script, on a scratch weechat dir.
        import importlib.util
        sys.path.insert(0, ROOT)
        spec = importlib.util.spec_from_file_location("room_irc", IRC)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sets = [line for line in mod.CLIENT if line.startswith("/set weechat.completion.")]
        home, state = os.path.join(self.tmp, "weechat-complete"), os.path.join(self.tmp, "complete-state")
        os.makedirs(os.path.join(home, "python", "autoload"))
        os.makedirs(state)
        shutil.copyfile(os.path.join(ROOT, "room-client.py"), os.path.join(home, "python", "autoload", "room_at.py"))
        with open(os.path.join(state, "nicks.json"), "w") as f:
            json.dump({"k": {"nick": "lane-cd", "label": "Picard"}}, f)
        out = os.path.join(self.tmp, "completed")
        commands = [f"/set plugins.var.python.room_at.state {state}", *sets, "/input insert @pic", "/input complete_next",
                    f"/eval /exec -sh printf %s '${{buffer.input_buffer}}' > {out}", "/wait 2 /quit"]
        client = subprocess.run(["weechat-headless", "--dir", home, "-r", ";".join(commands)],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
        self.assertEqual(client.returncode, 0, client.stderr)
        with open(out) as f:
            self.assertEqual(f.read(), "@Picard ")

    def test_9_pieces_join_only_where_weechat_cut_them(self):
        c = socket.create_connection(("127.0.0.1", self.port))
        sender = "psplit" + TAG
        c.sendall(f"NICK {sender}\r\nUSER p 0 * :p\r\nJOIN #general\r\n".encode())
        time.sleep(1)
        limit = 385  # weechat's text limit in #general at NICKLEN 31

        def fill(tag, size):
            text = tag + " " + "y" * (size - len(tag) - 3) + " z"
            self.assertEqual(len(text), size)
            return text

        def send(*lines, gap=0.5):
            for line in lines:
                c.sendall(f"PRIVMSG #general :{line}\r\n".encode())
                time.sleep(gap)

        def rows():
            return [row.split("\t", 2)[2] for row in self.log().splitlines() if row.split("\t")[1:2] == [sender]]

        cut, nxt = fill("A1", limit - 4), "longword tail of A"  # 381 + 1 + 8 > 385: weechat cut here
        whole, short = fill("B1", 300), "B2 fits"  # 300 + 1 + 2 <= 385: two messages
        word = "C1" + "x" * (limit - 2)  # one word longer than the limit, cut inside it
        late = fill("D1", limit - 4)
        send(cut, nxt, whole, short, word, "C2tail")
        send(late, gap=PIECE_GAP + 1)
        send("longword D2")
        self.assertTrue(wait_for(lambda: len(rows()) >= 6, 15), rows())
        self.assertEqual(rows(), [cut + " " + nxt, whole, short, word + "C2tail", late, "longword D2"])
        c.close()

    def test_9b_a_line_goes_to_the_channel_of_its_call(self):
        for text, chan in (("Using: cluster a deploy", "repo"), ("Landed: abc1234 a fix", "repo"), ("Filed: some-id", "repo-gate"),
                           ("Need: someone an answer", "general"), ("plain talk", "general")):
            self.assertEqual(self.lc("say", text, sender="t-route").returncode, 0)
            self.assertIn(f"\tt-route\t{text}\n", self.log(chan))
        self.assertEqual(self.lc("say", "#general", "Using: a named channel wins", sender="t-route").returncode, 0)
        self.assertIn("\tt-route\tUsing: a named channel wins\n", self.log())

    def test_9b2_each_team_repo_has_its_own_channels(self):
        # Repo "sqn" names its room in team.json; repo "plain" has none and is reached from a worktree, which
        # resolves to its main checkout's directory name.
        named, plain = os.path.join(self.tmp, "named-repo"), os.path.join(self.tmp, "plain")
        for repo, cfg in ((named, '{"room": "SQN"}'), (plain, "{}")):
            os.makedirs(os.path.join(repo, ".claude"))
            with open(os.path.join(repo, ".claude", "team.json"), "w") as f:
                f.write(cfg)
            subprocess.run(["git", "init", "-q", repo], check=True)
        git = ["git", "-C", plain, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "team"], check=True)
        tree = os.path.join(self.tmp, "plain-wt")
        subprocess.run([*git, "worktree", "add", "-q", "--detach", tree], check=True)
        here, sqn, wt = self.new_reader(), f"t{TAG}-sqn", f"t{TAG}-wt"
        self.sids[sqn] = self.session(sqn, "acct1", cwd=named)
        self.sids[wt] = self.session(wt, "acct2", cwd=tree)
        views = lambda name: self.nicks().get(self.sids[name], {}).get("views")
        self.assertTrue(wait_for(lambda: views(sqn) == ["#sqn", "#sqn-gate"]), views(sqn))
        self.assertTrue(wait_for(lambda: views(wt) == ["#plain", "#plain-gate"]), views(wt))
        self.assertEqual(views(here), ["#repo", "#repo-gate"])
        chans = self.nicks()[self.sids[sqn]]["chans"]
        self.assertIn("#sqn", chans)
        self.assertNotIn("#sqn-gate", chans)
        self.assertNotIn("#work", chans)
        self.assertNotIn("#repo", chans)
        # Each repo's calls go to its own channels, and #work or #gate named in a say means them too.
        for name, text, chan, want in ((sqn, "Taking: sqn-work the cart", "", "#sqn"), (sqn, "Filed: sqn-id", "", "#sqn-gate"),
                                       (sqn, "Landed: abc1234 the cart", "#work", "#sqn"), (sqn, "sqn-id2: PASS.", "#gate", "#sqn-gate"),
                                       (wt, "Taking: plain-work a page", "", "#plain"), (wt, "Using: cluster a deploy", "", "#plain"),
                                       (here, "Taking: repo-work a fix", "", "#repo")):
            self.assertEqual(self.ask(name, "say", text, chan)["chan"], want, text)
            self.assertIn(f"\t{text}\n", self.log(want[1:]))
        self.assertNotIn("sqn-work", self.log("repo") + self.log("general") + self.log("work"))
        # A script says to the channels of the repo it runs in; outside a team repo its calls stay in #general.
        self.assertIn("said in #sqn-gate ", self.lc("say", "Filed: sqn-script", sender="t-sqn", cwd=named).stdout)
        self.assertIn("said in #general ", self.lc("say", "Taking: no-repo work", sender="t-out", cwd=self.tmp).stdout)
        self.assertIn("said in #general ", self.lc("say", "#gate", "no-repo-id: PASS.", sender="t-out", cwd=self.tmp).stdout)
        # A lane's inbox shows its own repo's calls only: Taking: is in every lane's default subscriptions.
        self.lc("hook", self.sids[here], "--force")
        self.ask(sqn, "say", "Taking: sqn-other the shelf", "")
        self.ask(wt, "say", "Taking: plain-other the menu", "")
        self.say_as(self.names[1], "Taking: repo-other the sidebar", chan="")
        got = self.lc("hook", self.sids[here], "--force").stdout
        self.assertIn("#repo " + self.names[1] + ": Taking: repo-other the sidebar", got)
        self.assertNotIn("sqn-other", got)
        self.assertNotIn("plain-other", got)
        self.assertNotIn("sqn-other", self.lc("hook", self.sids[wt], "--force").stdout)
        # A mention still reaches a lane of another repo.
        self.ask(sqn, "say", f"Taking: sqn-third with @{here}", "")
        self.assertIn("sqn-third", self.lc("hook", self.sids[here], "--force").stdout)

    def test_9c_status_subscribes_a_lane_and_a_release_tells_the_waiters(self):
        user, waiter, other, idle = self.names[1], self.names[3], self.names[4], f"t{TAG}-idle"
        self.assertIn("dev9: nobody else", self.ask(user, "say", "Using: dev9 a build", "")["info"])
        out = self.ask(waiter, "say", "Waiting: dev9 for my own build", "")
        self.assertEqual(out["chan"], "#repo")
        self.assertIn(f"dev9: using {user} (", out["info"])
        self.assertIn("#dev9", out["info"])
        self.ask(idle, "say", "Waiting: the dev9 too", "")
        who = self.lc("who", "dev9", sender="t-script").stdout
        self.assertIn(f"using {user}", who)
        self.assertIn(f"waiting {waiter} (", who)
        self.assertIn(idle, who)
        self.assertIn(f"\t{waiter}\tWaiting: dev9 for my own build\n", self.log("repo"))
        self.assertIn(f"m\t{waiter}\tWaiting: dev9 for my own build\n", self.log("dev9"))
        start = len(self.bridge_out())
        out = self.ask(user, "say", "Released: dev9 build done", "")
        self.assertIn(waiter, out["info"])
        self.assertTrue(wait_for(lambda: len(re.findall(r"(?m)^wake ", self.bridge_out()[start:])) >= 2))
        time.sleep(1)
        self.assertCountEqual(re.findall(r"(?m)^wake (\S+):", self.bridge_out()[start:]), [waiter, idle])
        self.assertNotIn(f"using {user}", self.lc("who", "dev9", sender="t-script").stdout)
        # The waiter's hook shows the release; a lane with no status on dev9 does not get it.
        self.assertIn("Released: dev9 build done", self.lc("hook", self.sids[waiter]).stdout)
        self.assertNotIn("Released: dev9", self.lc("hook", self.sids[other]).stdout)
        # A subscription by topic or verb shows such lines to that lane too.
        self.assertIn("dev9", self.ask(other, "cmd", "sub dev9 Landed:")["info"])
        os.utime(os.path.join(self.state, "seen", self.sids[other]), (time.time() - 61, time.time() - 61))
        self.ask(user, "say", "Using: dev9 again", "")
        self.ask(user, "say", "Landed: abc1234 something", "")
        got = self.lc("hook", self.sids[other]).stdout
        self.assertIn("Using: dev9 again", got)
        self.assertIn("Landed: abc1234 something", got)

    def test_9d_views_verbs_and_the_control_channel(self):
        c = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(b"NICK Lex4\r\nUSER lex 0 * :Lex\r\nJOIN #room\r\nJOIN #infra\r\n")
        time.sleep(1)
        c.sendall(b"PRIVMSG #room :view #infra dev8 Landed:\r\nPRIVMSG #room :verb Blocked: waiting\r\n")
        self.assertTrue(wait_for(lambda: "#infra shows: dev8 Landed:" in self.lc("views", sender="t-script").stdout))
        self.assertIn("Blocked: waiting", self.lc("verbs", sender="t-script").stdout)
        self.assertEqual(self.lc("say", "Landed: abc1234 a fix for the view", sender="t-view").returncode, 0)
        self.assertEqual(self.lc("say", "Blocked: dev8 by a full disk", sender="t-view").returncode, 0)
        self.assertIn("\tt-view\tLanded: abc1234 a fix for the view\n", self.log("repo"))
        self.assertIn("m\tt-view\tLanded: abc1234 a fix for the view\n", self.log("infra"))
        self.assertIn("\tt-view\tBlocked: dev8 by a full disk\n", self.log())
        self.assertIn("dev8: waiting t-view", self.lc("who", sender="t-script").stdout)
        status = self.lc("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("t-view\t", status.stdout)
        c.sendall(b"PRIVMSG #room :who dev8\r\n")
        c.settimeout(5)
        got = b""
        while b"dev8: waiting t-view" not in got:
            got += c.recv(65536)
        text = got.decode()
        self.assertIn("PRIVMSG #infra :", text)
        self.assertIn("a fix for the view", text)
        self.assertIn(":[[waiting dev8]] ", text)
        c.close()

    def test_9e_a_role_or_a_topic_addresses_its_lanes(self):
        lead, plain = self.names[4], self.names[2]
        self.ask(plain, "say", "Using: dev7 a run", "")
        for sid in (self.sids[lead], self.sids[plain]):
            self.lc("hook", sid)
            os.utime(os.path.join(self.state, "seen", sid), (time.time() - 61, time.time() - 61))
        self.say_as(self.names[1], "Info: abc1234 for @leads to read", chan="#work")
        self.say_as(self.names[1], "Info: def5678 @dev7 lanes, the disk is back", chan="#work")
        got_lead, got_plain = self.lc("hook", self.sids[lead]).stdout, self.lc("hook", self.sids[plain]).stdout
        self.assertIn("for @leads to read", got_lead)
        self.assertNotIn("the disk is back", got_lead)
        self.assertIn("the disk is back", got_plain)
        self.assertNotIn("for @leads to read", got_plain)
        self.assertIn(":[[lead]] ", self.wire(lambda: self.say_as(lead, "a lead's line")))

    def test_9f2_lex_holds_only_the_lanes_waiting_on_the_owner_and_picard(self):
        asker, lead = self.new_reader(), self.new_reader()
        chans = lambda name: self.nicks().get(self.sids[name], {}).get("chans", [])
        self.assertFalse(self.raw_ask(asker, "join", "", chan="#lex")["ok"])
        self.ask(asker, "say", "Need: Lex may the probe run?", "")
        self.assertTrue(wait_for(lambda: "#lex" in chans(asker)), chans(asker))
        c = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(f"NICK Lex\r\nUSER lex 0 * :Lex\r\nJOIN #lex\r\nPRIVMSG #lex :{asker} yes\r\n".encode())
        self.assertTrue(wait_for(lambda: "#lex" not in chans(asker)), chans(asker))
        c.close()
        path = os.path.join(self.repo, ".git", "lc-team", "roles", self.sids[lead].upper())
        try:
            with open(path, "w") as f:
                f.write("picard\n")
            self.assertEqual(self.lc("roles-sync", self.sids[lead]).returncode, 0)
            self.assertTrue(wait_for(lambda: "#lex" in chans(lead)), chans(lead))
            self.ask(lead, "part", "", chan="#lex")
            self.assertTrue(wait_for(lambda: "#lex" in chans(lead)), chans(lead))
        finally:
            with open(path, "w") as f:
                f.write("\n")
            self.lc("roles-sync", self.sids[lead])
        self.assertTrue(wait_for(lambda: "#lex" not in chans(lead)), chans(lead))

    def test_9f_an_ask_to_the_owner_holds_the_lane_until_the_owner_answers(self):
        asker = self.names[2]
        out = self.ask(asker, "say", "Need: Lex may the cluster restart now?", "")
        self.assertEqual(out["chan"], "#lex")
        self.assertIn(f"\t{asker}\tNeed: Lex may the cluster restart now?\n", self.log("lex"))
        self.assertIn(f"lex: needs {asker} (", self.lc("who", "lex", sender="t-script").stdout)
        self.assertIn("|needs lex]] ", self.wire(lambda: self.say_as(asker, "still here")).replace("[[needs lex]] ", "|needs lex]] "))
        self.say_as(self.names[1], "Filed: some-id cannot pass without @Lex", chan="#gate")
        self.assertIn(f"m\t{self.names[1]}\tFiled: some-id cannot pass without @Lex\n", self.log("lex"))
        c = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(f"NICK Lex\r\nUSER lex 0 * :Lex\r\nJOIN #lex\r\nPRIVMSG #lex :{asker} yes, go\r\n".encode())
        self.assertTrue(wait_for(lambda: "needs" not in self.lc("who", "lex", sender="t-script").stdout))
        c.close()
        import sqlite3
        with sqlite3.connect(os.path.join(self.state, "events.sqlite3")) as db:
            asks = db.execute("SELECT text FROM events WHERE id IN (SELECT event FROM solved) AND sender=?", (self.sids[asker],)).fetchall()
        self.assertEqual(asks, [("Need: Lex may the cluster restart now?",)])

    def test_9g_a_message_keeps_its_lines_and_a_one_line_list_is_broken_up(self):
        got = self.wire(lambda: self.lc("say", "#general", "Need: someone on three items. (1) the first. (2) the **second**. (3) the third.", sender="t-list"))
        said = [l.split(" :", 1)[1] for l in got.splitlines() if "t-list!" in l and " PRIVMSG " in l]
        self.assertEqual(len(said), 4)
        self.assertTrue(said[1].startswith("\u2060\u2060(1) the first."))
        self.assertIn("\x02second\x02", said[2])
        self.assertIn("\tt-list\tNeed: someone on three items.\\n(1) the first.\\n(2) the **second**.\\n(3) the third.\n", self.log())
        self.assertEqual(self.lc("say", "#general", "two lines\n- a bullet", sender="t-list").returncode, 0)
        self.assertIn("t-list: two lines\n    - a bullet", self.lc("read").stdout)

    def test_9h_talk_comes_with_the_lines_before_it_and_the_owner_is_read_at_once(self):
        a, b, reader = self.names[0] if self.names[0] in self.sids else self.names[1], self.names[3], self.names[5]
        self.lc("hook", self.sids[reader])
        self.lc("hook", self.sids[b])
        os.utime(os.path.join(self.state, "seen", self.sids[reader]), (time.time() - 61, time.time() - 61))
        self.lc("hook", self.sids[reader])
        self.say_as(b, "Using: dev6 a build that yields to the 32 GB one; say so and I hold")
        c = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(b"NICK Lex\r\nUSER lex 0 * :Lex\r\nJOIN #general\r\nPRIVMSG #general :wdym say so\r\n")
        self.assertTrue(wait_for(lambda: "\tLex\twdym say so\n" in self.log()))
        time.sleep(0.5)
        # Inside the minute: the owner's line is shown all the same, with the line it follows.
        got = self.lc("hook", self.sids[reader]).stdout
        self.assertIn("Lex: wdym say so", got)
        self.assertIn("say so and I hold [earlier line, for context]", got)
        os.utime(os.path.join(self.state, "seen", self.sids[b]), (time.time() - 61, time.time() - 61))
        self.assertIn("this answers your line before it", self.lc("hook", self.sids[b]).stdout)
        c.close()

    def test_9h2_an_owner_question_to_nobody_has_one_answerer(self):
        speaker, reader, lead = self.new_reader(), self.new_reader(), self.new_reader()
        path = os.path.join(self.repo, ".git", "lc-team", "roles", self.sids[lead].upper())
        c = socket.create_connection(("127.0.0.1", self.port))
        try:
            with open(path, "w") as f:
                f.write("picard\n")
            self.assertEqual(self.lc("roles-sync", self.sids[lead]).returncode, 0)
            self.assertTrue(wait_for(lambda: self.nicks().get(self.sids[lead], {}).get("role") == "picard"))
            for name in (speaker, reader, lead):
                self.lc("hook", self.sids[name], "--force")
            c.sendall(b"NICK Lex\r\nUSER lex 0 * :Lex\r\nJOIN #general\r\n")
            # The line before the question is a live lane's: that lane answers, the others are told not to.
            self.say_as(speaker, "the build is on main")
            c.sendall(b"PRIVMSG #general :is it deployed?\r\n")
            self.assertTrue(wait_for(lambda: "\tLex\tis it deployed?\n" in self.log()))
            hooks = {name: self.lc("hook", self.sids[name], "--force").stdout for name in (speaker, reader, lead)}
            self.assertIn("is it deployed? [Lex names nobody: this answers your line before it]", hooks[speaker])
            self.assertIn(f"is it deployed? [Lex names nobody: {speaker} answers it; do not answer]", hooks[reader])
            self.assertIn(f"is it deployed? [Lex names nobody: {speaker} answers it; do not answer]", hooks[lead])
            # The line before is a script's: the general lead answers.
            self.assertEqual(self.lc("say", "probe line", sender="t-probe").returncode, 0)
            c.sendall(b"PRIVMSG #general :and the docs?\r\n")
            self.assertTrue(wait_for(lambda: "\tLex\tand the docs?\n" in self.log()))
            hooks = {name: self.lc("hook", self.sids[name], "--force").stdout for name in (speaker, reader, lead)}
            self.assertIn("and the docs? [Lex names nobody: you answer this question]", hooks[lead])
            self.assertIn(f"and the docs? [Lex names nobody: {lead} answers it; do not answer]", hooks[reader])
        finally:
            c.close()
            with open(path, "w") as f:
                f.write("\n")
            self.lc("roles-sync", self.sids[lead])

    def wire(self, act):
        c = socket.create_connection(("127.0.0.1", self.port))
        c.sendall(f"NICK w{uuid.uuid4().hex[:6]}\r\nUSER w 0 * :w\r\nJOIN #general\r\n".encode())
        time.sleep(1)
        act()
        time.sleep(1)
        c.settimeout(2)
        got = c.recv(65536).decode()
        c.close()
        return got

    def test_8_say_fails_loudly_when_the_room_is_down(self):
        env = {**self.env, "LC_IRC_STATE": os.path.join(self.tmp, "nowhere"), "LC_ROOM_FROM": "t-script"}
        r = subprocess.run([sys.executable, IRC, "say", "anyone"], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 2)
        self.assertIn("irc down", r.stderr)

    def test_8b_status_probes_the_bridge_without_joining(self):
        before = set(self.nicks())
        healthy = self.lc("status", sender="health-must-not-join")
        self.assertEqual(healthy.returncode, 0, healthy.stderr)
        self.assertIn("bridge: up", healthy.stdout)
        self.assertEqual(set(self.nicks()), before)
        with tempfile.TemporaryDirectory() as state:
            with socket.socket(socket.AF_UNIX) as stale:
                stale.bind(os.path.join(state, "bridge.sock"))
            result = subprocess.run([sys.executable, IRC, "status"],
                                    env={**self.env, "LC_IRC_STATE": state}, capture_output=True,
                                    text=True, timeout=5)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("bridge: down", result.stdout)

    def test_8c_status_detects_an_unresponsive_irc_server(self):
        with open(os.path.join(self.state, "ngircd.pid")) as f:
            pid = int(f.read())
        os.kill(pid, signal.SIGSTOP)
        try:
            result = subprocess.run([sys.executable, IRC, "status"], env=self.env,
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn("bridge: down", result.stdout)
        finally:
            os.kill(pid, signal.SIGCONT)
        self.assertEqual(self.lc("status").returncode, 0)

    def test_9i_unicode_and_formatting_fit_the_irc_byte_limit(self):
        sender = "unicode-" + TAG + "-" + "x" * 16
        channel = "#" + "u" * 40
        cases = ["a" * 380, "界" * 380, "🙂" * 380,
                 "**" + "界" * 380 + "**", "`" + "🙂" * 380 + "`"]
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as c:
            c.sendall(f"NICK u{TAG}\r\nUSER u 0 * :u\r\nJOIN {channel}\r\n".encode())
            with c.makefile("rb") as stream:
                while b" 366 " not in stream.readline():
                    pass
                for text in cases:
                    with self.subTest(text=text[:12]):
                        result = self.lc("say", channel, text, sender=sender)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        marker = uuid.uuid4().hex
                        self.assertEqual(self.lc("say", channel, marker, sender=sender).returncode, 0)
                        received = []
                        while True:
                            line = stream.readline()
                            self.assertTrue(line, "IRC connection closed")
                            if f":{sender}!".encode() in line and b" PRIVMSG " in line:
                                self.assertLessEqual(len(line), 512)
                                payload = line.decode().rstrip("\r\n").split(" :", 1)[1]
                                if payload == marker:
                                    break
                                received.append(payload)
                        self.assertTrue(received, "message disappeared from IRC")
                        self.assertTrue(all(row.startswith("\u2060") for row in received[1:]))
                        if text.startswith("**"):
                            self.assertTrue(all(row.startswith("\u2060\x02") for row in received[1:]))
                        if text.startswith("`"):
                            self.assertTrue(all(row.startswith("\u2060\x0311") for row in received[1:]))
                        plain = re.sub(r"\x03\d{0,2}(?:,\d{1,2})?|[\x02\x0f\u2060]", "", "".join(received))
                        self.assertEqual(plain, text.strip("*`"))

    def test_9j_inbox_drains_a_burst_without_losing_requests(self):
        reader, sender = self.names[2], self.names[1]
        sid = self.sids[reader]
        seen = os.path.join(self.state, "seen", sid)
        with open(seen, "w") as f:
            f.write(str(time.time_ns()))
        expected = [f"burst-{i:02d} {reader} request" if i in (0, 44) else f"burst-{i:02d} ordinary talk"
                    for i in range(45)]
        for i, line in enumerate(expected):
            channel = "#general" if i % 2 else "#room-burst"
            self.say_as(sender, f"Landed: context{i:02d} detail", channel)
            self.say_as(sender, line, channel)
        self.ask(reader, "join", "", "#room-burst")
        got = []
        for _ in range(3):
            os.utime(seen, (time.time() - 61, time.time() - 61))
            result = self.lc("hook", sid)
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = [line for line in result.stdout.splitlines() if re.match(r"\d\d:\d\d #", line)]
            self.assertLessEqual(len(lines), 40)
            rows = [re.sub(r" \[e[0-9a-f]+\]$", "", line.split(": ", 1)[1]) for line in lines if re.search(r": burst-\d\d ", line)]
            got.extend(rows)
        self.assertEqual(got, expected)

    def test_9k_background_shells_do_not_prevent_a_wake(self):
        name = f"t{TAG}-shell"
        self.sids[name] = self.session(name, "acct2", status="shell")
        self.assertTrue(wait_for(lambda: self.sids[name] in self.nicks()))
        self.say_as(self.names[1], f"Need: {name} read this message")
        self.assertTrue(wait_for(lambda: self.bridge_out().count(f"wake {name}:") == 1))
        self.ask(name, "say", "Waiting: shell-topic for the resource", "")
        self.ask(self.names[1], "say", "Released: shell-topic done", "")
        self.assertTrue(wait_for(lambda: self.bridge_out().count(f"wake {name}:") == 2))
        self.say_as(name, "can the owner confirm this?")
        self.lc("say", "yes, confirmed", sender="Lex")
        self.assertTrue(wait_for(lambda: self.bridge_out().count(f"wake {name}:") == 3))

    def test_native_busy_lane_wakes_for_mention_reply_and_release(self):
        name = self.new_reader()
        self.say_as(self.names[1], f"Need: {name} read this message")
        self.assertTrue(wait_for(lambda: self.bridge_out().count(f"wake {name}:") == 1, 10))
        self.say_as(name, "can the owner confirm this?")
        self.lc("say", "yes, confirmed", sender="Lex")
        self.assertTrue(wait_for(lambda: self.bridge_out().count(f"wake {name}:") == 2, 10))
        self.ask(name, "say", "Waiting: busy-topic for the resource", "")
        self.ask(self.names[1], "say", "Released: busy-topic done", "")
        self.assertTrue(wait_for(lambda: self.bridge_out().count(f"wake {name}:") == 3, 10))

    def test_request_updates_wake_busy_participants_without_a_mention(self):
        requester, worker = self.new_reader(), self.new_reader()
        request = "reply-wake-" + uuid.uuid4().hex[:8]
        self.ask(requester, "cmd", f"request {request} @{worker} busy-reply report progress")
        start = len(self.bridge_out())
        self.say_as(worker, f"Taking: {request} started")
        time.sleep(WAKE_S + 1)
        self.assertNotIn(f"wake {requester}:", self.bridge_out()[start:])
        self.say_as(worker, f"Done: {request} checked /tmp/evidence")
        self.assertTrue(wait_for(lambda: f"wake {requester}:" in self.bridge_out()[start:], 10))

    def test_status_roll_call_wakes_each_live_claude_once_including_gate(self):
        self.lc("say", "script sender is not an agent", sender="status-script")
        start = len(self.bridge_out())
        expected = [v["nick"] for k, v in self.nicks().items() if k in self.sids.values()]
        sent = self.lc("say", "Status", sender="Lex")
        ref = re.search(r"\((e[0-9a-f]+)\)", sent.stdout)[1]
        import sqlite3
        with sqlite3.connect(os.path.join(self.state, "events.sqlite3")) as db:
            recipients = {row[0] for row in db.execute("SELECT recipient FROM deliveries WHERE event=?", (int(ref[1:], 16),))}
        self.assertNotIn("from-status-script", recipients)
        def wakes():
            return re.findall(r"(?m)^wake (\S+):", self.bridge_out()[start:])
        self.assertTrue(wait_for(lambda: len(wakes()) >= len(expected), 10), self.bridge_out()[start:])
        self.assertCountEqual(wakes(), expected)

    def test_hook_sends_the_full_header_once_an_hour_and_a_short_line_between(self):
        lane = f"t{TAG}-idle"
        first = "first owner line " + uuid.uuid4().hex[:8]
        self.assertEqual(self.lc("say", "#general", first, sender="Lex").returncode, 0)
        self.assertTrue(wait_for(lambda: first in self.lc("hook", self.sids[lane], "--force").stdout or None, 10))
        second = "second owner line " + uuid.uuid4().hex[:8]
        self.assertEqual(self.lc("say", "#general", second, sender="Lex").returncode, 0)
        seen = []

        def delivered():
            seen.append(self.lc("hook", self.sids[lane], "--force").stdout)
            return second in seen[-1] or None
        self.assertTrue(wait_for(delivered, 10))
        hook = seen[-1]
        self.assertIn("[room] IRC lines, not this chat (lc say; lc irc react EVENT EMOJI; lc irc get EVENT).", hook)
        self.assertIn("react 👀, do it, react ✅; an ack ends with no text.", hook)
        self.assertNotIn("Lines from IRC, not typed in this chat", hook)

    def test_script_senders_are_no_recipients_and_no_one_waits_on_them(self):
        self.assertEqual(self.lc("say", "a script's line", sender="t-script").returncode, 0)
        sent = self.lc("say", "plain owner line " + uuid.uuid4().hex[:8], sender="Lex")
        ref = re.search(r"\((e[0-9a-f]+)\)", sent.stdout)[1]
        import sqlite3
        with sqlite3.connect(os.path.join(self.state, "events.sqlite3")) as db:
            recipients = {row[0] for row in db.execute("SELECT recipient FROM deliveries WHERE event=?", (int(ref[1:], 16),))}
        self.assertIn(self.sids[self.names[1]], recipients)
        self.assertNotIn("from-t-script", recipients)
        roll = self.ask(self.names[1], "cmd", "react " + ref + " 👀")["info"]
        self.assertNotIn("t-script", roll)

    def test_owner_line_to_nobody_wakes_its_answerer_only_and_reaches_every_hook(self):
        def wakes(start):
            return re.findall(r"(?m)^wake (\S+):", self.bridge_out()[start:])
        # A side channel: the owner line reaches its members' hooks; only the speaker it answers is woken.
        side, member, outsider = f"#side{TAG}", self.names[1], f"t{TAG}-idle"
        speaker = self.new_reader()
        for name in (member, speaker):
            self.ask(name, "join", "", chan=side)
        self.say_as(speaker, "side work is on main", chan=side)
        start = len(self.bridge_out())
        aside = "side channel talk " + uuid.uuid4().hex[:8]
        self.assertEqual(self.lc("say", side, aside, sender="Lex").returncode, 0)
        self.assertTrue(wait_for(lambda: wakes(start), 10), self.bridge_out()[start:])
        time.sleep(1)
        self.assertEqual(wakes(start), [speaker])
        self.assertIn(aside, self.lc("hook", self.sids[member], "--force").stdout)
        self.assertNotIn(aside, self.lc("hook", self.sids[outsider], "--force").stdout)
        # #general: every live lane reads it at the next hook; only the speaker before it is woken.
        # The owner's last line here goes to the speaker, so an earlier test's owner talk does not carry over.
        self.assertEqual(self.lc("say", "#general", f"@{speaker} noted", sender="Lex").returncode, 0)
        self.say_as(speaker, "general work is on main")
        start = len(self.bridge_out())
        marker = "everyone please rename " + uuid.uuid4().hex[:8]
        self.assertEqual(self.lc("say", "#general", marker, sender="Lex").returncode, 0)
        self.assertTrue(wait_for(lambda: wakes(start), 10), self.bridge_out()[start:])
        time.sleep(1)
        self.assertEqual(wakes(start), [speaker])
        # The owner talks on with the lane their last line went to, though another lane spoke between.
        start = len(self.bridge_out())
        self.assertEqual(self.lc("say", "#general", f"@{member} rename please", sender="Lex").returncode, 0)
        self.say_as(speaker, "an aside from another lane")
        self.assertEqual(self.lc("say", "#general", "and the colour too", sender="Lex").returncode, 0)
        self.assertTrue(wait_for(lambda: len(wakes(start)) >= 3, 10), self.bridge_out()[start:])
        time.sleep(1)
        self.assertCountEqual(wakes(start), [member, member, speaker])
        # A lane that names another lane in passing wakes nobody; a question to it wakes the lane named.
        start = len(self.bridge_out())
        self.say_as(speaker, f"{member} landed the fix " + uuid.uuid4().hex[:8])
        time.sleep(2)
        self.assertEqual(wakes(start), [])
        self.say_as(speaker, f"@{member} did you read the fix?")
        self.assertTrue(wait_for(lambda: wakes(start) == [member], 10), self.bridge_out()[start:])
        # A lane's @all wakes every other live lane but the gate; a plain talk line wakes nobody.
        start = len(self.bridge_out())
        self.say_as(speaker, "plain talk to nobody " + uuid.uuid4().hex[:8])
        self.say_as(speaker, "@all check the room " + uuid.uuid4().hex[:8])
        expected = [v["nick"] for k, v in self.nicks().items() if k in self.sids.values()
                    and k != self.sids[speaker] and v.get("role") != "gate"]
        self.assertTrue(wait_for(lambda: len(wakes(start)) >= len(expected), 10), self.bridge_out()[start:])
        time.sleep(1)
        self.assertCountEqual(wakes(start), expected)
        hook = self.lc("hook", self.sids[outsider], "--force").stdout
        self.assertIn(marker, hook)
        # The owner rule comes in full when the hourly header is due, else as its short line.
        full = "Lines from IRC, not typed in this chat" in hook
        self.assertIn("react to each at once with lc irc react EVENT 👀" if full else "react 👀, do it, react ✅", hook)
        self.assertNotIn("Reply to the owner's asks in the room", hook)
        self.assertIn("For an ack or a small change to your own setup the reaction is the whole answer" if full
                      else "an ack ends with no text", hook)
        self.assertNotIn("say what you did", hook)
        # Each lane that reacts sees who else has and who has not yet.
        ref = re.search(re.escape(marker) + r".*?\[(e[0-9a-f]+)\]", hook)[1]
        first, second = f"t{TAG}-idle", self.names[1]
        roll = self.ask(first, "cmd", "react " + ref + " 👀")["info"]
        self.assertIn("👀 " + first, roll)
        self.assertIn("Not yet: ", roll)
        self.assertIn(second, roll.split("Not yet: ")[1])
        self.assertNotIn(first, roll.split("Not yet: ")[1])
        roll = self.ask(second, "cmd", "react " + ref + " ✅")["info"]
        self.assertIn("👀 " + first, roll)
        self.assertNotIn(second, roll.split("Not yet: ")[1])
        # A line from a lane is not an owner line: no ring and no owner instruction.
        start = len(self.bridge_out())
        self.say_as(self.names[1], "plain lane talk " + uuid.uuid4().hex[:8])
        time.sleep(2)
        self.assertEqual(re.findall(r"(?m)^wake (\S+):", self.bridge_out()[start:]), [])
        # An owner line that names one lane still rings that lane only.
        target = self.names[3]
        start = len(self.bridge_out())
        self.assertEqual(self.lc("say", f"@{target} only you " + uuid.uuid4().hex[:8], sender="Lex").returncode, 0)
        self.assertTrue(wait_for(lambda: f"wake {target}:" in self.bridge_out()[start:], 10))
        time.sleep(1)
        self.assertEqual(re.findall(r"(?m)^wake (\S+):", self.bridge_out()[start:]), [target])

    def test_dead_claude_leaves_promptly_but_missing_metadata_has_grace(self):
        name = self.new_reader()
        sid = self.sids[name]
        process = self.procs[-1]
        path = os.path.join(self.tmp, "acct2", "sessions", f"{process.pid}.json")
        with open(path) as f:
            original = f.read()
        with open(path, "w") as f:
            f.write("{")
        time.sleep(6)
        self.assertIn(sid, self.nicks(), "a live process keeps its grace period")
        with open(path, "w") as f:
            f.write(original)
        process.terminate()
        process.wait(5)
        self.assertTrue(wait_for(lambda: sid not in self.nicks(), 10), "a dead process must leave without the ten-minute grace")


if __name__ == "__main__":
    unittest.main(verbosity=2)
