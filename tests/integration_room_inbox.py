#!/usr/bin/env python3
"""Room queue: room.sh, the room-inbox.sh hook, wire_hook and lc doctor, run for real.

python3 tests/integration_room_inbox.py

A temp HOME and LEX_CLAUDE_ROOM_DIR hold every state file; the live state dir is
never touched. Processes are real: bash, python, jq, sleep, git. The cases that
paste use a real cmux workspace running `cat`, created unfocused and closed by its
recorded ref. Its screen shows the text of a file, laid out like Claude Code's: the
default is the real capture tests/screens/claude-empty-box.txt (an idle lane's empty
input box, read with `cmux read-screen`), and the screen cases swap other text in.
An unreadable surface is the real cmux given a surface that does not exist.
Without a running cmux those cases are skipped and reported as not run.
No model requests are made.

Screens: claude-empty-box.txt is a real capture (the box, the status line and the
`-- INSERT --` footer of a gate lane). claude-footer-tasks.txt has the real structure
of the footer lines below a box with background tasks, its task text rewritten. Every
other screen is built from those two in this file and is synthetic: typed text, a
greyed suggestion, a permission dialog, a menu, vim NORMAL and VISUAL.
"""

import datetime
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCREENS = ROOT / "tests" / "screens"
ROOM = ROOT / "room.sh"
HOOK = ROOT / "room-inbox.sh"
LC = ROOT / "bin" / "lex-claude"

SID = "AAAAAAAA-1111-2222-3333-444444444444"
PRED = "BBBBBBBB-1111-2222-3333-444444444444"
SUCC = "CCCCCCCC-1111-2222-3333-444444444444"


def cmux(*args):
    out = subprocess.run(["cmux", "--json", *args], text=True, capture_output=True, timeout=20)
    if out.returncode:
        raise RuntimeError(out.stderr)
    return json.loads(out.stdout)


def cmux_up():
    try:
        return subprocess.run(["cmux", "ping"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def wait_for(check, timeout=15.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(step)
    return check()


def iso(ms):
    t = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


RULE = "\u2500"
GLYPH = "\u276f\u00a0"  # the prompt glyph and the no-break space Claude Code prints after it


def capture():
    return (SCREENS / "claude-empty-box.txt").read_text()


def screen(box=GLYPH, tasks=False, above=("", "  \u23fa Done. Waiting for your next instruction."), vim="-- INSERT --"):
    """The real capture with its box line or vim marker replaced, and with the footer lines of a lane
    running background tasks below the box when tasks is set (synthetic variants)."""
    rule, _, _, status, mode = capture().splitlines()
    lines = [*above, rule, box, rule, status]
    if tasks:
        _, mode, *rest = (SCREENS / "claude-footer-tasks.txt").read_text().splitlines()
    else:
        rest = []
    lines.append(mode.replace("-- INSERT -- ", vim + " " if vim else ""))
    return "\n".join(lines + rest) + "\n"


def narrow(text, width=40):
    """The same screen with every rule cut to width, for a terminal narrower than the capture."""
    return "\n".join(RULE * width if set(l) == {RULE} else l for l in text.split("\n"))


SCREEN_SCRIPT = """
import os, shutil, subprocess, sys, time
scr, sink = sys.argv[1:3]
open(sink + ".surface-id", "w").write(os.environ["CMUX_SURFACE_ID"])
os.system("stty -echo")
subprocess.Popen(["cat"], stdin=open("/dev/tty"), stdout=open(sink, "ab"))
last = None
while True:
    try:
        text = open(scr).read()
    except OSError:
        text = None
    if text is not None and text != last:
        last = text
        rows = shutil.get_terminal_size().lines
        lines = text.rstrip("\\n").split("\\n")
        sys.stdout.write("\\033[2J\\033[H" + "\\n" * max(0, rows - len(lines)) + "\\n".join(lines))
        sys.stdout.flush()
    time.sleep(0.1)
"""


class Sink:
    """A real cmux terminal: `cat >> file` takes everything pasted into it, and its screen shows the
    text of a second file, at the bottom like Claude Code's. show() swaps that text."""

    def __init__(self, directory):
        self.file = Path(directory) / "sink.txt"
        self.file.write_text("")
        self.screen = Path(directory) / "screen.txt"
        self.screen.write_text(narrow(capture()))
        script = Path(directory) / "screen.py"
        script.write_text(SCREEN_SCRIPT)
        made = cmux("workspace", "create", "--name", "room-inbox-test",
                    "--command", f"python3 {script} {self.screen} {self.file}", "--focus", "false")
        self.workspace, self.surface = made["workspace_ref"], made["surface_ref"]
        self.pid = wait_for(self._cat_pid, timeout=30)
        if not self.pid:
            self.close()
            raise RuntimeError("the sink's cat process never showed in cmux top")
        if not wait_for(lambda: self.read().strip().endswith(narrow(capture()).strip().splitlines()[-1].strip()), 20):
            self.close()
            raise RuntimeError("the sink's screen never showed its text")

    def read(self):
        out = subprocess.run(["cmux", "read-screen", "--surface", self.surface, "--lines", "40"],
                             text=True, capture_output=True, timeout=20)
        return out.stdout

    def show(self, text):
        """Put text on the sink's screen, rules cut to fit, and wait until cmux reads it back."""
        text = narrow(text)
        self.screen.write_text(text)
        last = text.rstrip("\n").splitlines()[-1].strip()
        if not wait_for(lambda: self.read().strip().endswith(last), 20):
            raise RuntimeError("the sink's screen did not change")

    def _cat_pid(self):
        top = cmux("top", "--all", "--processes")
        found = []

        def walk(node):
            if isinstance(node, dict):
                if node.get("ref") == self.surface:
                    for process in node.get("processes", []):
                        collect(process)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        def collect(process):
            if process.get("kind") == "process" and process.get("name") == "cat":
                found.append(process["pid"])
            for child in process.get("children", []):
                collect(child)

        walk(top)
        return found[0] if found else None

    def text(self):
        return self.file.read_text()

    def clear(self):
        self.file.write_text("")

    def close(self):
        subprocess.run(["cmux", "workspace", "close", "--force", self.workspace],
                       capture_output=True, env={**os.environ, "CMUX_QUIET": "1"})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.room = self.home / "room"
        self.room.mkdir()
        (self.room / ".legacy").touch()
        self.inbox = self.room / "inbox"
        self.state = self.home / ".claude/lex-claude/state"
        for account in (".claude", ".claude-alt"):
            (self.home / account / "sessions").mkdir(parents=True)
            (self.home / account / "projects/-p").mkdir(parents=True)
        self.env = {**os.environ, "HOME": str(self.home), "LEX_CLAUDE_ROOM_DIR": str(self.room)}
        for key in ("LEX_CLAUDE_DISABLE", "LEX_CLAUDE_LINEAGE_DIR", "ROOM_STALL_S", "CMUX_SURFACE_ID", "CMUX_CLAUDE_HEADLESS", "CMUX_CLAUDE_HOOKS_DISABLED"):
            self.env.pop(key, None)
        self.sleepers = []
        self.addCleanup(self.cleanup)
        self.counter = 0

    def cleanup(self):
        for lock in self.inbox.glob("*/.waiter/pid") if self.inbox.exists() else []:
            try:
                os.kill(int(lock.read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        for proc in self.sleepers:
            proc.kill()
            proc.wait()
        self.tmp.cleanup()

    # --- fixtures -----------------------------------------------------------------

    def sleeper(self):
        proc = subprocess.Popen(["sleep", "600"], start_new_session=True)
        self.sleepers.append(proc)
        return proc.pid

    def session(self, sid, pid=None, status="busy", kind="interactive", account=".claude", cwd=None, name="lane-a"):
        pid = pid or self.sleeper()
        data = {"pid": pid, "sessionId": sid, "cwd": str(cwd or self.home), "name": name, "kind": kind}
        if status is not None:
            data["status"] = status
        path = self.home / account / "sessions" / f"{pid}.json"
        path.write_text(json.dumps(data))
        return pid, path

    def transcript(self, sid, rows=(), account=".claude"):
        path = self.home / account / "projects/-p" / f"{sid}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return path

    def inbox_dir(self, sid):
        return self.inbox / sid.lower()

    def put(self, sid, text, name=None):
        """A queued file as room.sh writes it (name order is send order)."""
        self.counter += 1
        d = self.inbox_dir(sid)
        d.mkdir(parents=True, exist_ok=True)
        path = d / (name or f"{time.time_ns() + self.counter}-room-{self.counter}.msg")
        path.write_text(text)
        return path

    def hook(self, event, sid, extra=None, env=None, timeout=20):
        data = {"hook_event_name": event, "session_id": sid, "transcript_path": "-", **(extra or {})}
        return subprocess.run(["bash", str(HOOK)], input=json.dumps(data), text=True, capture_output=True,
                              env=env or self.env, timeout=timeout)

    def context(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"] if result.stdout.strip() else ""

    def age(self, path, seconds):
        t = time.time() - seconds
        os.utime(path, (t, t))

    def waiter_pid(self, sid):
        f = self.inbox_dir(sid) / ".waiter/pid"
        return int(f.read_text()) if f.exists() and f.read_text().strip() else None

    def log(self):
        f = self.room / "waiter.log"
        return f.read_text() if f.exists() else ""

    def queue(self, sid, surface, text, env=None):
        return subprocess.run(["bash", str(ROOM), "__queue", sid, surface], input=text, text=True,
                              capture_output=True, env=env or self.env, timeout=30)


class Hook(Base):
    def test_post_tool_use_delivers_marks_shown_then_cleans(self):
        self.session(SID)
        f = self.put(SID, "[room 1] first")
        out = self.context(self.hook("PostToolUse", SID))
        self.assertIn("first", out)
        self.assertTrue((self.inbox_dir(SID) / ".armed").exists())
        shown = self.inbox_dir(SID) / ".taken" / (f.name + ".shown")
        self.assertTrue(shown.exists())
        self.assertFalse(f.exists())
        self.assertEqual(self.hook("PostToolUse", SID).stdout, "")
        self.assertTrue(shown.exists(), "a shown file under 60 s old stays")
        self.age(shown, 120)
        self.hook("PostToolUse", SID)
        self.assertFalse(shown.exists(), "a shown file over 60 s old is deleted by a later run")

    def test_stop_with_an_empty_inbox_prints_nothing_and_starts_no_waiter(self):
        self.session(SID)
        empty = self.hook("Stop", SID)
        self.assertEqual((empty.returncode, empty.stdout), (0, ""))
        self.assertFalse((self.inbox_dir(SID) / ".waiter").exists())
        self.assertEqual(self.log(), "")

    def test_stop_with_files_prints_nothing_and_starts_the_lanes_waiter(self):
        self.session(SID, status="busy")
        f = self.put(SID, "[room 2] at turn end")
        (self.inbox_dir(SID) / ".surface").write_text("surface:1")
        result = self.hook("Stop", SID)
        self.assertEqual((result.returncode, result.stdout), (0, ""), "no decision:block, so no Stop hook error")
        pid = wait_for(lambda: self.waiter_pid(SID), 10)
        self.assertTrue(alive(pid))
        self.assertTrue(f.exists(), "the hook claims nothing: the waiter pastes it")
        self.assertFalse((self.inbox_dir(SID) / ".taken").exists())
        again = self.hook("Stop", SID)
        self.assertEqual(again.stdout, "")
        self.assertEqual(self.waiter_pid(SID), pid, "a second Stop starts no second waiter")

    def test_stop_for_a_lane_with_no_surface_starts_a_waiter_that_logs_and_exits(self):
        self.session(SID, status="idle")
        f = self.put(SID, "[room 2b] no surface")
        self.assertEqual(self.hook("Stop", SID).stdout, "")
        self.assertTrue(wait_for(lambda: "no surface" in self.log(), 10), self.log())
        self.assertTrue(wait_for(lambda: not (self.inbox_dir(SID) / ".waiter").exists(), 10))
        self.assertTrue(f.exists())
        self.assertIn("no surface", self.log())
        self.assertIn("[room 2b] no surface", self.context(self.hook("UserPromptSubmit", SID, {"prompt": "hi"})))
        self.assertFalse(f.exists())
        self.assertEqual(self.context(self.hook("UserPromptSubmit", SID, {"prompt": "hi"})), "", "delivered once")

    def test_user_prompt_submit_delivers(self):
        self.session(SID)
        self.put(SID, "[room 3] with the prompt")
        self.assertIn("with the prompt", self.context(self.hook("UserPromptSubmit", SID, {"prompt": "hi"})))

    def test_two_concurrent_hooks_deliver_one_file_once(self):
        self.session(SID)
        for round_ in range(5):
            self.put(SID, f"[room {round_}] once-{round_}")
            procs = [subprocess.Popen(["bash", str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                      env=self.env) for _ in range(8)]
            event = json.dumps({"hook_event_name": "PostToolUse", "session_id": SID})
            outs = []
            for p in procs:
                out, _ = p.communicate(event)
                outs.append(out)
            self.assertEqual(sum(f"once-{round_}" in o for o in outs), 1, outs)

    def test_agent_id_input_prints_nothing_and_claims_nothing(self):
        self.session(SID)
        f = self.put(SID, "[room 4] not for a subagent")
        result = self.hook("PostToolUse", SID, {"agent_id": "agent-1"})
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertTrue(f.exists())

    def test_headless_session_claims_nothing(self):
        self.session(SID, kind="headless")
        f = self.put(SID, "[room 5] not for claude -p")
        result = self.hook("Stop", SID)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertTrue(f.exists())
        self.assertFalse((self.inbox_dir(SID) / ".armed").exists())

    def test_unknown_session_claims_nothing(self):
        f = self.put(SID, "[room 6] no session file")
        self.assertEqual(self.hook("Stop", SID).stdout, "")
        self.assertTrue(f.exists())

    def test_batch_of_ten_per_run(self):
        self.session(SID)
        for i in range(25):
            self.put(SID, f"[room b] msg-{i:02d}")
        counts = []
        for _ in range(3):
            out = self.context(self.hook("PostToolUse", SID))
            counts.append(len(re.findall(r"msg-\d\d", out)))
        self.assertEqual(counts, [10, 10, 5])
        self.assertEqual(self.context(self.hook("PostToolUse", SID)), "")

    def test_killed_hook_file_is_requeued_after_60s_and_delivered_once(self):
        self.session(SID)
        taken = self.kill_after_claim(SID, "killed once")
        self.assertEqual(self.hook("PostToolUse", SID).stdout, "", "under 60 s the file is left to its hook")
        self.age(taken, 120)
        out = self.context(self.hook("PostToolUse", SID))
        self.assertEqual(out.count("killed once"), 1)
        self.assertEqual(self.context(self.hook("PostToolUse", SID)), "")

    def kill_after_claim(self, sid, text, event="PostToolUse"):
        """Run the hook for sid and SIGKILL its process group the moment its claim exists, before .shown."""
        d = self.inbox_dir(sid)
        taken_dir = d / ".taken"
        for _ in range(80):
            self.put(sid, text, name="0000-killed.msg")
            p = subprocess.Popen(["bash", str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                 env=self.env, start_new_session=True)
            p.stdin.write(json.dumps({"hook_event_name": event, "session_id": sid}))
            p.stdin.close()
            while p.poll() is None:
                if (taken_dir / "0000-killed.msg").exists():
                    os.killpg(p.pid, signal.SIGKILL)
                    break
            p.wait()
            p.stdout.close()
            if (taken_dir / "0000-killed.msg").exists():
                return taken_dir / "0000-killed.msg"
            for leftover in taken_dir.glob("*"):
                leftover.unlink()
        self.fail("could not kill a hook between its claim and .shown in 80 runs")

    def test_retired_session_prints_nothing_and_successor_delivers(self):
        self.session(PRED)
        self.session(SUCC)
        retired = self.state / ".succession/retirement/claude"
        retired.mkdir(parents=True)
        (retired / f"{PRED.lower()}.json").write_text(json.dumps({"ready": True, "successor": SUCC}))
        lineage = self.state / "lineage"
        lineage.mkdir(parents=True)
        (lineage / SUCC).write_text(f"2\t{PRED}\n")
        f = self.put(PRED, "[room 7] for the successor")
        (self.inbox_dir(PRED) / ".surface").write_text("surface:1")
        result = self.hook("Stop", PRED)  # the id arrives in upper case, the retirement file is lower case
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertTrue(f.exists())
        self.assertFalse((self.inbox_dir(PRED) / ".waiter").exists(), "a retired session starts no waiter")
        self.assertEqual(self.log(), "")
        self.assertEqual(self.hook("Stop", SUCC).stdout, "")
        self.assertFalse(f.exists(), "the successor's Stop moved the file")
        self.assertIn("for the successor", (next(self.inbox_dir(SUCC).glob("*.msg"))).read_text())
        self.assertTrue(wait_for(lambda: f"{SUCC[:8].lower()} no surface" in self.log(), 10), self.log())
        self.assertIn("for the successor", self.context(self.hook("UserPromptSubmit", SUCC, {"prompt": "hi"})))
        self.assertEqual(self.context(self.hook("UserPromptSubmit", SUCC, {"prompt": "hi"})), "")

    def test_successor_sweeps_a_killed_predecessor_taken_file(self):
        self.session(PRED)
        self.session(SUCC)
        lineage = self.state / "lineage"
        lineage.mkdir(parents=True)
        (lineage / SUCC).write_text(f"2\t{PRED}\n")
        taken = self.kill_after_claim(PRED, "died unshown")
        self.age(taken, 120)
        out = self.context(self.hook("PostToolUse", SUCC))
        self.assertEqual(out.count("died unshown"), 1)
        self.assertEqual(self.context(self.hook("PostToolUse", SUCC)), "")

    def test_successor_takes_pasting_files_of_a_dead_waiter_only(self):
        self.session(SUCC)
        lineage = self.state / "lineage"
        lineage.mkdir(parents=True)
        (lineage / SUCC).write_text(f"2\t{PRED}\n")
        pasting = self.inbox_dir(PRED) / ".pasting"
        pasting.mkdir(parents=True)
        (pasting / "1-room-1.msg").write_text("[room 8] mid-paste")
        lock = self.inbox_dir(PRED) / ".waiter"
        lock.mkdir()
        live = self.sleeper()
        (lock / "pid").write_text(str(live))
        (lock / "start").write_text(subprocess.run(["ps", "-o", "lstart=", "-p", str(live)], text=True,
                                                   capture_output=True).stdout.strip())
        self.assertEqual(self.hook("PostToolUse", SUCC).stdout, "", "a live waiter keeps its .pasting files")
        os.kill(live, signal.SIGKILL)
        self.sleepers[-1].wait()
        self.assertIn("mid-paste", self.context(self.hook("PostToolUse", SUCC)))

    def test_the_handoff_block_stands_alone_at_stop(self):
        """succeed.sh check and room-inbox.sh are separate Stop hooks; only succeed.sh blocks."""
        self.session(SID)
        queued = self.put(SID, "[room 9] room text")
        transcript = self.transcript(SID, [{"type": "assistant", "message": {"usage": {"input_tokens": 900000}}}])
        event = json.dumps({"hook_event_name": "Stop", "session_id": SID, "transcript_path": str(transcript)})
        env = {**self.env, "LEX_CLAUDE_HANDOFF_TOKENS": "1000"}
        succeed = subprocess.run(["bash", str(ROOT / "succeed.sh"), "check"], input=event, text=True,
                                 capture_output=True, env=env, timeout=30)
        room = subprocess.run(["bash", str(HOOK)], input=event, text=True, capture_output=True, env=env, timeout=30)
        self.assertIn("HANDOFF DUE", json.loads(succeed.stdout)["reason"], succeed.stderr)
        self.assertEqual((room.returncode, room.stdout), (0, ""))
        self.assertTrue(queued.exists(), "the file waits for the waiter")

    def test_the_successor_starts_where_the_session_was_launched(self):
        """succeed.sh launch-dir: the transcript's first cwd, not the shell's cwd."""
        repo, scratch = self.home / "repo", self.home / "scratch"
        repo.mkdir()
        scratch.mkdir()
        self.transcript(SID, [{"type": "user", "cwd": str(repo)}, {"type": "user", "cwd": str(scratch)}])
        env = {**self.env, "CLAUDE_CONFIG_DIR": str(self.home / ".claude")}

        def launch_dir(sid):
            out = subprocess.run(["bash", str(ROOT / "succeed.sh"), "launch-dir"], cwd=scratch, text=True,
                                 capture_output=True, env={**env, "CLAUDE_CODE_SESSION_ID": sid}, timeout=30)
            return out.stdout.strip()

        self.assertEqual(launch_dir(SID), str(repo))
        self.assertEqual(launch_dir("no-such-session"), os.path.realpath(scratch), "no transcript: the shell's cwd")


class Screen(unittest.TestCase):
    """The box check on full-width screens: the real capture, and variants of it (synthetic)."""

    def verdict(self, text):
        src = (ROOT / "room-lib.sh").read_text()
        code = re.search(r"python3 - <<'PY'\n(.*?)\nPY\n", src, re.S).group(1)
        done = subprocess.run(["python3", "-c", code], env={**os.environ, "SCREEN": text}, text=True,
                              capture_output=True, timeout=20)
        return done.returncode, done.stdout.strip()

    def test_the_real_capture_is_free(self):
        self.assertEqual(self.verdict(capture()), (0, ""))
        self.assertIn(GLYPH, capture(), "the capture's box line is the glyph and a no-break space")

    def test_footer_lines_below_the_box_are_ignored(self):
        self.assertEqual(self.verdict(screen(tasks=True)), (0, ""))

    def test_a_session_name_in_the_top_rule_is_free(self):
        lines = screen().split("\n")
        top = next(i for i, l in enumerate(lines) if l and set(l) == {RULE})
        lines[top] = RULE * 150 + " hopsable-40 " + RULE
        self.assertEqual(self.verdict("\n".join(lines)), (0, ""))

    def test_typed_text_and_a_greyed_suggestion_are_not_free(self):
        for box in (GLYPH + "half a sentence", GLYPH + "run the tests", "\u276f x"):
            self.assertEqual(self.verdict(screen(box=box)), (1, "text in the box"), box)

    def test_a_dialog_a_menu_and_a_multi_line_box_are_not_free(self):
        rule = RULE * 173
        dialog = capture() + "\n".join(["", rule, " Do you want to proceed?", " \u276f 1. Yes", "   2. No", "", " Esc"]) + "\n"
        framed = "\n".join([rule, " Do you want to proceed?", " \u276f 1. Yes", "   2. No", rule]) + "\n"
        menu = screen(box=GLYPH + "/") + "  /help  Show help\n"
        two = "\n".join([rule, GLYPH, GLYPH + "second line", rule]) + "\n"
        for name, text in (("dialog under an old empty box", dialog), ("dialog between rules", framed),
                           ("menu", menu), ("two-line box", two)):
            self.assertEqual(self.verdict(text)[0], 1, name)

    def test_normal_and_visual_are_not_free_and_insert_or_no_marker_are(self):
        for vim in ("-- NORMAL --", "-- VISUAL --", "-- VISUAL LINE --"):
            self.assertEqual(self.verdict(screen(vim=vim)), (1, "vim is not in insert mode"), vim)
        self.assertEqual(self.verdict(screen(vim="-- INSERT --")), (0, ""))
        self.assertEqual(self.verdict(screen(vim=None)), (0, ""))

    def test_no_box_and_a_one_rule_screen_are_not_free(self):
        self.assertEqual(self.verdict("plain shell output\n$ ")[0], 1)
        self.assertEqual(self.verdict(capture().split("\n", 2)[0] + "\n" + GLYPH + "\n")[0], 1)


class Guard(Base):
    def setUp(self):
        super().setUp()
        self.session(SID)

    def guard(self, stamps, interrupt_ms, prompt="[room 1] Broadcast from x"):
        d = self.inbox_dir(SID)
        d.mkdir(parents=True, exist_ok=True)
        (d / ".pasted").write_text("".join(f"{s}\n" for s in stamps))
        rows = [{"type": "user", "timestamp": iso(interrupt_ms),
                 "message": {"content": [{"type": "text", "text": "[Request interrupted by user for tool use]"}]}}]
        transcript = self.transcript(SID, rows)
        return self.context(self.hook("UserPromptSubmit", SID, {"prompt": prompt, "transcript_path": str(transcript)}))

    def test_fires_with_a_paste_one_second_before_the_interrupt(self):
        t = int(time.time() * 1000)
        out = self.guard([t], t + 1000)
        self.assertIn("Room guard", out)
        self.assertIn("not from the owner", out)

    def test_fires_43_ms_after_the_stamp(self):
        t = int(time.time() * 1000)
        self.assertIn("Room guard", self.guard([t], t + 43))

    def test_not_three_seconds_after(self):
        t = int(time.time() * 1000)
        self.assertEqual(self.guard([t], t + 3000), "")

    def test_not_with_the_interrupt_before_the_paste(self):
        t = int(time.time() * 1000)
        self.assertEqual(self.guard([t], t - 500), "")

    def test_not_for_a_prompt_that_is_not_a_room_message(self):
        t = int(time.time() * 1000)
        self.assertEqual(self.guard([t], t + 43, prompt="plain owner text"), "")

    def test_second_paste_inside_the_window_does_not_hide_the_first(self):
        t = int(time.time() * 1000)
        self.assertIn("Room guard", self.guard([t, t + 1000], t + 43))
        self.assertIn("Room guard", self.guard([t, t + 1000], t + 1043))

    def test_guard_text_adds_to_the_delivered_messages(self):
        t = int(time.time() * 1000)
        self.put(SID, "[room 1] queued one")
        out = self.guard([t], t + 43)
        self.assertIn("queued one", out)
        self.assertIn("Room guard", out)


@unittest.skipUnless(cmux_up(), "not run: cmux is not running")
class Cmux(Base):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.sink = Sink(cls.dir.name)

    @classmethod
    def tearDownClass(cls):
        cls.sink.close()
        cls.dir.cleanup()

    def setUp(self):
        super().setUp()
        self.sink.clear()
        self.sink.show(capture())
        self.repo = self.home / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.pid, self.sfile = self.session(SID, pid=self.sink.pid, status="idle", cwd=self.repo)

    def set_status(self, status, account=".claude"):
        data = json.loads(self.sfile.read_text())
        if status is None:
            data.pop("status", None)
        else:
            data["status"] = status
        self.sfile.write_text(json.dumps(data))

    def arm(self):
        d = self.inbox_dir(SID)
        d.mkdir(parents=True, exist_ok=True)
        (d / ".armed").touch()

    def send(self, text, env=None):
        result = subprocess.run(["bash", str(ROOM), "room", "--to", "lane-a", "--wait", "0", text], cwd=self.repo,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env or self.env,
                                timeout=180)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def queued(self):
        d = self.inbox_dir(SID)
        return sorted(d.glob("*.msg")) if d.exists() else []

    def pasted(self):
        f = self.inbox_dir(SID) / ".pasted"
        return [int(x) for x in f.read_text().split()] if f.exists() else []

    def wait_sink(self, needle, timeout=20):
        return wait_for(lambda: needle in self.sink.text(), timeout)

    # --- the status read ----------------------------------------------------------

    def test_idle_pastes(self):
        out = self.send("idle-case")
        self.assertIn("sent to lane-a", out)
        self.assertTrue(self.wait_sink("idle-case"))
        self.assertEqual(self.queued(), [])

    def test_shell_pastes_even_when_armed(self):
        self.arm()
        self.set_status("shell")
        self.send("shell-case")
        self.assertTrue(self.wait_sink("shell-case"))
        self.assertEqual(self.queued(), [])

    def test_empty_and_missing_status_paste(self):
        self.arm()
        self.set_status("")
        self.send("empty-status")
        self.assertTrue(self.wait_sink("empty-status"))
        self.set_status(None)
        self.send("missing-status")
        self.assertTrue(self.wait_sink("missing-status"))
        self.assertEqual(self.queued(), [])

    def test_busy_without_armed_pastes(self):
        self.set_status("busy")
        self.send("busy-unarmed")
        self.assertTrue(self.wait_sink("busy-unarmed"))
        self.assertEqual(self.queued(), [])

    def test_noqueue_switch_pastes_a_busy_armed_lane(self):
        self.arm()
        self.set_status("busy")
        self.room.mkdir(parents=True, exist_ok=True)
        (self.room / ".noqueue").touch()
        self.send("switch-off")
        self.assertTrue(self.wait_sink("switch-off"))
        self.assertEqual(self.queued(), [])

    def test_busy_armed_queues_and_the_waiter_pastes_when_idle(self):
        self.arm()
        self.set_status("busy")
        out = self.send("queued-case")
        self.assertIn("queued for lane-a (busy)", out)
        self.assertIn("not delivered yet", out)
        time.sleep(2.5)
        self.assertNotIn("queued-case", self.sink.text(), "a busy lane gets no paste")
        self.assertEqual(len(self.queued()), 1)
        waiter = self.waiter_pid(SID)
        self.assertTrue(alive(waiter))
        self.set_status("idle")
        self.assertTrue(self.wait_sink("queued-case"))
        time.sleep(3)
        self.assertEqual(self.log().count("pasted"), 1, self.log())
        self.assertTrue(wait_for(lambda: not alive(waiter), 15))
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.inbox_dir(SID) / ".waiter").exists())
        self.assertRegex(self.log(), r"claimed 1\n.*pasted 1\n.*inbox empty, exit")

    def test_waiter_outlives_its_sender_in_its_own_session(self):
        self.arm()
        self.set_status("busy")
        self.send("outlive")  # subprocess.run returned: the waiter holds none of the sender's pipes
        pid = wait_for(lambda: self.waiter_pid(SID), 10)
        self.assertTrue(alive(pid))
        pgid = lambda p: subprocess.run(["ps", "-o", "pgid=", "-p", str(p)], text=True, capture_output=True).stdout.strip()
        self.assertEqual(pgid(pid), str(pid), "the waiter leads its own process group, so it called setsid")
        self.assertNotEqual(pgid(pid), pgid(os.getpid()))
        lstart = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], text=True, capture_output=True).stdout.strip()
        self.assertEqual((self.inbox_dir(SID) / ".waiter/start").read_text().strip(), lstart)

    def test_five_queued_files_give_one_ordered_paste(self):
        self.arm()
        self.set_status("busy")
        for i in range(1, 6):
            self.send(f"order-{i}")
        self.assertEqual(len(self.queued()), 5)
        self.assertNotIn("claimed", self.log(), "a busy lane's waiter claims nothing")
        self.set_status("idle")
        self.assertTrue(self.wait_sink("order-5", 30))
        text = self.sink.text()
        positions = [text.index(f"order-{i}") for i in range(1, 6)]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(wait_for(lambda: "inbox empty, exit" in self.log(), 15))
        time.sleep(3)
        self.assertEqual(self.log().count("pasted"), 1, self.log())
        self.assertIn("pasted 5", self.log())
        self.assertEqual(len(re.findall(r"order-\d", text)), 5)

    def test_busy_with_a_growing_transcript_gets_no_paste_and_a_still_one_does(self):
        env = {**self.env, "ROOM_STALL_S": "5"}
        self.arm()
        self.set_status("busy")
        t = self.transcript(SID.lower(), [{"type": "user"}])  # lower case name, the session file says upper
        self.send("stall-case", env=env)
        end = time.time() + 20
        while time.time() < end:
            t.touch()
            time.sleep(2)
            self.assertNotIn("stall-case", self.sink.text(), "a lane that keeps writing is not hung")
        self.assertTrue(self.wait_sink("stall-case", 25), "a still transcript gets the paste")
        self.assertIn("still for", self.log())

    def test_waiter_finds_the_session_again_after_it_moves_to_another_account(self):
        self.arm()
        self.set_status("busy")
        self.transcript(SID)
        self.send("moved-case")
        time.sleep(1.5)
        moved = self.home / ".claude-alt/sessions" / self.sfile.name
        data = json.loads(self.sfile.read_text())
        data["status"] = "idle"
        self.sfile.unlink()
        moved.write_text(json.dumps(data))
        self.assertTrue(self.wait_sink("moved-case"))

    def test_the_stamp_is_written_before_the_paste_and_matches_the_cancel(self):
        self.send("stamp-case")
        stamps = self.pasted()
        self.assertEqual(len(stamps), 1)
        self.assertTrue(abs(stamps[0] - time.time() * 1000) < 120000)
        rows = [{"type": "user", "timestamp": iso(stamps[0] + 43),
                 "message": {"content": [{"type": "text", "text": "[Request interrupted by user for tool use]"}]}}]
        transcript = self.transcript(SID, rows)
        out = self.context(self.hook("UserPromptSubmit", SID, {"prompt": "[room x] hi", "transcript_path": str(transcript)}))
        self.assertIn("Room guard", out)

    def test_two_real_pastes_both_stay_in_the_stamps(self):
        self.send("first-paste")
        time.sleep(1)
        self.send("second-paste")
        self.assertEqual(len(self.pasted()), 2)


    # --- the screen check -----------------------------------------------------------

    def refused(self, name, screen_text, wait=2.5):
        """Queue a message for a lane whose screen is screen_text: it is queued for the waiter, which pastes
        nothing and says "prompt busy". Returns once that holds."""
        self.sink.show(screen_text)
        out = self.send(name)
        self.assertIn("queued for lane-a (prompt busy)", out)
        time.sleep(wait)
        self.assertNotIn(name, self.sink.text(), "no paste into a box that is in use")
        self.assertEqual(len(self.queued()), 1)
        self.assertTrue(alive(self.waiter_pid(SID)))
        self.assertIn("prompt busy", self.log())
        self.assertEqual(self.pasted(), [], "a refused paste leaves no stamp")

    def test_an_empty_box_pastes(self):
        self.send("empty-box")
        self.assertTrue(self.wait_sink("empty-box"))
        self.assertEqual(self.queued(), [])

    def test_typed_text_is_not_pasted_over_until_the_box_is_cleared(self):
        self.refused("typed-case", screen(box=GLYPH + "half a sentence the owner is typing"))
        self.sink.show(screen())
        self.assertTrue(self.wait_sink("typed-case", 30))
        self.assertEqual(self.queued(), [])

    def test_a_greyed_suggestion_counts_as_typed_and_goes_at_the_next_prompt(self):
        self.refused("suggestion-case", screen(box=GLYPH + "run the tests"))
        self.assertIn("suggestion-case", self.context(self.hook("UserPromptSubmit", SID, {"prompt": "hi"})))
        self.assertEqual(self.queued(), [])
        self.assertEqual(self.context(self.hook("UserPromptSubmit", SID, {"prompt": "hi"})), "", "delivered once")

    def test_a_permission_dialog_is_not_pasted_over(self):
        rule = RULE * 40
        dialog = ["", rule, " Bash command", "", "   rm -rf build/", "", " Do you want to proceed?",
                  " " + "\u276f 1. Yes", "   2. Yes, and don't ask again for rm commands", "   3. No", "",
                  " Esc to cancel"]
        self.refused("dialog-case", "\n".join(dialog) + "\n")
        framed = ["", rule, " Do you want to proceed?", " \u276f 1. Yes", "   2. No", rule, " Esc to cancel"]
        self.sink.show("\n".join(framed) + "\n")
        time.sleep(2.5)
        self.assertNotIn("dialog-case", self.sink.text(), "a dialog between two rules is not the box either")
        self.sink.show(screen())
        self.assertTrue(self.wait_sink("dialog-case", 30))

    def test_a_menu_under_the_box_is_not_pasted_over(self):
        menu = screen(box=GLYPH + "/").rstrip("\n").split("\n")[:-2]
        menu += ["  /help      Show help and available commands", "  /clear     Clear conversation history",
                 "  /compact   Clear history but keep a summary"]
        self.refused("menu-case", "\n".join(menu) + "\n")

    def test_footer_lines_below_the_box_are_ignored(self):
        self.sink.show(screen(tasks=True))
        self.send("footer-case")
        self.assertTrue(self.wait_sink("footer-case"))
        self.assertEqual(self.queued(), [])

    def test_vim_normal_and_visual_do_not_paste_and_insert_or_no_marker_do(self):
        self.refused("normal-case", screen(vim="-- NORMAL --"))
        self.sink.show(screen(vim="-- VISUAL --"))
        time.sleep(2.5)
        self.assertNotIn("normal-case", self.sink.text())
        self.sink.show(screen(vim="-- INSERT --"))
        self.assertTrue(self.wait_sink("normal-case", 30), "INSERT pastes")
        self.sink.show(screen(vim=None))
        self.send("no-marker-case")
        self.assertTrue(self.wait_sink("no-marker-case"), "no vim marker pastes")

    def test_an_unreadable_surface_is_not_pasted_to(self):
        result = subprocess.run(["bash", "-c", f'. "{ROOT}/room-lib.sh"; prompt_free surface:99999999; echo "$?:$prompt_why"'],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), "1:screen unreadable", result.stderr)

    def test_a_stale_busy_status_with_text_in_the_box_at_the_bound_gets_no_paste_and_the_files_go_back(self):
        env = {**self.env, "ROOM_STALL_S": "3"}
        self.arm()
        self.set_status("busy")
        self.age(self.transcript(SID), 100)
        self.sink.show(screen(box=GLYPH + "the owner is typing here"))
        self.assertIn("queued for lane-a (busy)", self.send("bound-case", env=env))
        self.assertTrue(wait_for(lambda: "gave up, prompt busy at the bound" in self.log(), 30), self.log())
        self.assertNotIn("pasting", self.log())
        self.assertNotIn("bound-case", self.sink.text(), "the bound never overrides the box")
        d = self.inbox_dir(SID)
        self.assertFalse((d / ".waiter").exists(), "the lock is freed")
        self.assertEqual(len(list(d.glob("*.msg"))), 1)
        self.assertEqual(list((d / ".pasting").glob("*")), [])
        self.assertIn("bound-case", self.context(self.hook("UserPromptSubmit", SID, {"prompt": "hi"})))
        self.assertEqual(self.context(self.hook("UserPromptSubmit", SID, {"prompt": "hi"})), "", "delivered once")
        self.assertNotIn("bound-case", self.sink.text())

    def test_a_box_in_use_for_the_stall_bound_makes_an_idle_lanes_waiter_give_up(self):
        env = {**self.env, "ROOM_STALL_S": "3"}
        self.sink.show(screen(box=GLYPH + "typing"))
        self.assertIn("queued for lane-a (prompt busy)", self.send("idle-bound", env=env))
        self.assertTrue(wait_for(lambda: "gave up, prompt busy at the bound" in self.log(), 30), self.log())
        self.assertFalse((self.inbox_dir(SID) / ".waiter").exists())
        self.assertEqual(len(self.queued()), 1)
        self.assertNotIn("idle-bound", self.sink.text())

    # --- Stop ---------------------------------------------------------------------

    def test_stop_prints_nothing_and_the_waiter_pastes_once_the_lane_is_idle(self):
        self.set_status("busy")
        d = self.inbox_dir(SID)
        d.mkdir(parents=True, exist_ok=True)
        (d / ".surface").write_text(self.sink.surface)
        self.put(SID, "[room s] at turn end")
        result = self.hook("Stop", SID)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        pid = wait_for(lambda: self.waiter_pid(SID), 10)
        self.assertTrue(alive(pid))
        time.sleep(2.5)
        self.assertNotIn("at turn end", self.sink.text(), "a busy lane is not pasted into")
        self.set_status("idle")
        self.assertTrue(self.wait_sink("at turn end", 30))
        time.sleep(3)
        self.assertEqual(self.sink.text().count("at turn end"), 1)
        self.assertEqual(self.queued(), [])
        self.assertTrue(wait_for(lambda: not alive(pid), 15))

    def test_a_successors_stop_moves_the_predecessors_files_and_its_waiter_pastes_them(self):
        data = json.loads(self.sfile.read_text())
        data["sessionId"] = SUCC
        self.sfile.write_text(json.dumps(data))
        lineage = self.state / "lineage"
        lineage.mkdir(parents=True)
        (lineage / SUCC).write_text(f"2\t{PRED}\n")
        self.put(PRED, "[room p] left by the predecessor")
        d = self.inbox_dir(SUCC)
        d.mkdir(parents=True, exist_ok=True)
        (d / ".surface").write_text(self.sink.surface)
        self.assertEqual(self.hook("Stop", SUCC).stdout, "")
        self.assertTrue(self.wait_sink("left by the predecessor", 30), self.log())
        self.assertEqual(list(self.inbox_dir(PRED).glob("*.msg")), [])
        self.assertEqual(self.sink.text().count("left by the predecessor"), 1)


class NativeBus(Base):
    def test_bridge_delivers_to_a_native_waiter_despite_busy_session_metadata(self):
        from integration_room_irc import free_port
        (self.room / ".legacy").unlink()
        sink = Sink(self.home)
        self.addCleanup(sink.close)
        repo = self.home / "repo"
        (repo / ".claude").mkdir(parents=True)
        (repo / ".claude/team.json").write_text("{}")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.session(SID, pid=sink.pid, status="busy", cwd=repo, name="native-busy")
        env = {**self.env, "CMUX_SURFACE_ID": Path(str(sink.file) + ".surface-id").read_text(),
               "LC_IRC_STATE": str(self.home / "irc"), "LC_IRC_PORT": str(free_port()),
               "LC_IRC_SESSIONS": str(self.home / ".claude/sessions/*.json"),
               "PATH": "/opt/homebrew/sbin:" + os.environ["PATH"]}
        env.pop("CODEX_THREAD_ID", None)
        script = str(ROOT / "room-irc.py")
        log = (self.home / "bridge.out").open("w")
        self.addCleanup(log.close)
        bridge = subprocess.Popen(["/usr/bin/python3", script, "serve"], env=env, stdout=log, stderr=log)
        self.addCleanup(lambda: bridge.poll() is None and (bridge.terminate(), bridge.wait(10)))
        def joined():
            try:
                return SID.lower() in json.loads((self.home / "irc/nicks.json").read_text())
            except (OSError, ValueError):
                return False
        self.assertTrue(wait_for(joined, 15), (self.home / "bridge.out").read_text())
        waiter = subprocess.Popen(["bash", str(HOOK), "--native-wait"], env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: waiter.poll() is None and (waiter.terminate(), waiter.wait(5)))
        waiter.stdin.write(json.dumps({"hook_event_name": "Stop", "session_id": SID}))
        waiter.stdin.close()
        waiter.stdin = None
        marker = "busy session metadata must not block native delivery"
        sent = subprocess.run(["python3", script, "say", "#general", "Need: @native-busy " + marker],
                              env={**env, "LC_ROOM_FROM": "Lex"}, capture_output=True, text=True, timeout=10)
        self.assertEqual(sent.returncode, 0, sent.stderr)
        stdout, stderr = waiter.communicate(timeout=20)
        self.assertEqual(waiter.returncode, 2, stdout + stderr)
        self.assertIn(marker, stderr)
        self.assertNotIn("Pending IRC asks", stderr)
        self.assertEqual(sink.text(), "", "native delivery must not paste into the terminal")
        self.assertNotIn(marker, self.context(self.hook("PostToolUse", SID, env=env)))

    def test_stale_room_nudge_keeps_waiter_armed_and_preserves_direct_messages(self):
        (self.room / ".legacy").unlink()
        sink = Sink(self.home)
        self.addCleanup(sink.close)
        self.session(SID, status="idle")
        state = self.home / "irc"
        env = {**self.env, "CMUX_SURFACE_ID": Path(str(sink.file) + ".surface-id").read_text(),
               "LC_IRC_STATE": str(state)}
        nudge = "[room] Pending IRC asks. Run lc irc poll; reply to the asks in the room. If the inbox is empty, the hooks already delivered them; no duplicate ACK is needed."
        stale = "[room 1] Ring from Lex\n\n" + nudge
        cmux("agent", "message", sink.surface, "--from", "room-test", "--", stale)
        waiter = subprocess.Popen(["bash", str(HOOK), "--native-wait"], env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: waiter.poll() is None and (waiter.terminate(), waiter.wait(5)))
        waiter.stdin.write(json.dumps({"hook_event_name": "Stop", "session_id": SID}))
        waiter.stdin.close()
        waiter.stdin = None
        self.assertTrue(wait_for(lambda: (state / "seen" / (SID.lower() + ".lock")).exists(), 10))
        self.assertIsNone(waiter.poll(), "a stale nudge must not wake the model")
        message = "Direct message still reaches the waiting lane"
        cmux("agent", "message", sink.surface, "--from", "room-test", "--", message)
        stdout, stderr = waiter.communicate(timeout=15)
        self.assertEqual(waiter.returncode, 2, stdout + stderr)
        self.assertIn(message, stderr)
        self.assertNotIn(nudge, stderr)
        cmux("agent", "message", sink.surface, "--from", "room-test", "--", stale)
        cmux("agent", "message", sink.surface, "--from", "room-test", "--", "Keep this busy direct message")
        context = self.context(self.hook("PostToolUse", SID, env=env))
        self.assertIn("Keep this busy direct message", context)
        self.assertNotIn(nudge, context)
        self.assertEqual(self.context(self.hook("PostToolUse", SID, env=env)), "")

    def test_cmux_native_delivery_preserves_draft_and_wakes_once(self):
        (self.room / ".legacy").unlink()
        funcs = extract(ROOM.read_text(), ["mode_for"])
        mode = subprocess.run(["bash", "-c", 'ROOM_DIR="$LEX_CLAUDE_ROOM_DIR"\n' + funcs + '\nmode_for "' + SID + '"'],
                              env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(mode.stdout.strip(), "native")
        sink = Sink(self.home)
        self.addCleanup(sink.close)
        self.session(SID, status="idle")
        env = {**self.env, "CMUX_SURFACE_ID": Path(str(sink.file) + ".surface-id").read_text()}
        sink.show(screen(box=GLYPH + "unfinished draft"))
        message = "[room] native transport integration probe"
        cmux("agent", "message", sink.surface, "--from", "room-test", "--", message)
        result = subprocess.run(["bash", str(HOOK), "--native-wait"], env=env,
            input=json.dumps({"hook_event_name": "Stop", "session_id": SID}),
            text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(sink.text(), "")
        self.assertIn("unfinished draft", sink.read())
        self.assertNotIn(message, self.context(self.hook("PostToolUse", SID, env=env)))
        next_message = "[room] busy native transport probe"
        cmux("agent", "message", sink.surface, "--from", "room-test", "--", next_message)
        self.assertIn(next_message, self.context(self.hook("PostToolUse", SID, env=env)))
        self.assertEqual(self.context(self.hook("PostToolUse", SID, env=env)), "")


class FailedPaste(Base):
    @unittest.skipUnless(cmux_up(), "not run: cmux is not running")
    def test_an_unreadable_surface_is_not_pasted_to_and_the_file_stays_queued(self):
        pid, _ = self.session(SID, status="idle")
        self.assertEqual(self.queue(SID, "surface:99999999", "[room f] will not land").returncode, 0)
        self.assertTrue(wait_for(lambda: "prompt busy (screen unreadable)" in self.log(), 20), self.log())
        d = self.inbox_dir(SID)
        self.assertEqual(len(list(d.glob("*.msg"))), 1)
        self.assertFalse((d / ".pasting").exists() and list((d / ".pasting").glob("*")))
        self.assertEqual((d / ".pasted").read_text().split() if (d / ".pasted").exists() else [], [])
        self.assertNotIn("claimed", self.log())


class Waiter(Base):
    def test_waiter_exits_when_a_hook_took_its_file(self):
        self.session(SID, status="busy")
        self.assertEqual(self.queue(SID, "surface:1", "[room w] hook gets this").returncode, 0)
        pid = self.waiter_pid_wait(SID)
        self.assertTrue(alive(pid))
        self.assertIn("hook gets this", self.context(self.hook("PostToolUse", SID)))
        self.assertTrue(wait_for(lambda: not alive(pid), 10))
        self.assertFalse((self.inbox_dir(SID) / ".waiter").exists())
        self.assertIn("inbox empty, exit", self.log())

    def waiter_pid_wait(self, sid):
        return wait_for(lambda: self.waiter_pid(sid), 10)

    def test_waiter_exits_when_the_lane_is_gone_and_leaves_the_files(self):
        pid, _ = self.session(SID, status="busy")
        self.queue(SID, "surface:1", "[room g] left for the successor")
        waiter = self.waiter_pid_wait(SID)
        self.assertTrue(alive(waiter))
        self.sleepers[-1].kill()
        self.sleepers[-1].wait()
        self.assertTrue(wait_for(lambda: not alive(waiter), 15))
        self.assertEqual(len(list(self.inbox_dir(SID).glob("*.msg"))), 1)
        self.assertIn("lane gone", self.log())

    def test_a_second_queue_starts_no_second_waiter(self):
        self.session(SID, status="busy")
        self.queue(SID, "surface:1", "[room 1] one")
        first = self.waiter_pid_wait(SID)
        self.queue(SID, "surface:1", "[room 2] two")
        time.sleep(1)
        self.assertEqual(self.waiter_pid(SID), first)
        self.assertEqual(len(list(self.inbox_dir(SID).glob("*.msg"))), 2)

    def test_a_lock_whose_pid_was_reused_is_stale(self):
        self.session(SID, status="busy")
        unrelated = self.sleeper()
        lock = self.inbox_dir(SID) / ".waiter"
        lock.mkdir(parents=True)
        (lock / "pid").write_text(str(unrelated))
        (lock / "start").write_text("Mon Jan  1 00:00:00 2001")
        self.queue(SID, "surface:1", "[room s] stale lock")
        waiter = wait_for(lambda: (self.waiter_pid(SID) not in (None, unrelated)) and self.waiter_pid(SID), 10)
        self.assertTrue(waiter)
        self.assertTrue(alive(waiter))

    def test_a_lock_with_a_matching_start_time_is_kept(self):
        self.session(SID, status="busy")
        holder = self.sleeper()
        lock = self.inbox_dir(SID) / ".waiter"
        lock.mkdir(parents=True)
        (lock / "pid").write_text(str(holder))
        (lock / "start").write_text(subprocess.run(["ps", "-o", "lstart=", "-p", str(holder)], text=True,
                                                   capture_output=True).stdout.strip())
        self.queue(SID, "surface:1", "[room k] lock kept")
        time.sleep(1.5)
        self.assertEqual(self.waiter_pid(SID), holder)
        self.assertEqual(self.log(), "")

    @unittest.skipUnless(cmux_up(), "not run: cmux is not running")
    def test_a_file_queued_while_the_waiter_releases_is_not_stranded(self):
        """The waiter found the inbox empty and is about to release its lock (held open 4 s). A file
        queued now sees a live lock and starts no waiter; the waiter must read the inbox once more."""
        directory = tempfile.TemporaryDirectory()
        sink = Sink(directory.name)
        self.addCleanup(directory.cleanup)
        self.addCleanup(sink.close)
        self.session(SID, pid=sink.pid, status="idle")
        env = {**self.env, "ROOM_RELEASE_PAUSE_S": "4"}
        self.queue(SID, sink.surface, "[room r] first", env=env)
        self.assertTrue(wait_for(lambda: "pasted 1" in self.log(), 15), self.log())
        time.sleep(4.5)  # past the 3 s settle after a paste: the waiter holds the lock, inbox empty, in its pause
        waiter = self.waiter_pid(SID)
        self.assertTrue(alive(waiter))
        self.queue(SID, sink.surface, "[room r] late", env=env)
        self.assertEqual(self.waiter_pid(SID), waiter, "the held lock started no second waiter")
        self.assertTrue(wait_for(lambda: "late" in sink.text(), 30), self.log() + sink.text())
        self.assertEqual(sink.text().count("late"), 1)
        self.assertEqual(list(self.inbox_dir(SID).glob("*.msg")), [])


class Prune(Base):
    def test_prune_case_folds_and_leaves_the_switch_and_the_root(self):
        self.room.mkdir(parents=True, exist_ok=True)
        (self.room / ".noqueue").touch()
        old = self.room / "20200101-000000-1.log"
        old.write_text("")
        self.session(SID)  # live, upper case in the session file
        keep_live = self.inbox_dir(SID)
        keep_msg = self.inbox_dir("dddddddd-0")
        dead = self.inbox_dir("eeeeeeee-0")
        for d in (keep_live, keep_msg, dead):
            d.mkdir(parents=True)
            (d / ".armed").touch()
        (keep_msg / "1-x.msg").write_text("unread")
        past = time.time() - 30 * 86400
        for d in (keep_live, keep_msg, dead):
            for p in [*d.rglob("*"), d]:
                os.utime(p, (past, past))
        result = subprocess.run(["bash", str(ROOM), "prune"], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(old.exists())
        self.assertTrue((self.room / ".noqueue").exists())
        self.assertTrue(self.inbox.exists())
        self.assertTrue(keep_live.exists(), "a live session's id matches case-folded")
        self.assertTrue(keep_msg.exists(), "an unread message is never pruned")
        self.assertFalse(dead.exists())


def extract(src, names):
    out = []
    for name in names:
        match = re.search(rf"^{name}\(\) \{{.*?^\}}", src, re.S | re.M)
        out.append(match.group(0))
    return "\n".join(out)


class WireHook(Base):
    def wire(self):
        funcs = extract(LC.read_text(), ["settings_files", "wire_hook", "wire_hook_file"])
        script = f"""set -euo pipefail
INSTALL_DIR="$HOME/.claude/lex-claude"; CLAUDE_DIR="$HOME/.claude"; SETTINGS="$CLAUDE_DIR/settings.json"
{funcs}
wire_hook"""
        return subprocess.run(["bash", "-c", script], env=self.env, capture_output=True, text=True, timeout=60)

    def commands(self, path, event):
        data = json.loads(Path(path).read_text())
        return [h["command"] for g in data["hooks"].get(event, []) for h in g["hooks"] if "room-inbox" in h["command"]]

    def test_wires_main_and_every_account_once_with_backups_and_mode(self):
        main = self.home / ".claude/settings.json"
        alt = self.home / ".claude-alt/settings.json"
        alt3 = self.home / ".claude-alt3/settings.json"
        (self.home / ".claude-alt3").mkdir()
        main.write_text("{}")
        alt.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}))
        os.chmod(alt, 0o644)
        os.chmod(main, 0o600)
        real = self.home / "shared-settings.json"
        real.write_text("{}")
        alt3.symlink_to(real)
        for _ in range(2):
            result = self.wire()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        script = f"bash {self.home}/.claude/lex-claude/room-inbox.sh"
        for path in (main, alt, real):
            self.assertIs(json.loads(path.read_text()).get("promptSuggestionEnabled"), False)
            for event in ("PostToolUse", "Stop", "UserPromptSubmit"):
                self.assertEqual(self.commands(path, event), [script, script + " --native-wait"] if event == "Stop" else [script], f"{path} {event}")
        self.assertTrue(alt3.is_symlink(), "a symlinked settings file stays a symlink")
        self.assertIn("echo mine", alt.read_text(), "the account's own hooks stay")
        self.assertEqual(oct(alt.stat().st_mode & 0o777), "0o644")
        self.assertEqual(oct(main.stat().st_mode & 0o777), "0o600")
        self.assertEqual(len(list(self.home.glob(".claude-alt/settings.json.bak.*"))) >= 1, True)
        self.assertEqual(len(list(self.home.glob("shared-settings.json.bak.*"))) >= 1, True)
        stop = json.loads(alt.read_text())["hooks"]["Stop"]
        commands = [h["command"] for g in stop for h in g["hooks"]]
        self.assertTrue(any(c.endswith("succeed.sh check") for c in commands), "both Stop hooks are wired")
        timeouts = [h.get("timeout") for g in stop for h in g["hooks"] if "room-inbox" in h["command"]]
        self.assertEqual(timeouts, [5, 86400])

    def test_strip_replaces_an_old_room_inbox_entry(self):
        main = self.home / ".claude/settings.json"
        old = {"hooks": {e: [{"hooks": [{"type": "command", "command": "bash /old/lex-claude/room-inbox.sh"}]}]
                         for e in ("PostToolUse", "Stop", "UserPromptSubmit")}}
        main.write_text(json.dumps(old))
        self.assertEqual(self.wire().returncode, 0)
        self.assertEqual(self.commands(main, "Stop"), [f"bash {self.home}/.claude/lex-claude/room-inbox.sh", f"bash {self.home}/.claude/lex-claude/room-inbox.sh --native-wait"])


class Doctor(Base):
    def doctor(self, command):
        (self.home / ".claude").mkdir(exist_ok=True)
        (self.home / ".claude/settings.json").write_text(json.dumps(
            {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}}))
        return subprocess.run(["bash", str(LC), "doctor"], env=self.env, capture_output=True, text=True, timeout=120)

    def test_reports_a_wired_hook_whose_script_is_missing(self):
        result = self.doctor(f"bash {self.home}/gone/room-inbox.sh")
        self.assertIn(f"fail  hook script missing: {self.home}/gone/room-inbox.sh", result.stdout)
        self.assertEqual(result.returncode, 1)

    def test_accepts_a_wired_hook_whose_script_exists(self):
        result = self.doctor(f"bash {HOOK}")
        self.assertIn(f"ok    every hook script in {self.home}/.claude/settings.json exists", result.stdout)
        self.assertNotIn("hook script missing", result.stdout)


class Fixes(Base):
    """The gate's round on 5862ddf: the claim race, set -e, locale, half-written files, bounds."""

    @unittest.skipUnless(cmux_up(), "not run: cmux is not running")
    def test_a_file_the_hook_claimed_does_not_come_back_for_the_waiter(self):
        directory = tempfile.TemporaryDirectory()
        sink = Sink(directory.name)
        self.addCleanup(directory.cleanup)
        self.addCleanup(sink.close)
        self.session(SID, pid=sink.pid, status="idle")
        env = {**self.env, "ROOM_CLAIM_PAUSE_S": "3"}
        self.assertEqual(self.queue(SID, sink.surface, "[room c] hook has it", env=env).returncode, 0)
        waiter = wait_for(lambda: self.waiter_pid(SID), 10)
        self.assertTrue(waiter)
        time.sleep(1.5)  # the waiter has listed the file and sits in its pause
        self.assertIn("hook has it", self.context(self.hook("PostToolUse", SID)))
        self.assertTrue(wait_for(lambda: not alive(waiter), 15), self.log())
        self.assertNotIn("claimed", self.log())
        self.assertNotIn("pasted", self.log())
        d = self.inbox_dir(SID)
        self.assertEqual(list(d.glob("*.msg")), [])
        self.assertEqual(list((d / ".pasting").glob("*")), [])

    def test_the_hook_drops_a_zero_byte_file_and_prints_nothing(self):
        self.session(SID)
        self.put(SID, "", name="1-room-0.msg")
        result = self.hook("PostToolUse", SID)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        d = self.inbox_dir(SID)
        self.assertEqual(list(d.glob("*.msg")), [])
        self.assertEqual(list((d / ".taken").glob("*")), [])

    def test_a_busy_lane_whose_transcript_stood_still_700s_is_not_pasted_into(self):
        self.session(SID, status="busy")
        self.age(self.transcript(SID), 700)
        self.queue(SID, "surface:1", "[room s] stall default")
        waiter = wait_for(lambda: self.waiter_pid(SID), 10)
        time.sleep(3)
        self.assertTrue(alive(waiter))
        self.assertNotIn("pasting", self.log())

    @unittest.skipUnless(cmux_up(), "not run: cmux is not running")
    def test_the_waiter_gives_up_at_the_stall_bound_on_a_surface_it_cannot_read_and_leaves_the_queue(self):
        self.session(SID, status="idle")
        env = {**self.env, "ROOM_STALL_S": "3"}
        self.assertEqual(self.queue(SID, "surface:99999999", "[room f] never lands", env=env).returncode, 0)
        self.assertTrue(wait_for(lambda: "gave up, prompt busy at the bound, left 1 queued" in self.log(), 60), self.log())
        d = self.inbox_dir(SID)
        self.assertTrue(wait_for(lambda: not (d / ".waiter").exists()), self.log())
        self.assertEqual(len(list(d.glob("*.msg"))), 1)
        self.assertEqual(self.log().count("prompt busy ("), 1, "one line per episode, not one per tick")

    def test_prune_cuts_waiter_log_to_the_newest_lines(self):
        self.room.mkdir(parents=True, exist_ok=True)
        log = self.room / "waiter.log"
        log.write_text("".join(f"line {i:04d} padding padding padding\n" for i in range(200)))
        env = {**self.env, "ROOM_LOG_MAX_B": "1000"}
        result = subprocess.run(["bash", str(ROOM), "prune"], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = log.read_text()
        self.assertLessEqual(len(text), 1000)
        self.assertTrue(text.endswith("line 0199 padding padding padding\n"))
        self.assertTrue(text.startswith("line "), "no half line at the cut")

    def test_a_lock_start_time_compares_under_a_french_locale(self):
        holder = self.sleeper()
        lock = self.inbox_dir(SID) / ".waiter"
        lock.mkdir(parents=True)
        (lock / "pid").write_text(str(holder))
        (lock / "start").write_text(subprocess.run(["ps", "-o", "lstart=", "-p", str(holder)], text=True,
                                                   capture_output=True, env={**os.environ, "LC_ALL": "C"}).stdout.strip())
        env = {k: v for k, v in self.env.items() if k != "LC_ALL"}
        env["LC_TIME"] = "fr_FR.UTF-8"
        french = subprocess.run(["ps", "-o", "lstart=", "-p", str(holder)], text=True, capture_output=True, env=env).stdout.strip()
        self.assertNotEqual(french, (lock / "start").read_text(), "the locale changes ps output here")
        result = subprocess.run(["bash", "-c", f'. "{ROOT}/room-lib.sh"; waiter_alive "{self.inbox_dir(SID)}"'],
                                env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_half_written_session_file_does_not_hide_the_others_from_the_hook(self):
        self.session(SID)
        (self.home / ".claude/sessions/1.json").write_text('{"pid": 1, "sessionId": "' + SID[:12])
        self.put(SID, "[room j] still delivered")
        self.assertIn("still delivered", self.context(self.hook("PostToolUse", SID)))

    def test_a_half_written_session_file_does_not_make_the_waiter_lose_the_lane(self):
        self.session(SID, status="busy")
        (self.home / ".claude/sessions/1.json").write_text('{"pid": 1, "sessionId": "' + SID[:12])
        self.queue(SID, "surface:1", "[room j] lane still found")
        waiter = wait_for(lambda: self.waiter_pid(SID), 10)
        time.sleep(4)
        self.assertTrue(alive(waiter), self.log())
        self.assertNotIn("lane gone", self.log())

    def test_the_guard_reads_only_the_last_256_kb(self):
        self.session(SID)
        t = int(time.time() * 1000)
        d = self.inbox_dir(SID)
        d.mkdir(parents=True)
        (d / ".pasted").write_text(f"{t}\n")
        rows = [{"type": "user", "timestamp": iso(t + 43),
                 "message": {"content": [{"type": "text", "text": "[Request interrupted by user for tool use]"}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "x" * 300000}]}}]
        transcript = self.transcript(SID, rows)
        out = self.context(self.hook("UserPromptSubmit", SID, {"prompt": "[room 1] x", "transcript_path": str(transcript)}))
        self.assertEqual(out, "")

    def test_wire_hook_without_python3_falls_back_to_the_plain_path_and_says_so(self):
        tools = self.home / "tools"
        tools.mkdir()
        for name in ("bash", "jq", "cp", "mv", "mktemp", "date", "chmod", "mkdir", "dirname", "ls", "head", "tr",
                     "rm", "stat", "cat", "basename", "sed", "awk", "sort", "echo"):
            found = shutil.which(name)
            if found:
                (tools / name).symlink_to(found)
        self.assertIsNone(shutil.which("python3", path=str(tools)))
        main = self.home / ".claude/settings.json"
        main.write_text("{}")
        os.chmod(main, 0o600)
        funcs = extract(LC.read_text(), ["settings_files", "wire_hook", "wire_hook_file"])
        script = f"""set -euo pipefail
INSTALL_DIR="$HOME/.claude/lex-claude"; CLAUDE_DIR="$HOME/.claude"; SETTINGS="$CLAUDE_DIR/settings.json"
{funcs}
wire_hook"""
        result = subprocess.run([str(tools / "bash"), "-c", script], env={**self.env, "PATH": str(tools)},
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("python3 missing", result.stdout)
        self.assertIn("room-inbox", main.read_text())
        self.assertEqual(oct(main.stat().st_mode & 0o777), "0o600")

    def test_doctor_reports_an_invalid_settings_file_and_goes_on(self):
        (self.home / ".claude/settings.json").write_text("{}")
        (self.home / ".claude-alt/settings.json").write_text('{"hooks": ')
        result = subprocess.run(["bash", str(LC), "doctor"], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertIn(f"fail  invalid JSON in {self.home}/.claude-alt/settings.json", result.stdout)
        self.assertIn("statusline", result.stdout, "later checks still run")
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
