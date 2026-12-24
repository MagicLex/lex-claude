#!/usr/bin/env python3
"""Replay Claude/Codex hooks against disposable processes and real cmux terminals.

python3 tests/integration_retirement.py
No model requests are made. Session registry records are test inputs.
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import retirement

# The commands the harnesses run: Claude's goes through the shell gate.
HOOK = {"claude": ["bash", str(ROOT / "retirement.sh")],
        "codex": [sys.executable, str(ROOT / "retirement.py"), "hook", "codex"]}


def cmux(*args):
    result = subprocess.run(["cmux", "--json", "--id-format", "uuids", *args],
                            text=True, capture_output=True, check=True, timeout=10)
    return json.loads(result.stdout)


def worker(runtime, role, directory, parent, child, detached=""):
    home = Path(directory)
    os.environ["HOME"] = str(home)
    os.environ["CLAUDE_CONFIG_DIR"] = str(home / ".claude")
    os.environ["CMUX_CODEX_PID"] = str(os.getpid())
    os.environ.pop("LEX_CLAUDE_DISABLE", None)
    os.environ.pop("LEX_CLAUDE_HANDOFF_DISABLE", None)
    session = child if role == "child" else parent
    os.environ["CODEX_THREAD_ID"] = session
    registry = home / ".claude/sessions"
    registry.mkdir(parents=True, exist_ok=True)
    (registry / f"{os.getpid()}.json").write_text(json.dumps({"sessionId": session}))
    info = {"process": retirement.ps(os.getpid()),
            "surface": os.environ["CMUX_SURFACE_ID"].lower(),
            "workspace": os.environ["CMUX_WORKSPACE_ID"].lower()}
    if role == "parent":
        command = shlex.join([sys.executable, str(ROOT / "retirement.py"), "register", runtime, parent, child])
        # Detached: the shell that started it is gone when it looks for its session.
        subprocess.run(["bash", "-c", f"(sleep 0.5; {command}) &" if detached else command], check=True)
    else:
        event = {"session_id": session, "hook_event_name": "SessionStart"}
        result = subprocess.run(HOOK[runtime], input=json.dumps(event), text=True, capture_output=True, check=True)
        info["hook"] = json.loads(result.stdout)
    retirement.write(home / f"{role}.json", info)
    time.sleep(120)


def wait_for(check):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for the disposable terminal")


class RetirementIntegration(unittest.TestCase):
    def test_unrelated_session_cannot_bind_to_caller(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CMUX_")}
        result = subprocess.run(
            [sys.executable, "-c", "import json, retirement, uuid; "
             "print(json.dumps(retirement.binding('codex', str(uuid.uuid4()))))"],
            cwd=ROOT, env=env, capture_output=True, text=True, check=True, timeout=10)
        self.assertIsNone(json.loads(result.stdout)["process"])

    def exercise(self, runtime, sibling=False, pinned=False, detached=False):
        with tempfile.TemporaryDirectory(prefix="lc-retirement-test-") as directory:
            home = Path(directory)
            parent, child = str(uuid.uuid4()), str(uuid.uuid4())
            workspaces = []
            existing = {w["id"].lower() for win in cmux("tree", "--all")["windows"]
                        for w in win["workspaces"]}

            def launch(role):
                command = shlex.join([sys.executable, str(Path(__file__).resolve()), "--worker",
                                      runtime, role, directory, parent, child, *(["detached"] if detached else [])])
                result = cmux("workspace", "create", "--name", f"lc-test-{runtime}-{role}",
                              "--command", command, "--focus", "false")
                self.assertNotIn(result["workspace_id"].lower(), existing)
                workspaces.append(result["workspace_id"])
                return result

            state = home / ".claude/lex-claude/state/.succession/retirement" / runtime / f"{parent}.json"
            try:
                launched = launch("parent")
                wait_for(lambda: (home / "parent.json").exists())
                target = json.loads((home / "parent.json").read_text())
                self.assertEqual(target["workspace"], launched["workspace_id"].lower())
                wait_for(state.exists)
                self.assertEqual(json.loads(state.read_text())["target"], target)
                self.assertTrue(retirement.same_process(target["process"]))
                self.assertFalse(json.loads(state.read_text())["ready"])
                if sibling:
                    neighbor = cmux("new-surface", "--workspace", launched["workspace_id"],
                                    "--command", "/bin/sleep 120", "--focus", "false")
                    wrong = dict(target, surface=neighbor["surface_id"].lower())
                    with self.assertRaisesRegex(RuntimeError, "no longer belongs"):
                        retirement.close_target(wrong)
                    self.assertTrue(retirement.same_process(target["process"]))
                stale = dict(target, process=dict(target["process"], started="not this process"))
                self.assertFalse(retirement.close_target(stale))
                if pinned:  # cmux refuses to close a pinned workspace
                    cmux("workspace-action", "--workspace", launched["workspace_id"], "--action", "pin")
                heir = launch("child")
                wait_for(lambda: json.loads(state.read_text())["closed"])
                here = {w["id"]: w["pinned"] for win in cmux("tree", "--all")["windows"] for w in win["workspaces"]}
                self.assertEqual(launched["workspace_id"] in here, sibling)
                self.assertEqual(here[heir["workspace_id"]], pinned)
                self.assertFalse(retirement.same_process(target["process"]))
                wait_for(lambda: (home / "child.json").exists())
                successor = json.loads((home / "child.json").read_text())
                self.assertTrue(retirement.same_process(successor["process"]))
                if sibling:
                    surfaces = retirement.terminal_surfaces(target)
                    self.assertEqual([s["id"].lower() for s in surfaces], [neighbor["surface_id"].lower()])
                env = {k: v for k, v in os.environ.items() if not k.startswith(("CMUX_", "LEX_CLAUDE_"))}
                env["HOME"] = str(home)
                event = {"session_id": parent, "hook_event_name": "PreToolUse"}
                self.assertFalse(state.with_name(f"{child}.parent").exists())
                result = subprocess.run(HOOK[runtime], input=json.dumps(event), env=env, text=True,
                                        capture_output=True, check=True)
                self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
                revived = launch("revived")
                wait_for(lambda: not any(w["id"] == revived["workspace_id"]
                                         for win in cmux("tree", "--all")["windows"]
                                         for w in win["workspaces"]))
                self.assertTrue(retirement.same_process(successor["process"]))
            finally:
                for workspace in workspaces:
                    self.assertNotIn(workspace.lower(), existing)
                    subprocess.run(["cmux", "workspace-action", "--workspace", workspace, "--action", "unpin"],
                                   capture_output=True, timeout=10)
                    subprocess.run(["cmux", "workspace", "close", workspace, "--force"],
                                   capture_output=True, timeout=10)

    def test_the_gate_starts_python_only_for_a_session_with_a_handoff_file(self):
        with tempfile.TemporaryDirectory(prefix="lc-retirement-test-") as directory:
            state = Path(directory) / ".claude/lex-claude/state/.succession/retirement/claude"
            state.mkdir(parents=True)
            tools = Path(directory) / "bin"  # the real tools the gate needs, and no python3
            tools.mkdir()
            for tool in ("bash", "cat", "tr", "dirname"):
                (tools / tool).symlink_to(shutil.which(tool))
            env = {"HOME": directory, "PATH": str(tools)}
            session = str(uuid.uuid4())

            def gate(sid):
                event = {"session_id": sid, "hook_event_name": "PreToolUse",
                         "tool_input": {"session_id": str(uuid.uuid4()), "content": "x" * 300000}}
                return subprocess.run(HOOK["claude"], input=json.dumps(event), env=env, text=True, capture_output=True, timeout=10)
            silent = gate(session)
            self.assertEqual((silent.returncode, silent.stdout, silent.stderr), (0, "", ""))
            for suffix in (".parent", ".json"):
                record = state / (session + suffix)
                record.write_text("{}")
                for sid in (session, session.upper()):
                    self.assertIn("python3", gate(sid).stderr)
                record.unlink()
            self.assertEqual(gate(session).returncode, 0)

    def test_a_finished_handover_leaves_nothing_to_retry(self):
        dead = subprocess.Popen(["/bin/sleep", "0"])
        dead.wait()
        gone = {"pid": dead.pid, "ppid": 1, "started": "Mon Jan 1 00:00:00 2026", "tty": "??", "command": "/bin/sleep"}
        with tempfile.TemporaryDirectory(prefix="lc-retirement-test-") as directory:
            env = {k: v for k, v in os.environ.items() if not k.startswith(("CMUX_", "LEX_CLAUDE_"))}
            env["HOME"] = directory
            state = Path(directory) / ".claude/lex-claude/state/.succession/retirement/claude"

            def handover(**fields):
                parent, child = str(uuid.uuid4()), str(uuid.uuid4())
                saved = {"parent": parent, "successor": child, "ready": True, "closed": False,
                         "target": {"process": gone, "surface": None, "workspace": None}, **fields}
                retirement.write(state / f"{parent}.json", saved)
                retirement.write(state / f"{child}.parent", {"parent": parent})
                return parent, child, state / f"{child}.parent"
            nobody = {"process": None, "surface": None, "workspace": None}
            for fields in ({"closed": True}, {"ready": False, "target": nobody}):
                parent, child, marker = handover(**fields)
                subprocess.run(HOOK["claude"], input=json.dumps({"session_id": child, "hook_event_name": "PreToolUse"}),
                               env=env, text=True, capture_output=True, check=True)
                self.assertFalse(marker.exists(), fields)
                self.assertTrue((state / f"{parent}.json").exists())
            # The predecessor exited on its own: one attempt records it, and no later call tries again.
            parent, child, marker = handover()
            subprocess.run([sys.executable, str(ROOT / "retirement.py"), "retire", "claude", parent], env=env, check=True)
            self.assertFalse(marker.exists())
            saved = json.loads((state / f"{parent}.json").read_text())
            self.assertEqual((saved["ready"], saved["closed"]), (True, False))
            self.assertIn("unavailable", saved["error"])

    def test_claude_acknowledgement_retirement_and_revive_guard(self):
        self.exercise("claude")

    def test_a_succession_in_the_background_of_a_shell_still_closes_its_session(self):
        self.exercise("claude", detached=True)

    def test_a_pinned_predecessor_closes_and_its_pin_goes_to_the_successor(self):
        self.exercise("claude", pinned=True)

    def test_codex_retirement_preserves_sibling_surface(self):
        self.exercise("codex", sibling=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        worker(*sys.argv[2:])
    else:
        unittest.main(verbosity=2)
