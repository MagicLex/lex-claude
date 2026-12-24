#!/usr/bin/env python3
"""The room's Claude hooks: room-inbox.sh, wire_hook and lc doctor, run for real.

python3 tests/integration_room_inbox.py

A temp HOME holds every state file; the live state dir is never touched. Processes
are real: bash, python, jq, sleep, git, ngircd, cmux. The native cases use a real cmux
workspace running `cat`, created unfocused and closed by its recorded ref. Its screen
shows the text of a file laid out like Claude Code's (prompt_free reads it for lc
winddown and lc move). No model requests are made.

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
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCREENS = ROOT / "tests" / "screens"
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

    def owner(self):
        """The screen script's pid, cat's parent: a process whose environment (CMUX_SURFACE_ID) ps can read,
        as the bridge reads a Claude session's. macOS hides the environment of a system binary like cat."""
        return int(subprocess.run(["ps", "-o", "ppid=", "-p", str(self.pid)], capture_output=True, text=True).stdout)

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
        for account in (".claude", ".claude-alt"):
            (self.home / account / "sessions").mkdir(parents=True)
            (self.home / account / "projects/-p").mkdir(parents=True)
        self.env = {**os.environ, "HOME": str(self.home)}
        for key in ("LEX_CLAUDE_DISABLE", "CMUX_SURFACE_ID", "CMUX_CLAUDE_HEADLESS", "CMUX_CLAUDE_HOOKS_DISABLED",
                    "LC_IRC_STATE", "LC_IRC_SESSIONS", "LC_IRC_PORT"):
            self.env.pop(key, None)
        self.sleepers = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for proc in self.sleepers:
            proc.kill()
            proc.wait()
        self.tmp.cleanup()

    # --- fixtures -----------------------------------------------------------------

    def sleeper(self):
        proc = subprocess.Popen(["sleep", "600"], start_new_session=True)
        self.sleepers.append(proc)
        return proc.pid

    def session(self, sid, pid=None, status="busy", kind="interactive", account=".claude", cwd=None, name="lane-a",
                entrypoint="cli"):
        pid = pid or self.sleeper()
        data = {"pid": pid, "sessionId": sid, "cwd": str(cwd or self.home), "name": name, "kind": kind, "entrypoint": entrypoint}
        if status is not None:
            data["status"] = status
        path = self.home / account / "sessions" / f"{pid}.json"
        path.write_text(json.dumps(data))
        return pid, path

    def transcript(self, sid, rows=(), account=".claude"):
        path = self.home / account / "projects/-p" / f"{sid}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return path

    def hook(self, event, sid, extra=None, env=None, timeout=20):
        data = {"hook_event_name": event, "session_id": sid, "transcript_path": "-", **(extra or {})}
        return subprocess.run(["bash", str(HOOK)], input=json.dumps(data), text=True, capture_output=True,
                              env=env or self.env, timeout=timeout)

    def context(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"] if result.stdout.strip() else ""


class Hook(Base):
    def test_a_subagent_a_headless_or_an_unknown_session_gets_nothing(self):
        self.session(SID)
        self.assertEqual(self.hook("PostToolUse", SID, {"agent_id": "agent-1"}).stdout, "")
        self.session(PRED, kind="headless")
        self.assertEqual(self.hook("PostToolUse", PRED).stdout, "")
        self.assertEqual(self.hook("PostToolUse", SUCC).stdout, "")

    def test_sendmessage_with_the_room_down_goes_through(self):
        """PreToolUse on SendMessage asks the bridge; with no bridge it prints nothing and exits 0, so the call runs."""
        repo = self.home / "repo"
        (repo / ".claude").mkdir(parents=True)
        (repo / ".claude/team.json").write_text("{}")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.session(SID, cwd=repo)
        env = {**self.env, "LC_IRC_STATE": str(self.home / "irc"), "LC_IRC_SESSIONS": str(self.home / ".claude*/sessions/*.json")}
        extra = {"tool_name": "SendMessage", "cwd": str(repo), "tool_input": {"to": "lane-b", "message": "hello"}}
        result = self.hook("PreToolUse", SID, extra, env=env)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        result = self.hook("PreToolUse", SID, {**extra, "tool_name": "Bash"}, env=env)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_the_handoff_block_stands_alone_at_stop(self):
        """succeed.sh check and room-inbox.sh are separate Stop hooks; only succeed.sh blocks."""
        self.session(SID)
        transcript = self.transcript(SID, [{"type": "assistant", "message": {"usage": {"input_tokens": 900000}}}])
        event = json.dumps({"hook_event_name": "Stop", "session_id": SID, "transcript_path": str(transcript)})
        env = {**self.env, "LEX_CLAUDE_HANDOFF_TOKENS": "1000"}
        succeed = subprocess.run(["bash", str(ROOT / "succeed.sh"), "check"], input=event, text=True,
                                 capture_output=True, env=env, timeout=30)
        room = subprocess.run(["bash", str(HOOK)], input=event, text=True, capture_output=True, env=env, timeout=30)
        self.assertIn("HANDOFF DUE", json.loads(succeed.stdout)["reason"], succeed.stderr)
        self.assertEqual((room.returncode, room.stdout), (0, ""))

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


class NativeBus(Base):
    def test_bridge_delivers_to_a_native_waiter_despite_busy_session_metadata(self):
        from integration_room_irc import free_port
        sink = Sink(self.home)
        self.addCleanup(sink.close)
        repo = self.home / "repo"
        (repo / ".claude").mkdir(parents=True)
        (repo / ".claude/team.json").write_text("{}")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.session(SID, pid=sink.owner(), status="busy", cwd=repo, name="native-busy")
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
        # The hourly full header shows the session its own room cost of the last hour: the wake above and its read.
        (self.home / "irc" / "seen" / (SID.lower() + ".head")).unlink()
        sent = subprocess.run(["python3", script, "say", "#general", "@native-busy cost probe"],
                              env={**env, "LC_ROOM_FROM": "cost-probe"}, capture_output=True, text=True, timeout=10)
        self.assertEqual(sent.returncode, 0, sent.stderr)
        out = subprocess.run(["python3", script, "hook", SID.lower(), "--force"], env=env, capture_output=True, text=True, timeout=10).stdout
        self.assertIn("cost probe", out)
        self.assertRegex(out, r"Room cost to you in the last hour: 1 wakes, 1 room reads of [1-9][0-9]* characters \(about [0-9]+ tokens")

    def test_stale_room_nudge_keeps_waiter_armed_and_preserves_direct_messages(self):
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
        self.assertTrue(result.stderr.startswith("[room wake] "), result.stderr)
        self.assertIn("This is not a stop", result.stderr)
        self.assertEqual(sink.text(), "")
        self.assertIn("unfinished draft", sink.read())
        self.assertNotIn(message, self.context(self.hook("PostToolUse", SID, env=env)))
        next_message = "[room] busy native transport probe"
        cmux("agent", "message", sink.surface, "--from", "room-test", "--", next_message)
        # A successor under verification runs in this terminal as `claude -p`: it must leave the line to the lane.
        self.session(SUCC, entrypoint="sdk-cli")
        self.assertEqual(self.hook("PostToolUse", SUCC, env=env).stdout, "")
        self.assertIn(next_message, self.context(self.hook("PostToolUse", SID, env=env)))
        self.assertEqual(self.context(self.hook("PostToolUse", SID, env=env)), "")

    def test_waiter_survives_its_temp_dir_going_away(self):
        sink = Sink(self.home)
        self.addCleanup(sink.close)
        self.session(SID, status="idle")
        tmp = self.home / "waiter-tmp"
        tmp.mkdir()
        env = {**self.env, "CMUX_SURFACE_ID": Path(str(sink.file) + ".surface-id").read_text(), "TMPDIR": str(tmp)}
        waiter = subprocess.Popen(["bash", str(HOOK), "--native-wait"], env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: waiter.poll() is None and (waiter.terminate(), waiter.wait(5)))
        waiter.stdin.write(json.dumps({"hook_event_name": "Stop", "session_id": SID}))
        waiter.stdin.close()
        waiter.stdin = None
        time.sleep(2)
        shutil.rmtree(tmp)
        message = "[room] the waiter keeps no file a cleanup can take"
        cmux("agent", "message", sink.surface, "--from", "room-test", "--", message)
        stdout, stderr = waiter.communicate(timeout=15)
        self.assertEqual(waiter.returncode, 2, stdout + stderr)
        self.assertIn(message, stderr)
        self.assertNotIn("No such file", stderr)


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
            want = {"PreToolUse": [script], "PostToolUse": [script], "Stop": [script + " --native-wait"],
                    "SessionStart": [script + " --native-wait"], "UserPromptSubmit": [script]}
            for event, commands in want.items():
                self.assertEqual(self.commands(path, event), commands, f"{path} {event}")
            pre = json.loads(path.read_text())["hooks"]["PreToolUse"]
            self.assertEqual([g.get("matcher") for g in pre if any("room-inbox" in h["command"] for h in g["hooks"])], ["SendMessage"])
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
        self.assertEqual(timeouts, [86400])

    def test_strip_replaces_an_old_room_inbox_entry(self):
        main = self.home / ".claude/settings.json"
        old = {"hooks": {e: [{"hooks": [{"type": "command", "command": "bash /old/lex-claude/room-inbox.sh"}]}]
                         for e in ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit")}}
        main.write_text(json.dumps(old))
        self.assertEqual(self.wire().returncode, 0)
        script = f"bash {self.home}/.claude/lex-claude/room-inbox.sh"
        self.assertEqual(self.commands(main, "Stop"), [script + " --native-wait"])
        self.assertEqual(self.commands(main, "PreToolUse"), [script])

    def test_the_retirement_gate_replaces_the_python_hook(self):
        main = self.home / ".claude/settings.json"
        events = ("SessionStart", "PreToolUse", "UserPromptSubmit")
        old = f"python3 {self.home}/.claude/lex-claude/retirement.py hook claude"
        main.write_text(json.dumps({"hooks": {e: [{"hooks": [{"type": "command", "command": old}]}] for e in events}}))
        for _ in range(2):
            self.assertEqual(self.wire().returncode, 0)
        data = json.loads(main.read_text())["hooks"]
        for event in events:
            self.assertEqual([h["command"] for g in data[event] for h in g["hooks"] if "retirement" in h["command"]],
                             [f"bash {self.home}/.claude/lex-claude/retirement.sh"], event)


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
    """lc's hook wiring and doctor without python3 or with a broken settings file."""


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

    def test_the_lock_beside_an_account_is_no_account(self):
        for name in (".claude", ".claude-alt", ".claude-alt.lock"):
            (self.home / name).mkdir(exist_ok=True)
            (self.home / name / ".claude.json").write_text("{}")
        (self.home / ".claude.json").write_text("{}")
        listed = subprocess.run(["python3", "-c", "import accounts; print(*[p[0] for p in accounts.profiles()])"],
                                cwd=ROOT, env=self.env, capture_output=True, text=True, check=True, timeout=30)
        self.assertEqual(listed.stdout.split(), ["main", "alt"])
        listed = subprocess.run(["bash", "-c", extract((ROOT / "mcp.sh").read_text(), ["accounts"]) + "\naccounts || true"],
                                env=self.env, capture_output=True, text=True, check=True, timeout=30)
        self.assertEqual(listed.stdout.split(), ["main", "alt"])

    def test_doctor_reports_an_invalid_settings_file_and_goes_on(self):
        (self.home / ".claude/settings.json").write_text("{}")
        (self.home / ".claude-alt/settings.json").write_text('{"hooks": ')
        result = subprocess.run(["bash", str(LC), "doctor"], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertIn(f"fail  invalid JSON in {self.home}/.claude-alt/settings.json", result.stdout)
        self.assertIn("statusline", result.stdout, "later checks still run")
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
