#!/usr/bin/env python3
"""Live repro driver for the room queue (design room-interrupts r1 section 7, r2 MED 5).

  room-inbox-ping.py send   --name NAME --repo DIR --out DIR --tag TAG [--count 100] [--spacing 2] [--room-sh PATH]
  room-inbox-ping.py report --name NAME --out DIR --tag TAG

LEX_CLAUDE_ROOM_DIR must be set to a temp dir (the target session needs the same value).
Per ping, just before sending, it reads the target's status from its session file
and checks its transcript for a Bash `sleep` tool_use without a tool_result, then
appends "ping id, time (epoch ms), status, sleep running, send seconds" to
OUT/pings.tsv. It sends with room.sh to the target only.
"""
import argparse, datetime, glob, json, os, subprocess, sys, time

HOME = os.path.expanduser("~")
DEFAULT_ROOM_SH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "room.sh")
INTERRUPT = "[Request interrupted by user for tool use]"


def session(name):
    for f in glob.glob(HOME + "/.claude*/sessions/*.json"):
        try:
            d = json.load(open(f))
        except (OSError, ValueError):
            continue
        if d.get("name") == name and d.get("kind") == "interactive":
            return f, d
    sys.exit("no live interactive session named " + name)


def transcript(f, sid):
    acct = os.path.dirname(os.path.dirname(f))
    hits = glob.glob("%s/projects/*/%s.jsonl" % (acct, sid)) + glob.glob("%s/projects/*/%s.jsonl" % (acct, sid.lower()))
    return hits[0] if hits else None


def rows(path):
    for line in open(path, errors="replace"):
        try:
            yield json.loads(line)
        except ValueError:
            continue


def sleep_running(path):
    """True when a Bash `sleep` tool_use has no tool_result yet."""
    open_ids = {}
    for r in rows(path):
        c = (r.get("message") or {}).get("content")
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == "Bash" and "sleep" in str((b.get("input") or {}).get("command", "")):
                open_ids[b["id"]] = 1
            elif b.get("type") == "tool_result":
                open_ids.pop(b.get("tool_use_id"), None)
    return bool(open_ids)


def ms(ts):
    return int(datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)


def send(a):
    if not os.environ.get("LEX_CLAUDE_ROOM_DIR"):
        sys.exit("set LEX_CLAUDE_ROOM_DIR to a temp dir")
    f, d = session(a.name)
    sid = d["sessionId"]
    tr = transcript(f, sid)
    os.makedirs(a.out, exist_ok=True)
    tsv = os.path.join(a.out, "pings.tsv")
    if not os.path.exists(tsv):
        open(tsv, "w").write("ping\ttime_ms\tstatus\tsleep_running\tsend_s\troom_out\n")
    t0 = time.time()
    for i in range(1, a.count + 1):
        pid = "%s-%03d" % (a.tag, i)
        wait = t0 + (i - 1) * a.spacing - time.time()
        if wait > 0:
            time.sleep(wait)
        status = json.load(open(f)).get("status", "")
        t = int(time.time() * 1000)
        running = sleep_running(tr) if tr else False
        s = time.time()
        p = subprocess.run(["bash", a.room_sh, "room", "--to", a.name, "--wait", "0", "ping " + pid + ", reply pong"],
                           cwd=a.repo, capture_output=True, text=True)
        out = (p.stdout + p.stderr).strip().replace("\n", " | ")
        with open(tsv, "a") as fh:
            fh.write("%s\t%d\t%s\t%d\t%.2f\t%s\n" % (pid, t, status, running, time.time() - s, out[:120]))


def report(a):
    f, d = session(a.name)
    tr = transcript(f, d["sessionId"])
    pings = [l.rstrip("\n").split("\t") for l in open(os.path.join(a.out, "pings.tsv"))][1:]
    busy = [p for p in pings if p[2] == "busy" and p[3] == "1"]
    print("pings", len(pings), "busy+sleep", len(busy), "statuses", {s: sum(1 for p in pings if p[2] == s) for s in {p[2] for p in pings}})
    all_rows = list(rows(tr))
    cuts = [(ms(r["timestamp"]), r["timestamp"]) for r in all_rows if INTERRUPT in json.dumps(r) and r.get("timestamp")]
    # A delivery is one of: a hook's additionalContext, a queued paste, a typed user row.
    # A Stop-hook block also writes a hook_blocking_error and a system row for the same text: not counted.
    seen, open_sleep, sleeps_done, late = {}, set(), 0, []
    for r in all_rows:
        c = (r.get("message") or {}).get("content")
        for b in c if isinstance(c, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == "Bash" and "sleep" in str((b.get("input") or {}).get("command", "")):
                open_sleep.add(b["id"])
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in open_sleep:
                open_sleep.discard(b["tool_use_id"])
                sleeps_done += 1
        at = (r.get("attachment") or {}).get("type")
        primary = at in ("hook_additional_context", "queued_command") or (r.get("type") == "user" and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in (c if isinstance(c, list) else [])))
        if not primary:
            continue
        js = json.dumps(r)
        for p in pings:
            if p[0] in js:
                seen[p[0]] = seen.get(p[0], 0) + 1
                if open_sleep or sleeps_done == 0:
                    late.append(p[0])
    print("deliveries while a sleep was still running or before the first sleep result:", len(late), late[:10])
    for t, ts in cuts:
        near = [p for p in pings if 0 <= t - int(p[1]) <= 5000]
        print("interrupt", ts, "after ping", near[-1][0] if near else "none within 5 s", "(%d ms)" % (t - int(near[-1][1])) if near else "")
    print("interrupt rows", len(cuts), "interrupts after a busy ping", sum(1 for t, _ in cuts if any(0 <= t - int(p[1]) <= 5000 for p in busy)))
    print("ping ids found once", sum(1 for p in pings if seen.get(p[0]) == 1), "not found", [p[0] for p in pings if p[0] not in seen][:10], "more than once", [p[0] for p in pings if seen.get(p[0], 0) > 1][:10])


ap = argparse.ArgumentParser()
sub = ap.add_subparsers(dest="cmd", required=True)
for n in ("send", "report"):
    s = sub.add_parser(n)
    s.add_argument("--name", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--tag", required=True)
    if n == "send":
        s.add_argument("--repo", required=True)
        s.add_argument("--count", type=int, default=100)
        s.add_argument("--spacing", type=float, default=2)
        s.add_argument("--room-sh", default=os.path.abspath(DEFAULT_ROOM_SH))
a = ap.parse_args()
{"send": send, "report": report}[a.cmd](a)
