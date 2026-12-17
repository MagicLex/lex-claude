#!/usr/bin/env python3
"""PreToolUse hook: in a team repo, refuse a session's first change until it has
read TEAM.md and the repo's first reads in full (team/TEAM.md, Standard).

A change is an Edit, Write, NotebookEdit, Agent or SendMessage call, or a Bash
call that runs `lc gate file` or `lc say`. A file counts as read when the
session's transcript holds Read results that cover every line of it, or the
SessionStart hook loaded it whole. A first read named "docs/X.md (Section)"
needs only the lines of its "## Section". Once every read is found, a marker in
the repo's lc-team/ state skips the scan for the rest of the session.
A Read that takes the whole of a doc whose first read is one section is refused
too, at any time: such a doc can fill a session's context on its own.
Subagents and other repos pass. Fail-open: any error leaves the call unchanged.
"""
import json
import os
import re
import subprocess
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
    return [("TEAM.md", os.path.realpath(team.TEAM_MD), None)] + [
        (entry, "/" + rel, span) for entry, rel, _, span in team.first_reads(cwd)]


def common_dir(path):
    r = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    return r.stdout.strip()


def whole_read(cwd, tool_input):
    """Why a Read of a whole doc whose first read is one section is refused, else None."""
    path = os.path.realpath(os.path.join(cwd, tool_input.get("file_path") or ""))
    for entry in team.config(cwd).get("firstReads") or []:
        m = re.match(r"^(\S+)\s+\((.+)\)$", entry.strip())
        if not m or not path.endswith("/" + m.group(1)) or common_dir(os.path.dirname(path)) != common_dir(cwd):
            continue
        rel, section = m.groups()
        start, end = team.section_span(path, section)
        with open(path, encoding="utf-8") as f:
            total = f.read().count("\n")
        first, limit = int(tool_input.get("offset") or 1), tool_input.get("limit")
        if first > start or (limit and first + int(limit) - 1 < total):
            return None
        return (f"{rel} is too long to read whole ({os.path.getsize(path) // 1000} KB). Its first read is {section}: "
                f"offset {start}, limit {end - start + 1}. Find any other passage by its heading, then read its lines.")
    return None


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


def deny(reason):
    json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": reason}}, sys.stdout)


def main():
    data = json.load(sys.stdin)
    reading = data.get("tool_name") == "Read"
    if data.get("agent_id") or not (reading or wanted(data)):
        return
    cwd = data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or "."
    if not team.is_on(cwd):
        return
    if reading:
        reason = whole_read(cwd, data.get("tool_input") or {})
        if reason:
            deny(reason)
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
    deny(reason)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"first-reads-guard: {e}", file=sys.stderr)
