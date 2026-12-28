#!/usr/bin/env python3
"""Wind a team repo's lanes down before a focused session (team/TEAM.md, Closing).

  lc winddown [--keep NAME]... [--quote TEXT]   message every live lane to finish and file its close
  lc winddown status                            per recorded lane: close request, verdict, live; then the doc checks
  lc winddown close NAME|--all [--dry-run]      close lanes whose close verdict is PASS
  lc winddown idle [MINUTES]                    the lanes that look finished: idle for MINUTES (default 20)

The message goes out as one room line (lc say --to) to every live Claude and
Codex session of the repo except the gate, the memory lane, the caller and each
--keep name. The gate and the memory lane are found by role (lc team role), by
the gate's GATE_SURFACE, and by a workspace title with the word gate or memory.
A lane that is not live in the room is listed as not delivered.

State: <git common dir>/lc-team/winddown.json, one entry per lane: name, session
id, pid, cmux workspace and surface. A close request is the lane's when its
"Lane:" line names one of the lane's session ids (the recorded one or a
successor's, state/lineage), or when its close id holds the first 8 characters
of one of them, any case. The verdict is the last "<close id>: PASS|FIX|REJECT"
line in verdicts.md.

status ends with the docs a wind-down brings up to date: the entries over their
cap (lc team doc-limits) and the facts that no longer hold on this machine (lc
team drift: evidence paths, worktrees, gate ids). It names the command for the
checks that read GitHub, Jira and the transcripts.

close sends /exit and Enter to a live lane, waits for its process to end, then
closes its recorded workspace with --force. A lane no longer live gets
close-workspace without --force. Skipped, with the reason: no PASS, a gate or
memory role, the caller, a workspace that holds another live session, a prompt
with text in it, a lane that moved to another workspace.

idle reads only. It prints name, session id, minutes idle and the newest gate
request (or -) and what it waits for by its marks in the room (or -), of each
Claude lane that has no open gate request, no claim and
no run of its own: Claude Code calls a session with a command or subagent in
the background shell or busy, never idle. The gate, the memory lane and the
leads are left out. A Codex session keeps no idle state that can be read, so
its line has - for the minutes. The leash runs it (gate/leash.sh).
"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.realpath(__file__))
ROOM_SH = os.path.join(os.path.dirname(HERE), "room.sh")
ROOM_IRC = os.path.join(os.path.dirname(HERE), "room-irc.py")
ROOM_LIB = os.path.join(os.path.dirname(HERE), "room-lib.sh")
sys.path.insert(0, HERE)
import claim  # noqa: E402
import team  # noqa: E402

EXIT_WAIT_S = 20
IDLE_MIN = 20
VERDICT = re.compile(r"^(close-[^ :]+)(?: [0-9a-f]+)?: (PASS|FIX|REJECT)")
# The leash finds the memory lane by its workspace title too: a stale role file must not let one through.
ROLE_TITLE = re.compile(r"\b(gate|memory)\b", re.I)
LANE_LINE = re.compile(r"^[-* ]*Lane: *\S+ +([0-9A-Fa-f-]{36})")

TEXT = (
    "Need: wind-down, run by {sender} (lc winddown). "
    "Finish the item in flight to a real end state: landed, or live with its acceptance. "
    "Put every later item back on an open TODO line (Dropped: <item> wind-down). "
    "Release your claims. "
    "File your close request with the gate (team/TEAM.md, Closing). "
    "Start no new work. "
    "Reply in one line with what is in flight and the expected close."
)


def die(msg, code=1):
    print(f"winddown: {msg}", file=sys.stderr)
    sys.exit(code)


def message(sender, quote=""):
    text = TEXT.format(sender=sender)
    return text + (f'\n\nOwner\'s line, relayed verbatim by {sender}: "{quote}"' if quote else "")


def state_path():
    d = team.state_dir()
    if not d:
        die("not in a git repo")
    return os.path.join(d, "winddown.json")


def load():
    try:
        with open(state_path()) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"lanes": []}


def save(state):
    path = state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, path)


def gate_dir():
    return os.environ.get("GATE_DIR") or team.gate_dir()


def protected(roles=("gate", "memory")):
    """Session ids (upper case) with one of the roles in this repo, by default the gate's and the memory lane's."""
    d = os.path.join(team.state_dir(), "roles")
    out = set()
    for sid in os.listdir(d) if os.path.isdir(d) else []:
        with open(os.path.join(d, sid)) as f:
            if f.read().strip() in roles:
                out.add(sid.upper())
    return out


def caller():
    """Session id of the Claude or Codex session this runs under, '' outside one."""
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            return claim.holder(False)["session"].upper()
    except SystemExit:
        return ""


def gate_surface():
    try:
        with open(os.path.join(gate_dir(), "GATE_SURFACE")) as f:
            return f.read().strip()
    except OSError:
        return ""


def room(*args, check=True):
    r = subprocess.run(["bash", ROOM_SH, *args], capture_output=True, text=True, timeout=120)
    if check and r.returncode != 0:
        die(f"room.sh {args[0]} failed: {r.stderr.strip()}")
    return r


def rows(cmd):
    """Live sessions from room.sh: dicts with name, pid, cwd, surface, session (Codex: codex-<pid>)."""
    out = []
    for line in room(cmd).stdout.splitlines():
        f = line.split("\t")
        if len(f) < 5 or not f[1]:
            continue
        out.append({"name": f[0], "pid": int(f[1]), "cwd": f[2], "surface": f[3],
                    "session": (f[4] or f"codex-{f[1]}").upper()})
    return out


def workspaces():
    """surface ref -> (workspace uuid, workspace ref, title), from the cmux tree."""
    r = subprocess.run(["cmux", "--json", "--id-format", "both", "tree", "--all"],
                       capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        die(f"cmux tree failed: {r.stderr.strip()}")
    out = {}
    for w in json.loads(r.stdout).get("windows", []):
        for ws in w.get("workspaces", []):
            for p in ws.get("panes", []):
                for s in p.get("surfaces", []):
                    out[s["ref"]] = (ws["id"], ws["ref"], ws.get("title", ""))
    return out


def select(lanes, keep, skip_sessions, skip_names, skip_surface):
    """The lanes to wind down, and (name, reason) for each left out."""
    picked, left = [], []
    for r in lanes:
        if r["session"] in skip_sessions:
            left.append((r["name"], "gate, memory lane or caller"))
        elif r["name"] in skip_names:
            left.append((r["name"], "shares a name with the gate or the memory lane"))
        elif skip_surface and r["surface"] == skip_surface:
            left.append((r["name"], "the gate's surface"))
        elif ROLE_TITLE.search(r.get("title", "")):
            left.append((r["name"], "workspace title names the gate or the memory lane"))
        elif r["name"] in keep:
            left.append((r["name"], "--keep"))
        else:
            picked.append(r)
    return picked, left


def start(argv):
    keep, quote = set(), ""
    while argv:
        if argv[0] == "--keep" and len(argv) > 1:
            keep.add(argv[1])
            argv = argv[2:]
        elif argv[0] == "--quote" and len(argv) > 1:
            quote = argv[1]
            argv = argv[2:]
        else:
            die(f"unknown argument {argv[0]}: lc winddown [--keep NAME]... [--quote TEXT]")
    if not team.is_on():
        die("team mode is off in this repo (lc team on)")
    me = caller()
    skip = protected() | ({me} if me else set())
    skip_names = set(team.who("gate")) | set(team.who("memory"))
    ws = workspaces()
    lanes = [{**r, "title": ws.get(r["surface"], ("", "", ""))[2]} for r in rows("__lanes")]
    picked, left = select(lanes, keep, skip, skip_names, gate_surface())
    for name, why in left:
        print(f"skip {name}: {why}")
    if not picked:
        print("no lane to wind down")
        return 0
    for name in keep - {r["name"] for r in picked} - {n for n, _ in left}:
        print(f"--keep {name}: no live lane by that name")

    sender = room("__sender").stdout.strip() or "a script"
    text = message(sender, quote)
    args = ["python3", ROOM_IRC, "say"]
    for r in picked:
        args += ["--to", r["name"]]
    out = subprocess.run(args + [text], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    print(out.stdout.rstrip())
    if out.returncode != 0:
        die(f"lc say failed: {out.stderr.strip()}")
    m = re.search(r"\((e[0-9a-f]+)\)", out.stdout)
    room_id = m.group(1) if m else ""
    m = re.search(r"^to: (.*?)(?:; not live: .*)?$", out.stdout, re.M)
    reached = set(m.group(1).split(", ")) if m else set()

    state = load()
    by_session = {e["session"]: e for e in state["lanes"]}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print()
    for r in picked:
        via = "room" if r["name"] in reached else "not delivered"
        w = ws.get(r["surface"], ("", "", ""))
        by_session[r["session"]] = {**r, "workspace": w[0], "workspace_ref": w[1], "title": w[2],
                                    "via": via, "room": room_id, "sent": now, "closed": False}
        print(f"{r['name']}\t{r['session']}\t{w[1] or 'no workspace'}\t{via}")
    state["lanes"] = list(by_session.values())
    save(state)
    print(f"\nrecorded in {state_path()}. Next: lc winddown status")
    return 0


def sessions_of(lane):
    """The lane's recorded session id and every successor's."""
    return claim.successors(lane["session"])


def requests(gdir):
    """[(close id, where, Lane session id upper)] from the gate's queue/ and done/."""
    out = []
    for where in ("queue", "done"):
        d = os.path.join(gdir, where)
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if not (fn.startswith("close-") and fn.endswith(".md")):
                continue
            sid = ""
            with open(os.path.join(d, fn)) as f:
                for line in f:
                    m = LANE_LINE.match(line)
                    if m:
                        sid = m.group(1).upper()
                        break
            out.append((fn[:-3], where, sid))
    return out


def verdicts(gdir):
    """[(close id, word)] in file order."""
    try:
        with open(os.path.join(gdir, "verdicts.md")) as f:
            return [m.groups() for m in map(VERDICT.match, f) if m]
    except FileNotFoundError:
        return []


def mine(close_id, lane_sid, ids):
    return lane_sid in ids or any(len(s) >= 8 and s[:8].lower() in close_id.lower() for s in ids if not s.startswith("CODEX-"))


def close_state(lane, reqs, words):
    """(filed: 'queue/<id>' | 'done/<id>' | '', verdict line: '<id>: WORD' | '', word)."""
    ids = sessions_of(lane)
    filed = [(cid, where) for cid, where, sid in reqs if mine(cid, sid, ids)]
    mine_ids = {cid for cid, _ in filed} | {cid for cid, _ in words if mine(cid, "", ids)}
    last = [(cid, w) for cid, w in words if cid in mine_ids]
    filed_s = ", ".join(f"{where}/{cid}" for cid, where in filed)
    if last:
        return filed_s, f"{last[-1][0]}: {last[-1][1]}", last[-1][1]
    return filed_s, "", ""


def session_files():
    import glob
    for f in glob.glob(os.path.expanduser("~/.claude*/sessions/*.json")):
        try:
            with open(f) as fh:
                d, _ = json.JSONDecoder().raw_decode(fh.read())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("sessionId"):
            yield d


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def live(lane):
    """(pid, name) of the live session holding the lane (it or a successor), else (0, '')."""
    if lane["session"].startswith("CODEX-"):
        return (lane["pid"], lane["name"]) if alive(lane["pid"]) and claim.started(lane["pid"]) else (0, "")
    ids = sessions_of(lane)
    for d in session_files():
        if d["sessionId"].upper() in ids and d.get("kind", "interactive") == "interactive" and alive(d.get("pid")):
            return d["pid"], d.get("name") or lane["name"]
    return 0, ""


def status(argv):
    if argv:
        die("status takes no argument")
    state, gdir = load(), gate_dir()
    if not state["lanes"]:
        print(f"no wind-down recorded in {state_path()}")
        doc_checks()
        return 0
    reqs, words = requests(gdir), verdicts(gdir)
    for lane in state["lanes"]:
        filed, verdict, _ = close_state(lane, reqs, words)
        pid, now_name = live(lane)
        name = lane["name"] + (f" (now {now_name})" if now_name and now_name != lane["name"] else "")
        alive_s = "closed" if lane.get("closed") else "live" if pid else "not live"
        print(f"{name}\t{lane['session'][:8]}\t{lane.get('workspace_ref') or '-'}\t"
              f"close: {filed or 'not filed'}\tverdict: {verdict or '-'}\t{alive_s}")
    doc_checks()
    return 0


LOCAL_DRIFT = ["evidence", "worktree", "gate"]


def doc_checks():
    """The doc lines a wind-down fixes or assigns (team/TEAM.md, Reading budget)."""
    import drift
    over = team.doc_limits()
    print(f"\ndocs: entries over their cap: {len(over)} (lc team doc-limits)")
    if not (team.config().get("drift") or {}).get("docs"):
        return
    found, failed = drift.run(LOCAL_DRIFT)
    counts = ", ".join(f"{sum(f': {k}: ' in line for line in found)} {k}" for k in LOCAL_DRIFT)
    print(f"docs: drift {counts} (lc team drift --only {','.join(LOCAL_DRIFT)})")
    for line in failed:
        print(f"docs: drift could not run {line}")
    print("docs: run lc team drift --only pr,jira,source for GitHub, Jira and the owner's source dates")


def screen_free(surface):
    r = subprocess.run(["bash", "-c", '. "$1"; prompt_free "$2" || { echo "$prompt_why"; exit 1; }', "_", ROOM_LIB, surface],
                       capture_output=True, text=True, timeout=30)
    return r.returncode == 0, r.stdout.strip()


def cmux(*args):
    return subprocess.run(["cmux", *args], capture_output=True, text=True, timeout=15)


def close_one(lane, word, me, prot, live_rows, ws, dry):
    """Close one recorded lane; returns the line to print."""
    name = lane["name"]
    if lane.get("closed"):
        return f"skip {name}: already closed"
    if lane["session"] in prot or sessions_of(lane) & prot:
        return f"skip {name}: holds the gate or memory role"
    if me and me in sessions_of(lane):
        return f"skip {name}: the caller"
    if word != "PASS":
        return f"skip {name}: close verdict {word or 'none'}, not PASS"
    wid = lane.get("workspace")
    if not wid or wid not in {w[0] for w in ws.values()}:
        return f"skip {name}: recorded workspace {lane.get('workspace_ref') or '-'} is gone"
    pid, _ = live(lane)
    here = [r for r in live_rows if ws.get(r["surface"], ("",))[0] == wid]
    others = [r for r in here if r["pid"] != pid]
    if others:
        return f"skip {name}: workspace {lane['workspace_ref']} also holds {', '.join(r['name'] for r in others)}"
    surface = ""
    if pid:
        row = next((r for r in live_rows if r["pid"] == pid), None)
        if not row or ws.get(row["surface"], ("",))[0] != wid:
            return f"skip {name}: the live session is not in the recorded workspace {lane['workspace_ref']}"
        surface = row["surface"]
    if dry:
        return f"would close {name}: {'/exit, then ' if pid else ''}close-workspace {lane['workspace_ref']}"
    if pid:
        free, why = screen_free(surface)
        if not free:
            return f"skip {name}: prompt not free ({why})"
        if cmux("send", "--workspace", wid, "--surface", surface, "/exit").returncode or \
                cmux("send-key", "--workspace", wid, "--surface", surface, "Enter").returncode:
            return f"skip {name}: /exit not sent"
        deadline = time.monotonic() + EXIT_WAIT_S
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(1)
        if alive(pid):
            return f"skip {name}: pid {pid} still runs {EXIT_WAIT_S} s after /exit, workspace left open"
        r = cmux("close-workspace", "--workspace", wid, "--force")
    else:
        r = cmux("close-workspace", "--workspace", wid)
    if r.returncode:
        return f"FAIL {name}: close-workspace {lane['workspace_ref']}: {(r.stderr or r.stdout).strip()}"
    lane["closed"] = True
    return f"closed {name} ({lane['workspace_ref']})"


def close(argv):
    dry = "--dry-run" in argv
    argv = [a for a in argv if a != "--dry-run"]
    if len(argv) != 1:
        die("close NAME|--all [--dry-run]")
    state, gdir = load(), gate_dir()
    lanes = state["lanes"] if argv[0] == "--all" else \
        [e for e in state["lanes"] if argv[0] in (e["name"], live(e)[1])]
    if not lanes:
        die(f"no recorded lane named {argv[0]} (lc winddown status)")
    reqs, words = requests(gdir), verdicts(gdir)
    me, prot = caller(), protected()
    need_cmux = any(close_state(e, reqs, words)[2] == "PASS" and not e.get("closed") for e in lanes)
    live_rows = rows("__live") if need_cmux else []
    ws = workspaces() if need_cmux else {}
    for lane in lanes:
        print(close_one(lane, close_state(lane, reqs, words)[2], me, prot, live_rows, ws, dry))
        if not dry:
            save(state)
    return 0


def filed(gdir, where, since=0.0):
    """{Lane session id upper: its newest request id} of the requests in queue/ or done/ filed after `since`."""
    out = {}
    d = os.path.join(gdir, where)
    files = [e for e in os.scandir(d) if e.name.endswith(".md")] if os.path.isdir(d) else []
    for mtime, name, path in sorted((e.stat().st_mtime, e.name, e.path) for e in files):
        if mtime < since:
            continue
        with open(path) as f:
            m = next(filter(None, map(LANE_LINE.match, f)), None)
        if m:
            out[m.group(1).upper()] = name[:-3]
    return out


def waits():
    """{session id upper: the topics its Waiting: or Need: Lex stands on} from the room's state (room-irc.py, save)."""
    path = os.path.join(os.environ.get("LC_IRC_STATE") or os.path.expanduser("~/.claude/lex-claude/state/irc"), "room.json")
    try:
        with open(path) as f:
            marks = json.load(f)["status"]
    except FileNotFoundError:
        return {}
    return {sid.upper(): sorted(t for t, v in topics.items() if v[0] != "using") for sid, topics in marks.items()}


def idle(argv):
    if len(argv) > 1 or argv and not argv[0].isdigit():
        die("idle [MINUTES]")
    bound = int(argv[0]) if argv else IDLE_MIN
    gdir = gate_dir()
    directory, test = claim.claims_dir()
    out = subprocess.run(["git", "worktree", "list", "--porcelain"], capture_output=True, text=True, check=True).stdout
    roots = [os.path.realpath(line[9:]) for line in out.splitlines() if line.startswith("worktree ")]
    # A request or a claim of a session that handed over is its successor's.
    names = [f for f in os.listdir(directory) if not f.startswith(".")] if os.path.isdir(directory) else []
    holders = {r["session"].upper() for r in (claim.read(directory, n) for n in names) if r} | set(filed(gdir, "queue"))
    skip = protected(("gate", "memory", "picard", "lead")).union(*(claim.successors(s) for s in holders))
    found = []
    for d in claim.sessions(test):
        cwd, since, sid = os.path.realpath(d.get("cwd") or "/"), d.get("statusUpdatedAt"), d["sessionId"].upper()
        if (d.get("kind", "interactive") != "interactive" or d.get("status") != "idle" or not since or sid in skip
                or not any(cwd == r or cwd.startswith(r + "/") for r in roots) or not alive(d.get("pid"))):
            continue
        minutes = int((time.time() - since / 1000) // 60)
        if minutes >= bound:
            found.append((d.get("name") or sid[:8], sid, minutes, d.get("startedAt", 0) / 1000))
    last = filed(gdir, "done", min(f[3] for f in found)) if found else {}
    lanes, marks = rows("__lanes"), waits()
    titles = {}
    if found:
        ws = workspaces()
        titles = {r["session"]: ws.get(r["surface"], ("", "", ""))[2] for r in lanes}
    for name, sid, minutes, _ in sorted(found):
        if not ROLE_TITLE.search(titles.get(sid, "")):
            print(f"{name}\t{sid}\t{minutes}\t{last.get(sid, '-')}\t{', '.join(marks.get(sid, [])) or '-'}")
    for r in lanes:
        if r["session"].startswith("CODEX-"):
            print(f"{r['name']}\t{r['session']}\t-\t-\t-")
    return 0


def main(argv):
    if argv and argv[0] in ("-h", "--help", "help"):
        print(__doc__.split("\n\n")[1])
        return 0
    if argv and argv[0] == "status":
        return status(argv[1:])
    if argv and argv[0] == "close":
        return close(argv[1:])
    if argv and argv[0] == "idle":
        return idle(argv[1:])
    return start(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]) or 0)
