#!/usr/bin/env python3
"""Drift linter for a team repo's docs (team/TEAM.md, Reading budget).

  lc team drift [--only KIND[,KIND]] [doc]

Read-only. It prints one line per finding, "<doc>:<line>: <kind>: <what>", and
exits 1 on any finding, 2 when a check could not run, 0 otherwise. The kinds:

  evidence   a cited path under a drift.evidence prefix no longer exists
  worktree   a cited worktrees/<name> no longer exists (open doc only)
  gate       a cited gate request has no verdict, or is cited as PASS and its
             last verdict is another word
  pr         a pull request GitHub reads merged or closed, on a line that does
             not say so (open doc only)
  jira       a ticket Jira reads Done, on a line that does not say so (open doc only)
  quote      an owner quote not found verbatim in the owner's own chat lines

The repo sets it up in .claude/team.json:
  "drift": {"docs": ["docs/TODO.md", "docs/FIXLOG.md", "docs/OPS.md"],
            "open": "docs/TODO.md",
            "evidence": ["~/.x/evidence/"],
            "skip": ["~/.x/evidence/private/"],
            "repos": {"ee": "org/hopsworks-ee"},
            "jira": ["HABLE"]}
"docs" are the docs read; "open" is the one whose lines are open work. A path
under a "skip" prefix is never touched, not even for existence. "repos" names
the repository behind a short name ("ee#12"); an "org/repo#12" needs none.

The owner's own chat lines are the typed user turns, the lines typed while a
session was busy and the picked answers to a session's questions in the Claude
Code transcripts of the repo and its worktrees, plus the owner's lines in the
room. A lane kickoff is not one, and neither is a line a hook wrote (a task
notification, a system reminder). No Codex transcript is read, so a quote said
in a Codex chat is reported as not found.
"""

import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import team  # noqa: E402

KINDS = ("evidence", "worktree", "gate", "pr", "jira", "quote")
OWNER = os.environ.get("LC_IRC_OWNER") or "Lex"  # the owner's nick in the room and name in the docs
ROOM_STATE = os.environ.get("LC_IRC_STATE") or os.path.expanduser("~/.claude/lex-claude/state/irc")
CLAUDE_HOMES = os.environ.get("LC_DRIFT_CLAUDE_HOMES")  # colon-separated; default every ~/.claude*
PATH_CHARS = r"[\w./@+=,-]"
TEMPLATE = re.compile(r"[<>*{}$]|\.\.\.")
ID = re.compile(r"[A-Za-z0-9][\w.-]*\w")
VERDICT = re.compile(r"^(\S+?)(?: [0-9a-f]{7,40})?: (PASS|FIX|REJECT)\b")
PR = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)?[A-Za-z][\w.-]*)#(\d+)\b")
SAYS_ENDED = re.compile(r"\b(merged|closed)\b", re.I)
QUOTED = re.compile(r'"((?:[^"\\]|\\.)+)"')
# The quote that follows is another party's: "to <a question>", "on a card's <its text>".
NOT_OWNERS = re.compile(r"(?:\b(?:to|asked|ask|question|proposal)[:,]?|\w's)\s*$")
FIRST_QUOTE_WITHIN, NEXT_QUOTE_WITHIN = 300, 120  # characters from the attribution, then from the last quote
GAP = re.compile(r"\s*(?:\.\.\.|…|\[[^\]]*\])\s*")


def squash(text):
    return re.sub(r"\s+", " ", text.replace("’", "'").replace("“", '"').replace("”", '"')).strip()


def lines_of(top, rel):
    with open(os.path.join(top, rel), encoding="utf-8") as f:
        return list(enumerate(f.read().split("\n"), 1))


def cited_paths(line, prefixes):
    """Each path under a prefix, without the ones a pattern (<key>, *, {a,b}, ...) stands in for."""
    for prefix in prefixes:
        for m in re.finditer(re.escape(prefix) + PATH_CHARS + "*", line):
            if not TEMPLATE.search(line[m.start():m.end() + 1]):
                yield m.group(0).rstrip(".,")


def evidence(docs, cfg, top):
    skip = tuple(cfg.get("skip") or [])
    out = []
    for rel, lines in docs.items():
        for n, ln in lines:
            for path in dict.fromkeys(cited_paths(ln, cfg.get("evidence") or [])):
                if path.startswith(skip):
                    continue
                if not os.path.exists(os.path.expanduser(path)):
                    out.append(f"{rel}:{n}: evidence: {path} does not exist")
    return out


def checkouts(top):
    """(the main checkout, the folders that can hold a worktrees/ folder of this repo): the main
    checkout, its parent, and the folder above each listed worktree that sits in a worktrees/."""
    listed = team.git("worktree", "list", "--porcelain", cwd=top)
    paths = [ln[9:] for ln in listed.split("\n") if ln.startswith("worktree ")] or [top]
    roots = {paths[0], os.path.dirname(paths[0])}
    for p in paths[1:]:
        if os.path.basename(os.path.dirname(p)) == "worktrees":
            roots.add(os.path.dirname(os.path.dirname(p)))
    return paths[0], roots


def worktree(docs, cfg, top):
    rel = cfg.get("open")
    roots = checkouts(top)[1]
    out = []
    for n, ln in docs.get(rel, []):
        for m in re.finditer(rf"(?<![\w.@+=,-])((?:~|/)?(?:{PATH_CHARS}*/)?worktrees/[\w.@+=-]+)", ln):
            path = m.group(1).rstrip(".")
            if TEMPLATE.search(path + ln[m.end():m.end() + 1]):
                continue
            name = path[path.index("worktrees/"):]
            tries = [os.path.expanduser(path)] if path.startswith(("/", "~")) else [os.path.join(r, name) for r in roots]
            if not any(os.path.isdir(t) for t in tries):
                out.append(f"{rel}:{n}: worktree: {path} does not exist")
    return out


def gate_state(gdir):
    """({request id: 'queue' | 'done'}, {request id: last verdict word})."""
    where, words = {}, {}
    for d in ("queue", "done"):
        for fn in os.listdir(os.path.join(gdir, d)) if os.path.isdir(os.path.join(gdir, d)) else []:
            if fn.endswith(".md"):
                where[fn[:-3]] = d
    try:
        with open(os.path.join(gdir, "verdicts.md"), encoding="utf-8", errors="replace") as f:
            for ln in f:
                m = VERDICT.match(ln)
                if m:
                    words[m.group(1)] = m.group(2)
    except FileNotFoundError:
        pass
    return where, words


def gate(docs, cfg, top):
    gdir = team.gate_dir(top)
    if not gdir or not os.path.isdir(gdir):
        raise CannotRun(f"no gate dir ({gdir or 'gateDir is not set in .claude/team.json'})")
    where, words = gate_state(gdir)
    out = []
    for rel, lines in docs.items():
        for n, ln in lines:
            seen = set()
            for m in ID.finditer(ln):
                rid = m.group(0)
                if rid in seen or "-" not in rid or not (rid in where or rid in words):
                    continue
                seen.add(rid)
                word = words.get(rid)
                if not word:
                    out.append(f"{rel}:{n}: gate: {rid} has no verdict ({where[rid]}/)")
                elif word != "PASS" and re.match(r"`? PASS\b", ln[m.end():]):
                    out.append(f"{rel}:{n}: gate: {rid} is cited as PASS and its last verdict is {word}")
    return out


class CannotRun(Exception):
    def __init__(self, why, found=()):
        super().__init__(why)
        self.found = list(found)


def tool(*cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise CannotRun(f"{cmd[0]} is not installed")
    except subprocess.TimeoutExpired:
        raise CannotRun(f"{cmd[0]} did not answer in 120 s")
    return r


def pr(docs, cfg, top):
    rel, repos = cfg.get("open"), cfg.get("repos") or {}
    cited = []  # (line number, text as cited, repo, number, the line says merged or closed)
    for n, ln in docs.get(rel, []):
        for m in PR.finditer(ln):
            repo = m.group(1) if "/" in m.group(1) else repos.get(m.group(1))
            if repo:
                said = SAYS_ENDED.search(ln[max(0, m.start() - 30):m.end() + 60])
                cited.append((n, m.group(0), repo, m.group(2), bool(said)))
    wanted = sorted({(c[2], c[3]) for c in cited if not c[4]})
    if not wanted:
        return []
    tool("gh", "--version")

    def state(key):
        r = tool("gh", "pr", "view", key[1], "--repo", key[0], "--json", "state", "-q", ".state")
        return r.stdout.strip() if r.returncode == 0 else "? " + (r.stderr.strip().split("\n") or [""])[0]

    with ThreadPoolExecutor(8) as pool:
        states = dict(zip(wanted, pool.map(state, wanted)))
    out, unread = [], sorted(f"{k[0]}#{k[1]}: {v[2:]}" for k, v in states.items() if v.startswith("? "))
    for n, text, repo, num, said in dict.fromkeys(cited):
        s = states.get((repo, num), "")
        if not said and s in ("MERGED", "CLOSED"):
            out.append(f"{rel}:{n}: pr: {text} is {s.lower()} on GitHub ({repo})")
    if unread:
        raise CannotRun("GitHub did not answer for " + "; ".join(unread), out)
    return out


def jira(docs, cfg, top):
    rel, projects = cfg.get("open"), cfg.get("jira") or []
    if not projects:
        return []
    key = re.compile(r"\b(?:" + "|".join(map(re.escape, projects)) + r")-\d+\b")
    cited = []
    for n, ln in docs.get(rel, []):
        for k in dict.fromkeys(key.findall(ln)):
            # "HABLE-1 Done", "HABLE-1 is Done", "HABLE-1 (Done": the line agrees with Jira.
            if not re.search(re.escape(k) + r"(?:\]\([^)]*\))?[^.;:]{0,25}\bDone\b", ln):
                cited.append((n, k))
    keys = sorted({k for _, k in cited})
    done = set()
    for i in range(0, len(keys), 100):
        jql = f"key in ({','.join(keys[i:i + 100])}) AND statusCategory = Done"
        r = tool("acli", "jira", "workitem", "search", "--jql", jql, "--fields", "key,status", "--json", "--limit", "100")
        try:
            done.update(row["key"] for row in json.loads(r.stdout))
        except (ValueError, KeyError, TypeError):
            raise CannotRun("Jira did not answer: " + (r.stderr.strip() or r.stdout.strip())[:200])
    return [f"{rel}:{n}: jira: {k} is Done in Jira" for n, k in cited if k in done]


def owner_quotes(line):
    """(date, quote) for each quote an owner attribution on the line carries: the quotes up to
    the end of the parenthesis the attribution sits in, the next attribution, or a long gap."""
    attributions = list(re.finditer(rf"\b(?:{re.escape(OWNER)}|[Oo]wner),? \(?(\d{{4}}-\d{{2}}-\d{{2}})", line))
    out = []
    for i, m in enumerate(attributions):
        if len(re.findall(r'(?<!\\)"', line[:m.start()])) % 2:
            continue  # the name and date are inside a quoted text, a command's argument for one
        end = attributions[i + 1].start() if i + 1 < len(attributions) else len(line)
        at, depth, reach = m.end(), 0, m.end() + FIRST_QUOTE_WITHIN
        while at < min(end, reach):
            q = QUOTED.match(line, at)
            if q:
                if not NOT_OWNERS.search(line[m.end():q.start()]):
                    out.append((m.group(1), q.group(1).replace('\\"', '"')))
                at, reach = q.end(), q.end() + NEXT_QUOTE_WITHIN
                continue
            depth += {"(": 1, ")": -1}.get(line[at], 0)
            if depth < 0:
                break
            at += 1
    return out


def slug(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def transcript_dirs(top):
    """Claude Code project folders of the main checkout and of every worktree beside it."""
    main, roots = checkouts(top)
    beside = tuple(slug(os.path.join(r, "worktrees")) + "-" for r in roots)
    homes = CLAUDE_HOMES.split(":") if CLAUDE_HOMES else glob.glob(os.path.expanduser("~/.claude*"))
    return [d for h in homes for d in glob.glob(os.path.join(h, "projects", "*"))
            if os.path.basename(d) == slug(main) or os.path.basename(d).startswith(beside)]


def owner_lines(top, since):
    """The owner's own chat lines, squashed, from transcripts changed since the day and from the room."""
    with open(os.path.join(HERE, "LANE.md"), encoding="utf-8") as f:
        kickoff = f.readline().strip()
    said = []
    for d in transcript_dirs(top):
        for path in glob.glob(os.path.join(d, "*.jsonl")):
            if os.path.getmtime(path) < since:
                continue
            with open(path, "rb") as f:
                for raw in f:
                    typed = b'"type":"user"' in raw and (b'"tool_result"' not in raw or b'"answers"' in raw)
                    if not (typed or b'"type":"queue-operation"' in raw):
                        continue
                    try:
                        d_ = json.loads(raw)
                    except ValueError:
                        continue
                    if d_.get("isSidechain"):
                        continue
                    if d_.get("type") == "queue-operation":
                        texts = [d_.get("content")]
                    elif d_.get("type") == "user":
                        content = (d_.get("message") or {}).get("content")
                        texts = [content] if isinstance(content, str) else [
                            b.get("text") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
                        answers = (d_.get("toolUseResult") or {}).get("answers") if isinstance(d_.get("toolUseResult"), dict) else None
                        texts += list(answers.values()) if isinstance(answers, dict) else []
                    else:
                        continue
                    said += [t for t in texts if isinstance(t, str) and not t.lstrip().startswith((kickoff, "<task-notification>"))
                             and "<system-reminder>" not in t]
    db = os.path.join(ROOM_STATE, "events.sqlite3")
    if os.path.exists(db):
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            said += [r[0] for r in con.execute("SELECT text FROM events WHERE nick = ?", (OWNER,))]
        finally:
            con.close()
    return "\n".join(squash(t) for t in said)


def quote(docs, cfg, top):
    cited = [(rel, n, day, q) for rel, lines in docs.items() for n, ln in lines for day, q in owner_quotes(ln)]
    if not cited:
        return []
    first = min(time.mktime(time.strptime(day, "%Y-%m-%d")) for _, _, day, _ in cited)
    said = owner_lines(top, first)
    out = []
    for rel, n, day, q in cited:
        parts = [p for p in GAP.split(squash(q)) if p]
        if not all(p in said for p in parts):
            out.append(f'{rel}:{n}: quote: {OWNER} {day} "{q}" is not in the owner\'s own chat lines')
    return out


CHECKS = {"evidence": evidence, "worktree": worktree, "gate": gate, "pr": pr, "jira": jira, "quote": quote}


def run(only=None, doc=None, cwd=None):
    """(finding lines, lines naming each check that could not run)."""
    top = team.git("rev-parse", "--show-toplevel", cwd=cwd)
    cfg = team.config(cwd).get("drift") or {}
    rels = [r for r in cfg.get("docs") or [] if not doc or os.path.normpath(doc) == os.path.normpath(r)]
    if not rels:
        team.die(f"{doc} is not in drift.docs" if doc else "no drift.docs in .claude/team.json")
    docs = {rel: lines_of(top, rel) for rel in rels}
    found, failed = [], []
    for kind in only or KINDS:
        try:
            found += CHECKS[kind](docs, cfg, top)
        except CannotRun as e:
            found += e.found
            failed.append(f"{kind}: {e}")
    return found, failed


def main(argv):
    only = None
    if argv[:1] == ["--only"] and len(argv) > 1:
        only, argv = argv[1].split(","), argv[2:]
        if set(only) - set(KINDS):
            team.die(f"--only takes {', '.join(KINDS)}")
    if len(argv) > 1 or (argv and argv[0].startswith("-")):
        team.die("drift [--only KIND[,KIND]] [doc]")
    try:
        found, failed = run(only, *argv)
    except OSError as e:
        team.die(str(e))
    for line in found:
        print(line)
    for line in failed:
        print(f"team: drift could not run {line}", file=sys.stderr)
    return 2 if failed else 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
