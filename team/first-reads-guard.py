#!/usr/bin/env python3
"""PreToolUse hook: in a team repo, refuse a session's first change until it has
read TEAM.md and the repo's first reads in full (team/TEAM.md, Standard).

A change is an Edit, Write, NotebookEdit, Agent or SendMessage call, or a Bash
call that runs `lc gate file` or `lc say`. A file counts as read when the
session's transcript holds Read results that cover every line of it, or the
SessionStart hook loaded it whole. A first read named "docs/X.md (Section)"
needs only the lines of its "## Section", and one named "docs/X.md (index)" needs
every part of `lc team index docs/X.md`: which of its parts the work touches is
the session's call, and the gate checks it. Once every read is found, a marker in
the repo's lc-team/ state skips the scan for the rest of the session.
A Read that takes the whole of a doc whose first read is one section is refused
too, at any time: such a doc can fill a session's context on its own.
Subagents and other repos pass. A helper that Claude Code runs as a process of its
own (`claude --agent-id`) is a subagent too, though its hook data names no agent. Fail-open: any error leaves the call unchanged.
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

# A part counts only with its end line: a cut output has none.
INDEX_PART = re.compile(r"^===== index (\S+) (\d+)/(\d+) =====\n(?:(?!=====).*\n)*===== end \1 \2/\3 =====", re.M)


def wanted(data):
    tool = data.get("tool_name") or ""
    if tool in CHANGE_TOOLS:
        return True
    if tool == "Bash":
        return bool(BASH_CHANGE.search((data.get("tool_input") or {}).get("command") or ""))
    return False


def required(cwd):
    """(label, path suffix, (first, last) line range, None for the whole file, or "index")."""
    return [("TEAM.md", os.path.realpath(team.TEAM_MD), None)] + [
        (entry, "/" + rel, "index" if section == "index" else span)
        for entry, rel, section, span in team.first_reads(cwd)]


def common_dir(path):
    r = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    return r.stdout.strip()


def whole_read(cwd, tool_input):
    """Why a Read of a whole doc whose first read is one section is refused, else None."""
    path = os.path.realpath(os.path.join(cwd, tool_input.get("file_path") or ""))
    for entry in team.config(cwd).get("firstReads") or []:
        m = re.match(r"^(\S+)\s+\((.+)\)$", entry.strip())
        if not m or m.group(2) == "index" or not path.endswith("/" + m.group(1)) or common_dir(os.path.dirname(path)) != common_dir(cwd):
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
    reads, injected, printed = {}, "", {}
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
            if isinstance(res, dict) and "===== index " in str(res.get("stdout") or ""):
                for rel, part, total in INDEX_PART.findall(res["stdout"]):
                    printed.setdefault(rel, {}).setdefault(int(total), set()).add(int(part))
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
        if span in (None, "index") and f"===== {rel} =====\n" in injected:
            continue
        if span == "index":
            if any(len(parts) == total for total, parts in printed.get(rel, {}).items()):
                continue
            span = None  # a read of the whole file holds its index too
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


def is_helper():
    """Whether the Claude process above this hook was started by another session as its helper (--agent-id)."""
    pid = os.getppid()
    while pid > 1:
        r = subprocess.run(["ps", "-o", "ppid=,command=", "-p", str(pid)], capture_output=True, text=True)
        ppid, _, command = r.stdout.strip().partition(" ")
        argv = command.split()
        if argv and os.path.basename(argv[0]) == "claude":
            return "--agent-id" in argv
        if not ppid:
            break
        pid = int(ppid)
    return False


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
    if not gaps or is_helper():
        if mark:
            os.makedirs(os.path.dirname(mark), exist_ok=True)
            open(mark, "w").close()
        return
    whole = [g for g in gaps if not g.endswith(" (index)")]
    by_index = [g[:-len(" (index)")] for g in gaps if g.endswith(" (index)")]
    reason = "First reads first (team/TEAM.md, Standard; owner 2026-12-17)."
    if whole:
        reason += (" This session has not read in full, with the Read tool: " + "; ".join(whole) + ". Read each one "
                   "whole (offset and limit chunks that cover every line count).")
    if by_index:
        reason += (" It has not read the index of: " + "; ".join(by_index) + ". Run `lc team index <doc>` for each, one "
                   "part per call, then read in full each section, term, row or line the work touches.")
    reason += " Then retry this call."
    deny(reason)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"first-reads-guard: {e}", file=sys.stderr)
