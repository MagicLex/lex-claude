#!/usr/bin/env python3
"""Retire a verified predecessor after its successor resumes in another terminal."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import uuid


def root(runtime):
    return Path.home() / ".claude/lex-claude/state/.succession/retirement" / runtime


def sid(value):
    return str(uuid.UUID(value))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        json.dump(data, stream)
        stream.write("\n")
    os.replace(stream.name, path)


def ps(pid):
    result = subprocess.run(["ps", "-p", str(pid), "-o", "ppid=,lstart=,tty=,comm="],
                            capture_output=True, text=True, timeout=5)
    fields = result.stdout.strip().split(None, 7)
    if len(fields) != 8:
        return None
    return {"pid": int(pid), "ppid": int(fields[0]), "started": " ".join(fields[1:6]),
            "tty": fields[6], "command": fields[7]}


def same_process(saved):
    current = ps(saved["pid"])
    return current is not None and all(current[k] == saved[k] for k in ("pid", "started", "command", "tty"))


def registered(session):
    pids = set()
    directory = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))
    for path in (directory / "sessions").glob("*.json"):
        try:
            info = json.loads(path.read_text())
            if str(info.get("sessionId", "")).lower() == session:
                pids.add(int(path.stem))
        except (OSError, ValueError):
            continue
    return pids


def binding(runtime, session):
    candidates = set()
    codex_session = os.environ.get("CODEX_THREAD_ID")
    if runtime == "claude":
        candidates = registered(session)
    elif codex_session and codex_session.lower() != session:
        return {"process": None, "surface": None, "workspace": None}
    elif os.environ.get("CMUX_CODEX_PID", "").isdigit():
        candidates.add(int(os.environ["CMUX_CODEX_PID"]))
    pid = os.getppid()
    process = None
    for _ in range(32):
        item = ps(pid)
        if not item or pid <= 1:
            break
        if pid in candidates or (runtime == "codex" and codex_session == session and
                                 Path(item["command"]).name == "codex"):
            process = item
            break
        pid = item["ppid"]
    surface = os.environ.get("CMUX_SURFACE_ID")
    workspace = os.environ.get("CMUX_WORKSPACE_ID")
    if surface and workspace:
        surface, workspace = sid(surface), sid(workspace)
    return {"process": process, "surface": surface, "workspace": workspace}


def register(runtime, parent, successor):
    parent, successor = sid(parent), sid(successor)
    if parent == successor:
        raise ValueError("a successor must differ from its predecessor")
    path = root(runtime) / f"{parent}.json"
    if path.exists():
        saved = json.loads(path.read_text())
        if saved.get("ready"):
            raise ValueError("this predecessor has already handed off")
    target = binding(runtime, parent)
    if runtime == "claude" and target["surface"] and not target["process"]:
        # A succession that the shell put in the background has no way up to its session, so the registry names it.
        # close_target still compares the process with the recorded surface before it closes anything.
        live = [item for item in map(ps, registered(parent)) if item]
        target["process"] = live[0] if len(live) == 1 else None
    write(path, {"parent": parent, "successor": successor, "target": target,
                 "ready": False, "closed": False})
    write(root(runtime) / f"{successor}.parent", {"parent": parent})


def cmux(*args):
    return subprocess.run(["cmux", *args], check=True, capture_output=True, text=True, timeout=5).stdout


def terminal_workspace(target):
    tree = json.loads(cmux("--json", "--id-format", "uuids", "tree", "--workspace", target["workspace"]))
    return next((workspace for window in tree.get("windows", []) for workspace in window.get("workspaces", [])
                 if workspace["id"].lower() == target["workspace"]), {})


def terminal_surfaces(target):
    return [surface for pane in terminal_workspace(target).get("panes", []) for surface in pane.get("surfaces", [])]


def move_pin(target):
    """cmux refuses to close a pinned workspace. The pin marks the lane, so it goes on to the successor."""
    if not terminal_workspace(target).get("pinned"):
        return
    if target.get("successor_workspace"):
        cmux("workspace-action", "--workspace", target["successor_workspace"], "--action", "pin")
    cmux("workspace-action", "--workspace", target["workspace"], "--action", "unpin")


def close_target(target):
    process = target.get("process")
    if not process or not same_process(process):
        return False
    if target.get("surface"):
        surfaces = terminal_surfaces(target)
        if not any(surface["id"].lower() == target["surface"] and
                   surface.get("tty") == process["tty"] and process["tty"] != "??"
                   for surface in surfaces):
            raise RuntimeError("predecessor process no longer belongs to its recorded cmux surface")
        if len(surfaces) == 1:
            move_pin(target)
            cmux("workspace", "close", target["workspace"], "--force")
        else:
            cmux("close-surface", "--surface", target["surface"], "--workspace", target["workspace"], "--force")
    # A closed terminal may leave a process that ignores SIGHUP.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not same_process(process):
            return True
        os.kill(process["pid"], sig)
        for _ in range(10):
            if not same_process(process):
                return True
            time.sleep(0.1)
    raise RuntimeError("predecessor process did not exit")


def retire(runtime, parent):
    path = root(runtime) / f"{sid(parent)}.json"
    with path.with_suffix(".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        saved = json.loads(path.read_text())
        if not saved.get("ready") or saved.get("closed"):
            return
        try:
            successor = saved.get("successor_target", {}).get("workspace")
            saved["closed"] = close_target({**saved["target"], "successor_workspace": successor})
            if not saved["closed"]:
                saved["error"] = "predecessor process unavailable; terminal left untouched"
            else:
                saved.pop("error", None)
            # The process is stopped or gone for good, so the successor's hook has nothing left to retry.
            (root(runtime) / f"{saved['successor']}.parent").unlink(missing_ok=True)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            saved["error"] = str(error)
        write(path, saved)


def launch_retirement(runtime, parent, target=None):
    directory = root(runtime)
    with (directory / f"{parent}.log").open("a") as log:
        command = (["close", runtime, json.dumps(target)] if target else ["retire", runtime, parent])
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *command],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)


def hook(runtime, event):
    if any(os.environ.get(key) == "1" for key in ("LEX_CLAUDE_DISABLE", "LEX_CLAUDE_HANDOFF_DISABLE")):
        return {}
    session = sid(event["session_id"])
    directory = root(runtime)
    parent_path = directory / f"{session}.parent"
    try:
        parent = json.loads(parent_path.read_text())["parent"]
    except FileNotFoundError:  # no predecessor, or a parallel call has just seen the handover end
        parent = None
    if parent:
        path = directory / f"{parent}.json"
        saved = json.loads(path.read_text())
        target = saved["target"]
        if saved["closed"] or not target["process"]:
            parent_path.unlink(missing_ok=True)  # nothing is left to retire
            parent = None
    if parent:
        current = binding(runtime, session)
        # Verification subprocesses inherit the parent's terminal. Only a live
        # resume in another process and surface acknowledges the handover.
        if (saved["successor"] == session and current["process"] and
                current["process"]["pid"] != target["process"]["pid"] and
                (not target["surface"] or (current["surface"] and current["surface"] != target["surface"]))):
            if not saved["ready"]:
                saved["ready"] = True
                saved["successor_target"] = current
                write(path, saved)
            launch_retirement(runtime, parent)
    path = directory / f"{session}.json"
    if path.exists():
        saved = json.loads(path.read_text())
        if saved.get("ready"):
            reason = f"Session retired. Verified successor: {saved['successor']}. Do not resume work here."
            current = binding(runtime, session)
            successor = saved.get("successor_target", {})
            if (current["process"] and current["surface"] != successor.get("surface") and
                    current["process"]["pid"] != successor.get("process", {}).get("pid")):
                launch_retirement(runtime, session, {**current, "successor_workspace": successor.get("workspace")})
            if event.get("hook_event_name") == "PreToolUse":
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                        "permissionDecision": "deny", "permissionDecisionReason": reason}}
            return {"continue": False, "stopReason": reason}
    return {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("hook", "register", "retire", "close"))
    parser.add_argument("runtime", choices=("claude", "codex"))
    parser.add_argument("ids", nargs="*")
    args = parser.parse_args()
    if args.command == "hook":
        print(json.dumps(hook(args.runtime, json.load(sys.stdin))))
    elif args.command == "register":
        register(args.runtime, *args.ids)
    elif args.command == "retire":
        retire(args.runtime, *args.ids)
    else:
        close_target(json.loads(args.ids[0]))


if __name__ == "__main__":
    main()
