#!/usr/bin/env python3
"""Team mode for one repo (team/TEAM.md).

  lc team                        status: mode, red alert, config, roles
  lc team on|off                 switch the repo in the current directory
  lc team alert on|off           red alert: all work goes gate first (owner's order only)
  lc team role [gate|memory|picard|lead|lane]   show or set this session's role
  lc team who <role>             live names of the sessions holding a role
  lc team config <key>           a value from .claude/team.json (gateDir expanded)
  lc team first-reads            the repo's first reads, a section with its line range
  lc team index <doc> [part]     a doc's headings, terms, rows and list lines with their line numbers
  lc team get <doc> <term|line>  one entry of a doc: a bold term's block, or the entry at a line
  lc team doc-limits [doc]       list the entries over the docLimits caps of team.json; exit 1 on any
  lc team drift [--only KIND,..] [doc]  list doc facts that no longer hold (team/drift.py); exit 1 on any
  lc team check-briefing <file>  fail when a briefing asks for more of a doc than its first-read section,
                                 or times a step with "tonight", "tomorrow" and the like
  lc team lane-prompt            the lane kickoff text, task on stdin
  lc team brief                  the subagent brief: TEAM.md's section plus the repo's lines

State lives in the repo's git common dir (lc-team/), so every worktree of a clone
shares it and nothing is tracked: on (the switch), alert, roles/<session id>.
The repo's specifics live in its tracked .claude/team.json:
  {"gateDir": "~/.x/gate", "firstReads": ["docs/PHILOSOPHY.md", "docs/OPS.md (Team)", "docs/TODO.md (index)"],
   "resources": {"<name>": "<what it covers>"}, "subagentBrief": ["<line>"],
   "docLimits": {"docs/TODO.md": 500}, "drift": {"docs": ["docs/TODO.md"], "open": "docs/TODO.md"}}
"""

import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
TEAM_MD = os.path.join(HERE, "TEAM.md")
LANE_MD = os.path.join(HERE, "LANE.md")
MARKER = "<!-- The hook prepends everything below this comment"
sys.path.insert(0, HERE)
import claim  # noqa: E402
sys.path.insert(0, os.path.dirname(HERE))
from room_events import ROLES, publish_role


def die(msg, code=1):
    print(f"team: {msg}", file=sys.stderr)
    sys.exit(code)


def git(*args, cwd=None):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10)
    return r.stdout.strip() if r.returncode == 0 else ""


def state_dir(cwd=None):
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=cwd)
    return os.path.join(common, "lc-team") if common else ""


def is_on(cwd=None):
    d = state_dir(cwd)
    return bool(d) and os.path.exists(os.path.join(d, "on"))


def config(cwd=None):
    top = git("rev-parse", "--show-toplevel", cwd=cwd)
    try:
        with open(os.path.join(top, ".claude", "team.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def gate_dir(cwd=None):
    return os.path.expanduser(config(cwd).get("gateDir", ""))


def brief(cwd=None):
    text = open(TEAM_MD).read()
    body = text[text.index(MARKER):].split("\n", 1)[1].strip()
    lines = config(cwd).get("subagentBrief", [])
    return body + "".join(f"\n- {line}" for line in lines)


def first_reads(cwd=None):
    """(entry, path in the repo, section, (first, last) line) per first read; the last two None for a
    whole doc, and "index" with no lines for one read by its index."""
    top = git("rev-parse", "--show-toplevel", cwd=cwd)
    out = []
    for entry in config(cwd).get("firstReads") or []:
        entry = entry.strip()
        m = re.match(r"^(\S+)\s+\((.+)\)$", entry)
        if not m:
            out.append((entry, entry, None, None))
            continue
        rel, section = m.groups()
        span = None if section == "index" else section_span(os.path.join(top, rel), section)
        out.append((entry, rel, section, span))
    return out


def section_span(path, section):
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    start = next(i for i, ln in enumerate(lines, 1) if ln.strip() == f"## {section}")
    end = next((i - 1 for i, ln in enumerate(lines, 1) if i > start and ln.startswith("## ")), len(lines))
    return start, end


def read_label(rel, section, span):
    if section == "index":
        return f"{rel} by its index, lc team index {rel}, then in full each part the work touches"
    return f"{rel} lines {span[0]} to {span[1]} only, its section {section}" if span else rel


INDEX_CHARS = 28000  # Claude Code cuts a Bash result at 30,000 characters
INDEX_WIDTH = 90


def index(rel, part=1, cwd=None):
    """Every heading, bold term, table row and top-level list line of a doc, each
    with its line number, in parts of at most INDEX_CHARS."""
    top = os.path.realpath(git("rev-parse", "--show-toplevel", cwd=cwd))
    # The guard matches the tag on the path team.json uses.
    rel = os.path.relpath(os.path.realpath(os.path.join(top, rel)), top)
    if rel.startswith(".."):
        die(f"{rel} is outside this repo")
    lines = open(os.path.join(top, rel), encoding="utf-8").read().split("\n")
    parts = [""]
    for n, ln in enumerate(lines, 1):
        if ln.startswith("| "):
            if n < len(lines) and lines[n].startswith("|--"):
                continue  # the table's header row
            ln = ln[2:]
        elif not (ln.startswith(("## ", "### ", "- ")) or re.fullmatch(r"\*\*[^*]+\*\*\s*", ln)):
            continue
        text = re.sub(r"\[([^\]]+)\]\(http[^)]+\)", r"\1", ln).strip()[:INDEX_WIDTH]
        entry = f"{n}: {text}\n"
        if len(parts[-1]) + len(entry) > INDEX_CHARS:
            parts.append("")
        parts[-1] += entry
    if not 1 <= part <= len(parts):
        die(f"{rel} has {len(parts)} index part(s)")
    tag = f"{rel} {part}/{len(parts)}"
    more = f"Next: lc team index {rel} {part + 1}\n" if part < len(parts) else ""
    note = f"Entries are cut at {INDEX_WIDTH} characters: read the line itself before you rule it out.\n"
    return f"===== index {tag} =====\n{note}{parts[part - 1]}===== end {tag} =====\n{more}"


TERM = re.compile(r"\*\*[^*]+\*\*\s*")


def entries(path):
    return entries_of(open(path, encoding="utf-8").read())


def entries_of(text):
    """(first line, size in characters, text) per entry: a bold term with its lines up
    to the next term or heading, a table row, or a top-level list line."""
    lines = text.split("\n")
    out, term = [], None
    for n, ln in enumerate(lines, 1):
        if TERM.fullmatch(ln):
            term = [n, ln]
            out.append(term)
        elif ln.startswith(("#", "| ", "- ")):
            term = None
            if ln.startswith("| ") and not (n < len(lines) and lines[n].startswith("|--")):
                out.append([n, ln])
            elif ln.startswith("- "):
                out.append([n, ln])
        elif term is not None:
            term.append(ln)
    return [(e[0], len("\n".join(e[1:]).rstrip("\n")), e[1]) for e in out]


def get(rel, key, cwd=None):
    """The entry of a doc named by its bold term (case-insensitive) or the line it starts on."""
    top = git("rev-parse", "--show-toplevel", cwd=cwd)
    path = os.path.join(top, rel)
    found = [e for e in entries(path)
             if (key.isdigit() and e[0] == int(key)) or TERM.fullmatch(e[2]) and e[2].strip("* ").lower() == key.lower()]
    if not found:
        die(f"no entry {key!r} in {rel}: lc team index {rel} lists them")
    n = found[0][0]
    lines = open(path, encoding="utf-8").read().split("\n")
    body, i = [lines[n - 1]], n
    while TERM.fullmatch(lines[n - 1]) and i < len(lines) and not (TERM.fullmatch(lines[i]) or lines[i].startswith(("#", "| ", "- "))):
        body.append(lines[i])
        i += 1
    while len(body) > 1 and not body[-1].strip():
        body.pop()
    return "".join(f"{n + k}: {ln}\n" for k, ln in enumerate(body))


def over_cap(text, cap):
    return [e for e in entries_of(text) if e[1] > cap]


def git_text(rev, rel):
    """A file as a commit has it, "" where it is not there."""
    r = subprocess.run(["git", "show", f"{rev}:{rel}", "--"], capture_output=True, text=True, timeout=10)
    return r.stdout if r.returncode == 0 else ""


# Only the check's own refusal (3) stops a push: a fault in this code must not hold up a mend for prod.
PRE_PUSH = f"""#!/bin/sh
python3 "{HERE}/pre-push.py"
rc=$?
[ $rc = 3 ] && exit 1
[ $rc = 0 ] || echo "pre-push: the check of doc caps did not run, the push goes on" >&2
exit 0
"""


def pre_push(common, on):
    """Writes the pre-push hook of the repo or takes it away, and leaves one that somebody else wrote."""
    path = os.path.join(common, "hooks", "pre-push")
    if os.path.exists(path):
        with open(path) as f:
            if f.read() != PRE_PUSH:
                return f"{path} is not ours and stays" + (f": call {HERE}/pre-push.py from it" if on else "")
        if not on:
            os.remove(path)
            return f"pre-push hook removed: {path}"
    if not on:
        return ""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(PRE_PUSH)
    os.chmod(path, 0o755)
    return f"pre-push hook: {path}"


def doc_limits(only=None, cwd=None):
    """Lines naming each entry over its doc's cap in team.json's docLimits."""
    top = git("rev-parse", "--show-toplevel", cwd=cwd)
    bad = []
    for rel, cap in sorted((config(cwd).get("docLimits") or {}).items()):
        if only and os.path.normpath(only) != os.path.normpath(rel):
            continue
        for n, size, head in over_cap(open(os.path.join(top, rel), encoding="utf-8").read(), cap):
            bad.append(f"{rel}:{n}: {size} > {cap} characters: {head[:70]}")
    return bad


RELATIVE_TIME = re.compile(r"\b(?:tonight|tomorrow|this (?:evening|afternoon)|later today)\b", re.I)


def relative_time(text):
    """The complaint when a briefing times a step by the day. Quoted words are someone else's and pass."""
    for n, line in enumerate(text.split("\n"), 1):
        m = RELATIVE_TIME.search(re.sub(r'"[^"]*"|“[^”]*”|`[^`]*`|(?<!\w)\'[^\']*\'(?!\w)', "", line))
        if m:
            return (f"briefing line {n} says \"{m.group(0)}\", which a successor reads as an order to wait: write what the "
                    "step waits for, \"after X, at once\" (TEAM.md, Subagents and context)")
    return None


def check_briefing(text, cwd=None):
    """The complaint when the line that lists the first reads asks for more of a doc than its section.
    A line lists them when it names two others; a later mention on it is a pointer, not a first read."""
    reads = first_reads(cwd)
    stems = [os.path.basename(rel).rsplit(".", 1)[0] for _, rel, _, _ in reads]
    for _, rel, section, span in reads:
        if not span:
            continue
        name = os.path.basename(rel)
        sec = re.escape(section)
        asked = re.compile(rf"[ ,(]{{1,3}}(?:(?:its )?section )?{sec}(?: section)?(?![\w]|\s*(?:,[^.)]*\)|and\b|\+))"
                           r"|[ ,(]{1,3}lines? (\d+) ?(?:to|-) ?(\d+)")
        for line in text.split("\n"):
            at = line.find(name)
            if at < 0 or sum(s in line for s in stems if not name.startswith(s + ".")) < 2:
                continue
            m = asked.match(line, at + len(name))
            if m and (m.group(1) is None or int(m.group(2)) <= span[1] + 1):
                continue
            return (f"the briefing lists {name} as a first read beyond its section {section}: write "
                    f"\"{read_label(rel, section, span)}\", and point at any other passage on a line of its own, by its lines")
    return None


def lane_prompt(task, cwd=None):
    cfg = config(cwd)
    reads = [read_label(*r[1:]) for r in first_reads(cwd)] or ["the repo's CLAUDE.md"]
    return (open(LANE_MD).read()
            .replace("{team_md}", TEAM_MD)
            .replace("{first_reads}", ", ".join(reads))
            .replace("{gate_dir}", gate_dir(cwd) or "(none set in .claude/team.json)")
            .replace("{task}", task))


def me():
    rec = claim.holder(False)
    return rec["session"]


def who(role):
    d = os.path.join(state_dir(), "roles")
    names = []
    for sid in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        with open(os.path.join(d, sid)) as f:
            if f.read().strip() == role:
                name = claim.live_name(sid, False)
                if name:
                    names.append(name)
    return names


def status():
    d = state_dir()
    if not d:
        die("not in a git repo")
    top = git("rev-parse", "--show-toplevel")
    cfg_path = os.path.join(top, ".claude", "team.json")
    print(f"team: {'on' if is_on() else 'off'}")
    print(f"red alert: {'on' if os.path.exists(os.path.join(d, 'alert')) else 'off'}")
    print(f"config: {cfg_path if os.path.exists(cfg_path) else 'none (' + cfg_path + ')'}")
    print(f"protocol: {TEAM_MD}")
    print(f"gate dir: {gate_dir() or 'none'}")
    for role in ROLES[:4]:
        print(f"{role}: {', '.join(who(role)) or 'none'}")


def main(argv):
    cmd, args = (argv[0], argv[1:]) if argv else ("status", [])
    d = state_dir()
    if not d and cmd not in ("brief",):
        die("not in a git repo")
    if cmd == "status":
        return status()
    if cmd in ("on", "off"):
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "on")
        if cmd == "on":
            top = git("rev-parse", "--show-toplevel")
            if not os.path.exists(os.path.join(top, ".claude", "team.json")):
                die(f"no {top}/.claude/team.json: write and commit it first (gateDir, firstReads, resources, subagentBrief)")
            open(path, "w").close()
        elif os.path.exists(path):
            os.remove(path)
        print(pre_push(os.path.dirname(d), cmd == "on") or "no pre-push hook")
        print(f"team: {cmd} for {os.path.dirname(d)}. Sessions started from now on follow it.")
        return 0
    if cmd == "alert":
        if args not in (["on"], ["off"]):
            die("alert on|off")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "alert")
        if args[0] == "on":
            open(path, "w").close()
        elif os.path.exists(path):
            os.remove(path)
        print(f"red alert: {args[0]}")
        return 0
    if cmd == "role":
        sid = me()
        path = os.path.join(d, "roles", sid)
        if not args:
            print(open(path).read().strip() if os.path.exists(path) else "lane")
            return 0
        if args[0] not in ROLES:
            die(f"role must be one of: {', '.join(ROLES)}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(args[0] + "\n")
        room_state = os.environ.get("LC_IRC_STATE") or os.path.expanduser("~/.claude/lex-claude/state/irc")
        try:
            publish_role(room_state, sid, os.path.dirname(d), args[0])
        except OSError as e:
            print(f"team role saved; room snapshot unavailable: {e}", file=sys.stderr)
        print(f"role: {args[0]}")
        return 0
    if cmd == "who":
        if len(args) != 1 or args[0] not in ROLES:
            die(f"who <{'|'.join(ROLES)}>")
        print("\n".join(who(args[0])))
        return 0
    if cmd == "config":
        if len(args) != 1:
            die("config <key>")
        value = gate_dir() if args[0] == "gateDir" else config().get(args[0], "")
        print(value if isinstance(value, str) else json.dumps(value))
        return 0
    if cmd == "first-reads":
        print("\n".join(read_label(*r[1:]) for r in first_reads()))
        return 0
    if cmd == "check-briefing":
        if len(args) != 1:
            die("check-briefing <file>")
        with open(args[0], encoding="utf-8") as f:
            text = f.read()
        complaint = check_briefing(text) or relative_time(text)
        if complaint:
            die(complaint)
        return 0
    if cmd == "index":
        if len(args) not in (1, 2) or not all(a.isdigit() for a in args[1:]):
            die("index <doc> [part], the doc as a path from the repo's top")
        try:
            sys.stdout.write(index(args[0], *map(int, args[1:])))
        except OSError as e:
            die(str(e))
        return 0
    if cmd == "get":
        if len(args) != 2:
            die("get <doc> <term|line>")
        try:
            sys.stdout.write(get(*args))
        except OSError as e:
            die(str(e))
        return 0
    if cmd == "doc-limits":
        if len(args) > 1:
            die("doc-limits [doc]")
        try:
            bad = doc_limits(*args)
        except OSError as e:
            die(str(e))
        for line in bad:
            print(line)
        return 1 if bad else 0
    if cmd == "drift":
        import drift
        return drift.main(args)
    if cmd == "lane-prompt":
        task = sys.stdin.read().strip() or "open TODO work"
        sys.stdout.write(lane_prompt(task))
        return 0
    if cmd == "brief":
        print(brief())
        return 0
    die(__doc__.split("\n\n")[1])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]) or 0)
