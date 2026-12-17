#!/usr/bin/env python3
"""PreToolUse hook: in a team repo, refuse a session's first change until it has
read TEAM.md and the repo's first reads in full (team/TEAM.md, Standard).

A change is an Edit, Write, NotebookEdit, Agent or SendMessage call, or a Bash
call that runs `lc gate file` or `lc say`. A file counts as read when the
session's transcript holds Read results that cover every line of it, or the
SessionStart hook loaded it whole. A first read named "docs/X.md (Section)"
needs only the lines of its "## Section". Once every read is found, a marker in
the repo's lc-team/ state skips the scan for the rest of the session.
Subagents and other repos pass. Fail-open: any error leaves the call unchanged.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import team  # noqa: E402

CHANGE_TOOLS = {"Edit", "Write", "NotebookEdit", "Agent", "SendMessage"}
BASH_CHANGE = re.compile(r"(^|[;&|(\s])(lc|lex-claude)\s+(gate\s+file|say)\b")


def wanted(data):
    tool = data.get("tool_name") or ""
    if tool in CHANGE_TOOLS:
        return True
    if tool == "Bash":
        return bool(BASH_CHANGE.search((data.get("tool_input") or {}).get("command") or ""))
    return False


def required(cwd):
    """(label, path suffix, (first, last) line range or None for the whole file)."""
    top = team.git("rev-parse", "--show-toplevel", cwd=cwd)
    out = [("TEAM.md", os.path.realpath(team.TEAM_MD), None)]
    for entry in team.config(cwd).get("firstReads") or []:
        m = re.match(r"^(\S+)\s+\((.+)\)$", entry.strip())
        rel, section = (m.group(1), m.group(2)) if m else (entry.strip(), None)
        span = None
        if section:
            lines = open(os.path.join(top, rel)).read().split("\n")
            start = next(i for i, ln in enumerate(lines, 1) if ln.strip() == f"## {section}")
            end = next((i - 1 for i, ln in enumerate(lines, 1) if i > start and ln.startswith("## ")), len(lines))
            span = (start, end)
        out.append((entry.strip(), "/" + rel, span))
    return out


def covered(intervals, first, last):
    need = first
    for a, b in sorted(intervals):
        if a > need:
            return False
        need = max(need, b + 1)
        if need > last:
            return True
    return need > last


def missing(transcript, reqs):
    reads, injected = {}, ""
    with open(transcript) as f:
        for line in f:
            if '"toolUseResult"' not in line and '"hook_success"' not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            att = rec.get("attachment") or {}
            if att.get("hookEvent") == "SessionStart":
                injected += str(att.get("content") or "")
            res = rec.get("toolUseResult")
            if isinstance(res, dict) and res.get("type") == "text" and isinstance(res.get("file"), dict):
                fl = res["file"]
                path = os.path.realpath(fl.get("filePath") or "")
                start, num, total = fl.get("startLine") or 1, fl.get("numLines") or 0, fl.get("totalLines") or 0
                entry = reads.setdefault(path, {"spans": [], "total": 0})
                entry["spans"].append((start, start + num - 1))
                entry["total"] = max(entry["total"], total)
    out = []
    for label, suffix, span in reqs:
        rel = suffix.lstrip("/")
        if span is None and f"===== {rel} =====\n" in injected:
            continue
        ok = False
        for path, entry in reads.items():
            if not (path == suffix or path.endswith(suffix)):
                continue
            # totalLines counts the empty string after the last newline.
            first, last = span or (1, max(entry["total"] - 1, 1))
            if covered(entry["spans"], first, last):
                ok = True
                break
        if not ok:
            out.append(label)
    return out


def main():
    data = json.load(sys.stdin)
    if data.get("agent_id") or not wanted(data):
        return
    cwd = data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or "."
    if not team.is_on(cwd):
        return
    sid = data.get("session_id") or ""
    mark = os.path.join(team.state_dir(cwd), "first-reads", sid) if sid else ""
    if mark and os.path.exists(mark):
        return
    transcript = data.get("transcript_path") or ""
    if not os.path.isfile(transcript):
        return
    gaps = missing(transcript, required(cwd))
    if not gaps:
        if mark:
            os.makedirs(os.path.dirname(mark), exist_ok=True)
            open(mark, "w").close()
        return
    reason = ("First reads first (team/TEAM.md, Standard; owner 2026-12-17). This session has not read in full, "
              "with the Read tool: " + "; ".join(gaps) + ". Read each one whole (offset and limit chunks that "
              "cover every line count), then retry this call.")
    json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": reason}}, sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"first-reads-guard: {e}", file=sys.stderr)
