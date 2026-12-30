#!/usr/bin/env python3
"""The lanes' room: a local IRC server (ngircd) and the bridge that puts every session in it.

  room-irc.py serve                    launchd runs this: starts ngircd, holds one nick per live session
  room-irc.py say [#chan] TEXT         post as the session this runs under (channel by the opening call, else #general)
  room-irc.py ring [#chan] TEXT        the record of a ring room.sh delivered: logged, wakes nobody
  room-irc.py read [#chan] [-n N]      the last N lines of a channel (default #general, 50)
  room-irc.py join|part #chan          this session joins or leaves a channel
  room-irc.py poll|leave              read this session's new lines, or leave the room
  room-irc.py name [NAME]             show or set this Codex thread's persistent room name
  room-irc.py who [TOPIC]              who uses and who waits for what
  room-irc.py sub|unsub WORD...        verb, topic or Verb:@topic; sub accepts --once and --ttl SECONDS
  room-irc.py feed focused|all         select relevant messages or include all general talk
  room-irc.py request ID @TARGET TOPIC TEXT   a request with an explicit recipient and owner
  room-irc.py get EVENT | thread ID | receipts EVENT | board [TOPIC] | check TOPIC | metrics
  room-irc.py react|unreact EVENT EMOJI | reactions EVENT   deliberate reactions, separate from delivery
  room-irc.py view #chan WORD...       a channel that shows the lines with those verbs or topics; unview, views
  room-irc.py verb Name: using|waiting|clear|none   a new verb and what it does to the speaker's status; verbs
  room-irc.py hook SESSION_ID          new lines for a lane, for room-inbox.sh's additionalContext
  room-irc.py up|down|status           install and start, or stop, the launchd job
  room-irc.py client                   weechat on the room, set up for it (the owner's view)
  room-irc.py go NAME                  bring that lane's cmux tab to the front
  room-irc.py row PCT NEXT BLOCKER     this lane's row in the owner's lanes table (BLOCKER "-" for none); row clear
  room-irc.py client-install           copy the client script into weechat and reload it in a running client

A line opens with a verb (Using:, Waiting:, Released:, Taking:, Landed:, Need:, any "Word:") and the
word after it is its topic. Using: and Waiting: give the speaker that status on the topic, Released:
clears it and tells the lanes waiting for it. Need: Lex <question> is an ask to the owner: it goes to
#lex, notifies them and holds the lane ("needs lex") until the owner answers it by name or the lane
says Solved: Lex <the answer>; the ask then shows "solved". A channel is a view: #general (talk and asks,
every repo), one #<repo> and one #<repo>-gate per team repo, one per topic in use (#dev0), #lead-<name>, and any a lane or Lex
adds (lc irc view). A team repo's name is .claude/team.json's "room", else its main checkout's directory name; its sessions
read only its own channels' calls, and #work, #using and #gate in a say are its #<repo> and #<repo>-gate.
#room takes the same settings typed as text.

The server listens on 127.0.0.1 only. Lex reads and writes with any IRC client on that port.

The bridge keeps a nick per live Claude session of a team repo (a cwd under a checkout with
.claude/team.json), keyed by session id: a rename or lc move is a NICK change. A session outside
a team repo gets its nick at its first line and keeps it while its process lives. Codex threads
join by CODEX_THREAD_ID; scripts and Lex's shell get a nick at their first say.
State in ~/.claude/lex-claude/state/irc:
  <channel>.log   "epoch ns<TAB>nick<TAB>text", newest LOG_MAX bytes; "r" after the time marks a ring's record
  nicks.json      session id -> nick, name, channels, topics and subscriptions, for the hook
  room.json       statuses, subscriptions, added verbs and views
  seen/<sid>      the last line a lane's hook showed

A lane's focused inbox shows mentions, subscriptions, resource talk and request threads.
The all feed includes general talk. Full messages and hook receipts live in events.sqlite3.
A lane receives native nudges for mentions and resource releases. Every owner line rings every live
lane it reaches, idle ones and the gate included: the lanes it names, else all of them in #general
and the channel's members elsewhere (@all reaches all of them in any channel). React and
reactions on an owner line list the live recipients who have not reacted yet.
"""

import asyncio
import contextlib
import fcntl
import glob
import io
import json
import os
import re
import shutil
import signal
import shlex
import socket
import subprocess
import sys
import time
import uuid

from room_events import ACK, ROLES, Events, PAGE_SIZE, event_id, matches, publish_role

HERE = os.path.dirname(os.path.realpath(__file__))
STATE = os.environ.get("LC_IRC_STATE") or os.path.expanduser("~/.claude/lex-claude/state/irc")
PORT = int(os.environ.get("LC_IRC_PORT") or 6667)
SOCK = os.path.join(STATE, "bridge.sock")
SESSIONS = os.environ.get("LC_IRC_SESSIONS") or os.path.expanduser("~/.claude*/sessions/*.json")
OWNER = os.environ.get("LC_IRC_OWNER") or "Lex"  # the owner's nick in the room
LABEL = "com.lex-claude.room-irc"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
LOG_MAX = 1 << 20
NICK_MAX = 31
SCAN_S = 5
GONE_S = 600
HOOK_FLOOR_S = 60
WAKE_S = int(os.environ.get("LC_IRC_WAKE_S") or 120)  # one wake per session per window (docs/design-one-room.md, rule 3)
OWNER_WAKE_S = WAKE_S / 24  # 5 s: the owner's line wakes at once, and a burst of their lines rides one wake
OWNER_TALK_S = 600  # an owner line to nobody continues the owner's last line in that channel this long
ROLE_GROUPS = {g for role in ROLES if role != "lane" for g in (role, role + "s")}  # @picard, @leads, @memory...
HEAD_EVERY = 3600  # seconds between full how-to headers in one session's hook output
HOOK_LINES = 40
HOOK_CHARS = 300
HOOK_OWN_CHARS = 1200  # a line addressed to the reader, or the owner's, is whole up to here
HOOK_BLOCK_CHARS = 7500  # of lines in one block: Claude Code cuts hook text over 10,000 characters to a 2,000 preview
READ_LINES = 20  # lc irc read without -n
FEED = os.environ.get("LC_IRC_FEED", "focused")
CONTEXT_LINES = 3  # the lines before a talk line that go with it, each cut at CONTEXT_CHARS
CONTEXT_CHARS = 200
CONTEXT_S = 900
PIECE = 380  # Payload bytes, leaving space for the server prefix, channel and CRLF.
# weechat splits a PRIVMSG longer than its limit at the last space that fits and sends the pieces
# anti_flood (2000 ms) apart; ngircd refuses a longer line. Its limit reserves ":nick!user@host " with
# the server's NICKLEN (NICK_MAX here) and weechat's defaults USERLEN 10 and HOSTLEN 63, then
# "PRIVMSG <chan> :" (weechat 4.10.5 src/plugins/irc/irc-message.c:1041-1052, 1739-1753).
WEECHAT_PREFIX = 1 + NICK_MAX + 1 + 10 + 1 + 63 + 1
PIECE_GAP_S = 3.0  # How long a line that ends at the limit waits for its next piece.
PIECE_WORD = 100  # A next piece that opens with a longer word is not waited for.
MORE = "\u2060"  # word joiner, zero width: opens a piece that goes on the row before it
ROW = MORE * 2  # opens a piece that starts a new row of the message
SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY|Bearer\s+[A-Za-z0-9._~+/-]{20,}"
    r"|(?i:password|passwd|secret|api[_-]?key|token)\s*[=:]\s*\S{8,}|subscription[\w.-]*\.tsx?"
)
# Colours for IRC clients only (mIRC codes); the logs and the hook keep plain text.
VERDICT = re.compile(r"\b(PASS|FIX|REJECT)\b")
VERDICT_COLOR = {"PASS": "03", "FIX": "07", "REJECT": "04"}
CALL_COLOR = {"Using:": "08", "Waiting:": "13", "Released:": "14", "Taking:": "11", "Need:": "04", "Landed:": "03", "Dropped:": "07", "Filed:": "12", "Stood down": "14"}
TOPICS = {
    "#general": f"Shared talk and asks. Agent inboxes select mentions, subscriptions and request threads. A line from {OWNER} that names nobody calls every live agent, including the gate.",
    "#lex": "Asks to the owner. Need: Lex <question> puts the lane on hold here until Lex answers it by name or the lane says Solved: Lex <the answer>; it leaves then. The general lead stays.",
    "#room": "Control. Type: who [topic] | views | view #chan word... | unview #chan | verbs | verb Name: using|waiting|clear|none | help",
    "#steps": "Experimental human view of SendMessage reports. Copies add no agent context. @name sends a new room message.",
}
# A verb is the call a line opens with; the word after it is the line's topic ("Using: dev0 ..." is about dev0).
# What a verb does to the speaker's status on that topic. A lane can add verbs (lc irc verb).
VERBS = {"Using:": "using", "Waiting:": "waiting", "Released:": "clear", "Taking:": "", "Landed:": "", "Dropped:": "",
         "Need:": "", "Solved:": "", "Filed:": "", "Stood down": "", "Done:": "", "Cancel:": "", "Reply:": "", "Update:": "", "Assign:": ""}
# A view is a channel that shows the lines of some verbs or topics. A line goes to the first view
# that lists its verb (its home, logged there), else to #general, and is mirrored to every other
# view that lists its verb or topic and, for a verb that sets a status, to the topic's own channel.
# A team repo's own views, by the suffix after #<repo>; a session outside a team repo has none.
REPO_VIEWS = {"": ["Using:", "Waiting:", "Released:", "Taking:", "Landed:", "Dropped:", "Stood down"], "-gate": ["Filed:"]}
REPO_TOPICS = {"": "This repo's work log and resources. Using:, Waiting:, Released:, Taking:, Landed:, Dropped:, Stood down.",
               "-gate": "This repo's review queue. Filed: a lane asks for a review. gate -> lane: id: PASS, FIX or REJECT is the verdict."}
# The shared channels before the split per repo: named in a say, each means the sender's repo channel.
LEGACY = {"#using": "", "#work": "", "#gate": "-gate"}
# What a lane's hook shows it with no subscription of its own: asks, and what stops two lanes doing one piece of work.
SUBS = ["Need:", "Taking:", "Dropped:"]
ROOM_NUDGE = ("[room] Pending IRC asks. Run lc irc poll; reply to the asks in the room. "
              "If the inbox is empty, the hooks already delivered them; no duplicate ACK is needed.")
HELP = ("who [topic] | sub WORD... [--once] [--ttl SECONDS] | unsub WORD... | subs | feed focused|all | "
        "request ID @TARGET TOPIC TEXT | get EVENT | thread ID | receipts EVENT | react|unreact EVENT EMOJI | reactions EVENT | board [TOPIC] | check TOPIC | metrics | "
        "view #chan word... | unview #chan | views | "
        "verb Name: using|waiting|clear|none | verbs. A word is a verb (Landed:) or a topic (dev0).")
CONF = """[Global]
Name = room.local
Info = lex-claude lanes
Listen = 127.0.0.1
Ports = {port}
PidFile = {state}/ngircd.pid
[Limits]
MaxConnectionsIP = 0
MaxNickLength = {nick}
MaxJoins = 0
MaxPenaltyTime = 0
PingTimeout = 300
[Options]
Ident = no
PAM = no
DNS = no
"""


def die(msg, code=1):
    print(f"irc: {msg}", file=sys.stderr)
    sys.exit(code)


def chan_ok(c):
    return bool(re.fullmatch(r"#[a-z0-9_-]{1,40}", c))


def log_path(chan):
    return os.path.join(STATE, chan.lstrip("#") + ".log")


def sanitize(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", name).strip("_")[:NICK_MAX] or "lane"


def codex_membership(key):
    if not key.startswith("codex-"):
        return None
    try:
        sid = str(uuid.UUID(key[6:]))
    except ValueError:
        return None
    return os.path.join(STATE, "codex", sid + ".json")


def sessions():
    """Session files of every account: dicts with sessionId (lower), name, pid, cwd, status, kind."""
    out = []
    for f in glob.glob(SESSIONS):
        try:
            with open(f) as fh:
                d, _ = json.JSONDecoder().raw_decode(fh.read())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("sessionId") and isinstance(d.get("pid"), int):
            d["sessionId"] = d["sessionId"].lower()
            if COPY_TITLE.search(d.get("name") or ""):
                d["name"] = launch_name(d["pid"]) or d["name"]
            out.append(d)
    return out


# A session lc move copied into another organization's account takes the copy's title, which ends
# in "(Branch)" or "(Branch 2)", over --name. move.sh's waiter types /rename only once the lane is
# idle, so a busy lane keeps that title for its whole turn: the --name it was launched with holds.
COPY_TITLE = re.compile(r"\(Branch(?: \d+)?\)$")


def launch_name(pid):
    # ps joins argv with spaces and drops quoting: split plainly, since a lane name holds no space.
    try:
        argv = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True,
                              text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return ""
    return argv[argv.index("--name") + 1] if "--name" in argv[:-1] else ""


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


_team = {}


def team_root(cwd):
    """The checkout with .claude/team.json that holds cwd, else ""."""
    if cwd not in _team:
        d, found = cwd, ""
        while d and d != "/":
            if os.path.isfile(os.path.join(d, ".claude", "team.json")):
                found = d
                break
            d = os.path.dirname(d)
        _team[cwd] = found
    return _team[cwd]


_repo = {}


def repo_name(cwd):
    """The name of the team repo that holds cwd, for its channels #<name> and #<name>-gate, else "".
    It is .claude/team.json's "room", else the directory name of the main checkout (a worktree's too)."""
    root = team_root(cwd) if cwd else ""
    if root and root not in _repo:
        try:
            with open(os.path.join(root, ".claude", "team.json")) as f:
                name = str(json.load(f).get("room") or "")
        except (OSError, ValueError, AttributeError):
            name = ""
        if not name:
            try:
                r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                   cwd=root, capture_output=True, text=True, timeout=5)
                common = r.stdout.strip() if r.returncode == 0 else ""
            except (OSError, subprocess.TimeoutExpired):
                common = ""
            name = os.path.basename(os.path.dirname(common) if os.path.basename(common) == ".git" else root)
        _repo[root] = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")[:35]
    return _repo.get(root, "")


def repo_views(repo):
    """A team repo's own views (REPO_VIEWS): {"#<repo>": verbs, "#<repo>-gate": verbs}; none outside a team repo."""
    return {f"#{repo}{suffix}": words for suffix, words in REPO_VIEWS.items()} if repo else {}


_common = {}
_role_errors = {}


def role_of(sid, cwd, snapshot=True):
    """The team role (one of ROLES) lc team role recorded for a session, else ""."""
    if not _common.get(cwd) or not os.path.isdir(_common[cwd]):
        try:
            r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                               cwd=cwd, capture_output=True, text=True, timeout=5)
            common = r.stdout.strip() if r.returncode == 0 else ""
            error = r.stderr.strip() or "git common directory unavailable"
        except (OSError, subprocess.TimeoutExpired) as e:
            common, error = "", str(e)
        if not common or not os.path.isdir(common):
            if _role_errors.get(cwd) != error:
                print(f"room roles unavailable at {cwd}: {error}", file=sys.stderr, flush=True)
                _role_errors[cwd] = error
            return "" if snapshot else None
        _role_errors.pop(cwd, None)
        _common[cwd] = common
    for name in (sid, sid.upper()):
        try:
            with open(os.path.join(_common[cwd], "lc-team", "roles", name)) as f:
                role = f.read().strip()
            _role_errors.pop(cwd, None)
            return role
        except FileNotFoundError:
            pass
        except OSError as e:
            if snapshot:
                try:
                    with open(os.path.join(STATE, "roles", sid.lower() + ".json")) as f:
                        cached = json.load(f)
                    if cached.get("source") == _common[cwd] and cached.get("role") in ("",) + ROLES:
                        _role_errors.pop(cwd, None)
                        return cached["role"]
                except (OSError, ValueError):
                    pass
            if _role_errors.get(cwd) != str(e):
                print(f"room role read failed at {cwd}: {e}", file=sys.stderr, flush=True)
                _role_errors[cwd] = str(e)
            return "" if snapshot else None
    return ""


def role_name(role):
    """The name a role's team identity gives: the first word of team/identities/<role>.md's title, else ""."""
    try:
        with open(os.path.join(HERE, "team", "identities", role + ".md")) as f:
            m = re.match(r"#\s*([A-Za-z][A-Za-z0-9_-]*)", f.readline())
    except OSError:
        return ""
    return m[1] if role and m else ""


def refresh_roles(sid=""):
    for session in sessions():
        if sid and session["sessionId"] != sid or not alive(session["pid"]):
            continue
        cwd = session.get("cwd") or ""
        if not cwd or not team_root(cwd):
            continue
        role = role_of(session["sessionId"], cwd, snapshot=False)
        if role is not None:
            publish_role(STATE, session["sessionId"], _common[cwd], role)


async def notify(title, text):
    """A desktop notification, best effort. Only the owner's room (the default state) notifies:
    a bridge on scratch state (LC_IRC_STATE, the test suite) never reaches the owner's desktop."""
    if os.environ.get("LC_IRC_STATE"):
        print(f"notify off (scratch state): {title}", flush=True)
        return
    script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
    try:
        p = await asyncio.create_subprocess_exec("osascript", "-e", script, title, text[:200],
                                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        await p.wait()
    except OSError:
        pass


def parse(text, verbs):
    """(verb, topic) of a line: the known verb it opens with, or any "Word:", and the first word after it."""
    verb = next((v for v in sorted(verbs, key=len, reverse=True) if text.startswith(v)), "")
    if not verb:
        m = re.match(r"[A-Z][A-Za-z]{1,20}:(?= )", text)
        verb = m.group() if m else ""
    if not verb:
        return "", ""
    words = [w for w in text[len(verb):].split() if w.lower() not in ("the", "a", "an", "my", "our")]
    topic = re.sub(r"[^a-z0-9_-]", "", words[0].lower()) if words else ""
    return verb, topic


def layout(text):
    """A message's lines. A list written on one line, "(1) a (2) b" or "1. a 2. b", gets a line per item."""
    text = "\n".join(row.rstrip() for row in text.strip().splitlines())
    for mark in (r"\((\d)\) ", r"(\d)\. (?=[A-Z])"):
        found = [m.group(1) for m in re.finditer(r"(?<!\S)" + mark, text)]
        if found[:2] == ["1", "2"]:
            text = re.sub(r"[ \t]+(?=" + mark + ")", "\n", text)
    return text


def paint(text):
    """The line as IRC clients show it: its opening call word bold and coloured, a verdict word coloured,
    **bold** bold and `code` coloured."""
    text = re.sub(r"\*\*([^*]+)\*\*", "\x02\\1\x02", text)
    text = re.sub(r"`([^`]+)`", "\x0311\\1\x03", text)
    for call, colour in CALL_COLOR.items():
        if text.startswith(call):
            text = f"\x02\x03{colour}{call}\x03\x02{text[len(call):]}"
            break
    return VERDICT.sub(lambda m: f"\x02\x03{VERDICT_COLOR[m.group()]}{m.group()}\x03\x02", text)


def message_pieces(text, pills=""):
    """A message as IRC lines. A piece after the first opens with ROW when it starts a row, else with
    MORE and the space it was cut at, so a client joins the pieces back into one message exactly."""
    first, bold, colour = True, False, ""
    for row in text.split("\n"):
        tokens = re.findall(r"\x03\d{0,2}(?:,\d{1,2})?|.", (pills if first else "") + paint(row))
        mark = "" if first else ROW
        while True:
            prefix = mark + ("\x02" if bold else "") + colour
            budget = PIECE - len(prefix.encode()) - 1  # Reserve a formatting reset.
            end, size = 0, 0
            for token in tokens:
                size += len(token.encode())
                if size > budget:
                    break
                end += 1
            if end < len(tokens):
                spaces = [i for i, token in enumerate(tokens[:end]) if token == " "]
                if spaces and spaces[-1] > 0:
                    end = spaces[-1]
            part, tokens = tokens[:end], tokens[end:]
            for token in part:
                if token == "\x02":
                    bold = not bold
                elif token.startswith("\x03"):
                    colour = token if len(token) > 1 else ""
                elif token == "\x0f":
                    bold, colour = False, ""
            yield prefix + "".join(part) + ("\x0f" if bold or colour else "")
            first, mark = False, MORE
            if not tokens:
                break


def record(chan, nick, text, flag="", ts=None):
    """Append one line to the channel log; a line that looks like a secret is logged as refused.
    A letter after the time marks a line the hook leaves out: r the record of a ring (room.sh),
    m the mirror of a line whose home is another channel."""
    if SECRET.search(text):
        text = "[refused: the line looked like a secret]"
    path = log_path(chan)
    with open(path, "a") as f:
        row = text.replace("\n", "\\n")
        f.write(f"{ts or time.time_ns()}{flag}\t{nick}\t{row}\n")
    if os.path.getsize(path) > LOG_MAX:
        with open(path, "rb") as f:
            f.seek(-LOG_MAX // 2, 2)
            tail = f.read().split(b"\n", 1)[-1]
        with open(path + ".tmp", "wb") as f:
            f.write(tail)
        os.replace(path + ".tmp", path)
    return text


def lines(chan, after=0):
    try:
        with open(log_path(chan)) as f:
            for row in f:
                p = row.rstrip("\n").split("\t", 2)
                ts = p[0].rstrip("rm")
                if len(p) == 3 and ts.isdigit() and int(ts) > after:
                    yield int(ts), p[1], p[2].replace("\\n", "\n"), p[0][len(ts):]
    except OSError:
        return


def split_limit(chan):
    """The most text bytes weechat sends in one PRIVMSG to chan."""
    return 512 - 2 - WEECHAT_PREFIX - len("PRIVMSG ") - len(chan.encode()) - len(":")


def joiner(piece, nxt, chan):
    """How weechat cut one message between piece and nxt ("" inside a word, " " at a space), or None
    when piece is a whole message: it would have taken nxt's first word had it been one message."""
    limit, size = split_limit(chan), len(piece.encode())
    if size > limit:
        return None
    if " " not in piece and size >= limit - 3:
        return ""
    return " " if size + 1 + len(nxt.split(" ", 1)[0].encode()) > limit else None


def short(text, n=CONTEXT_CHARS):
    text = " ".join(text.split())
    return text[:n] + ("…" if len(text) > n else "")


def mentions(text, nick, role="", topics=()):
    """Whether a line is addressed to a lane: by its nick, by its role (@picard, @leads, @memory) or by a
    topic it has a status on (@dev0)."""
    if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(nick)}(?![A-Za-z0-9_-])", text, re.I):
        return True
    groups = {g.lower() for g in re.findall(r"@([A-Za-z0-9_-]+)", text)}
    return bool(groups & ({role, role + "s"} if role else set()) or groups & set(topics))


def addressed(text, nick, role="", topics=()):
    """Whether a line addresses a lane with @: its nick, its role group (@picard, @leads) or a topic it holds."""
    groups = {g.lower() for g in re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)", text)}
    return bool(groups & ({nick.lower(), role, role + "s"} if role else {nick.lower()}) or groups & {t.lower() for t in topics})


def surface_of(pid):
    """The cmux surface a Claude session runs in: CMUX_SURFACE_ID in its process environment, else ""."""
    try:
        out = subprocess.run(["ps", "eww", "-o", "command=", "-p", str(int(pid))],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ""
    m = re.search(r"(?<=\s)CMUX_SURFACE_ID=([0-9A-Fa-f-]{36})(?=\s|$)", out)
    return m[1] if m else ""


def roll_call(text):
    return bool(re.search(r"(?<![\w@])@all(?![\w-])", text, re.I) or
                re.fullmatch(r"status[.!?]?", text.strip(), re.I))


def names_nobody(text, lanes):
    """An owner line with no roll call, no @ and no lane's nick, role or topic: lanes are (nick, role, topics)."""
    names = {role_name(lane[1]) for lane in lanes} - {""}
    return not roll_call(text) and not re.search(r"(?<![\w@])@[A-Za-z0-9_-]+", text) and not any(
        mentions(text, *lane) for lane in lanes) and not any(re.search(rf"(?<![\w@-]){n}(?![\w-])", text, re.I) for n in names)


def answerer(previous, text, live, lead):
    """The one session an owner line that names nobody answers: the speaker before it; for a question,
    that speaker while live, else the general lead. previous is that speaker's event row or None."""
    before = previous["sender"] if previous else ""
    if not text.rstrip().endswith("?"):
        return before
    return before if before in live else lead


class Client:
    """One IRC connection: a nick, its channels, and a reader that answers PING."""

    def __init__(self, bridge, key, name):
        self.bridge, self.key, self.name = bridge, key, name
        self.nick, self.chans, self.writer, self.used = "", set(), None, time.monotonic()
        self.former = set()  # nicks it has left: a line to one still reaches it
        self.cwd, self.status, self.role = "", "", ""
        self.repo = ""  # the team repo whose channels this session reads (repo_name)
        self.away = False  # an idle Codex member out of its IRC channels; routing still uses chans
        self.pid = None
        self.pings = {}
        self.rename_lock = asyncio.Lock()
        self.rename_waiter = None

    def send(self, line):
        wire = line.encode()[:510].decode(errors="ignore")
        self.writer.write((wire + "\r\n").encode())

    async def ping(self):
        token = uuid.uuid4().hex
        self.pings[token] = asyncio.get_running_loop().create_future()
        try:
            self.send(f"PING :{token}")
            await asyncio.wait_for(self.pings[token], 1)
        finally:
            self.pings.pop(token, None)

    async def connect(self, want):
        reader, self.writer = await asyncio.open_connection("127.0.0.1", PORT)
        nick = want
        self.send(f"NICK {nick}")
        self.send(f"USER lane 0 * :{self.name}")
        while True:
            raw = await asyncio.wait_for(reader.readline(), 20)
            if not raw:
                raise ConnectionError("server closed the connection during login")
            p = raw.decode(errors="replace").split()
            if p[0] == "PING":
                self.send("PONG " + p[1])
            elif len(p) > 1 and p[1] == "001":
                break
            elif len(p) > 1 and p[1] in ("433", "432"):
                # The nick is taken or refused: add 4 characters of the key.
                nick = (want[: NICK_MAX - 5] + "-" + re.sub(r"[^A-Za-z0-9]", "", self.key)[-4:])[:NICK_MAX]
                self.send(f"NICK {nick}")
        self.nick = nick
        asyncio.ensure_future(self.read(reader))

    async def read(self, reader):
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                line = raw.decode(errors="replace").rstrip("\r\n")
                if line.startswith("PING"):
                    self.send("PONG" + line[4:])
                elif re.match(r":\S+ PONG ", line):
                    pending = self.pings.get(line.rsplit(" ", 1)[-1].lstrip(":"))
                    if pending is not None and not pending.done():
                        pending.set_result(None)
                elif re.match(r":\S+ NICK :?", line):
                    old = line[1:].split("!", 1)[0]
                    if old.lower() == self.nick.lower():
                        self.nick = line.rsplit(" ", 1)[-1].lstrip(":")
                        if self.rename_waiter and not self.rename_waiter.done():
                            self.rename_waiter.set_result(None)
                elif self.rename_waiter and re.match(r":\S+ (432|433|436) ", line):
                    if not self.rename_waiter.done():
                        self.rename_waiter.set_exception(ValueError("IRC refused the name: " + line.split(" :", 1)[-1]))
                elif self is self.bridge.logger:
                    self.bridge.heard(line)
        except (ConnectionError, OSError):
            pass
        self.bridge.dropped(self)

    def join(self, chan):
        if chan not in self.chans:
            self.send(f"JOIN {chan}")
            self.chans.add(chan)

    async def rename(self, want):
        async with self.rename_lock:
            if want != self.nick:
                self.rename_waiter = asyncio.get_running_loop().create_future()
                old = self.nick
                try:
                    self.send(f"NICK {want}")
                    await asyncio.wait_for(self.rename_waiter, 2)
                    self.former.add(old.lower())
                finally:
                    self.rename_waiter = None


class Bridge:
    def __init__(self):
        self.clients = {}  # key -> Client; a Claude session's key is its session id
        self.logger = None
        self.gone = {}  # session id -> when its process was last seen missing
        self.codex_waking = set()
        self.codex_env = {}
        self.joins = self.load_joins()
        self.load_room()
        self.events = Events(STATE)
        self.held = {}  # (nick, chan) -> (message so far, its last piece, timer): pieces weechat split
        self.owner_to = {}  # channel -> (event id, session keys) of the owner's last line that asked someone there

    def load_joins(self):
        try:
            with open(os.path.join(STATE, "nicks.json")) as f:
                return {k: set(v.get("chans", [])) - set(LEGACY) for k, v in json.load(f).items() if not k.startswith("_")}
        except (OSError, ValueError):
            return {}

    def load_room(self):
        """Statuses, subscriptions and the verbs and views lanes added: room.json, written only here."""
        try:
            with open(os.path.join(STATE, "room.json")) as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        self.state = d.get("status", {})  # key -> {topic: [state, epoch, line]}
        self.subs = d.get("subs", {})  # key -> [word]
        self.leases = d.get("leases", {})
        self.feeds = d.get("feeds", {})
        self.autojoins = d.get("autojoins", {})
        self.codex_wakes = d.get("codex_wakes", {})
        self.verbs = {**VERBS, **d.get("verbs", {})}
        self.views = {k: v for k, v in d.get("views", {}).items() if k not in LEGACY}  # the views lanes added

    def write(self, name, data):
        tmp = os.path.join(STATE, name + ".tmp")
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, os.path.join(STATE, name))

    def save(self):
        self.write("room.json", {
            "status": self.state, "subs": self.subs, "leases": self.leases, "feeds": self.feeds, "autojoins": self.autojoins,
            "codex_wakes": self.codex_wakes,
            "verbs": {k: v for k, v in self.verbs.items() if VERBS.get(k) != v},
            "views": self.views})
        data = {k: {"nick": c.nick, "name": c.name, "role": c.role, "present": self.present(c), "label": role_name(c.role), "chans": sorted(c.chans), "topics": sorted(self.state.get(k, {})),
                    "repo": c.repo, "views": sorted(self.views_of(c.repo)),
                    "subs": self.subs.get(k, SUBS), "leases": self.leases.get(k, {}),
                    "feed": self.feeds.get(k, FEED),
                    **({"wake": self.codex_wakes.get(k)} if codex_membership(k) else {})}
                for k, c in self.clients.items()}
        self.write("nicks.json", {**data, "_verbs": sorted(self.verbs), "_who": self.who(), "_owner": OWNER})

    def views_of(self, repo):
        """The views a line of a session of this repo can go to: the repo's own, then the ones lanes added."""
        return {**repo_views(repo), **self.views}

    def repo_of(self, chan):
        """The team repo whose own view chan is, among the live sessions' repos, else ""."""
        return next((c.repo for c in self.clients.values() if c.repo and chan in repo_views(c.repo)), "")

    def who(self, topic="", but=""):
        """One line per topic: who uses it and who waits for it. An absent Codex member's marks come back with it."""
        by = {}
        for key, topics in self.state.items():
            c = self.clients.get(key)
            if c is None or key == but or not self.present(c):
                continue
            for t, (state, since, _) in topics.items():
                by.setdefault(t, {}).setdefault(state, []).append(f"{c.nick} ({time.strftime('%H:%M', time.localtime(since))})")
        rows = [f"{t}: " + "; ".join(f"{state} {', '.join(names)}" for state, names in sorted(by[t].items()))
                for t in sorted(by) if not topic or t == topic]
        return "\n".join(rows)

    def pills(self, c):
        """The speaker's role and statuses, "[[lead|using dev0]] " before the text: lc irc client shows them as
        blocks beside the name, and a role's identity name ("[[@Picard]] ") as "Picard (nick)"; another IRC
        client shows the brackets."""
        label = role_name(c.role)
        pills = (["@" + label] if label else [c.role] if c.role and c.role != "lane" else []) + [f"{v[0]} {t}" for t, v in sorted(self.state.get(c.key, {}).items())]
        return f"[[{'|'.join(pills)}]] " if pills else ""

    def command(self, key, line):
        """The room's settings, from lc irc and from the #room channel."""
        w = shlex.split(line)
        cmd, args = (w[0].lower() if w else "help"), w[1:]
        if cmd == "who":
            return self.who(args[0].lower() if args else "") or "nothing is in use"
        if cmd in ("sub", "unsub") and args:
            words, expires, once = [], None, False
            while args:
                word, args = args[0], args[1:]
                if word == "--once":
                    once = True
                elif word == "--ttl" and args and args[0].isdigit() and int(args[0]) > 0:
                    expires, args = time.time() + int(args[0]), args[1:]
                elif word.startswith("--"):
                    raise ValueError("sub WORD... [--once] [--ttl positive-seconds]")
                else:
                    if "@" in word and not re.fullmatch(r"[A-Z][A-Za-z]{1,20}:@[a-z0-9_-]+", word):
                        raise ValueError("scoped subscriptions use Verb:@topic, for example Released:@dev0")
                    words.append(word)
            if not words:
                raise ValueError("a subscription needs a verb, topic or Verb:@topic")
            mine = set(self.subs.get(key, SUBS))
            mine = mine | set(words) if cmd == "sub" else mine - set(words)
            self.subs[key] = sorted(mine)
            for word in words:
                self.leases.setdefault(key, {}).pop(word, None)
                if cmd == "sub" and (expires or once):
                    self.leases[key][word] = {"expires": expires, "once": once}
            return "subscribed to: " + " ".join(self.subs[key])
        if cmd == "subs":
            return "subscribed to: " + " ".join(self.subs.get(key, SUBS)) + ". Leases: " + json.dumps(self.leases.get(key, {}))
        if cmd == "feed" and args in (["focused"], ["all"]):
            self.feeds[key] = args[0]
            return "inbox feed: " + args[0]
        names = {k: c.nick for k, c in self.clients.items()}
        if cmd in ("react", "unreact") and len(args) == 2:
            return self.events.react(args[0], key, self.clients[key].nick, args[1], cmd == "unreact") + self.ack_roll(args[0])
        if cmd == "reactions" and len(args) == 1:
            return self.events.reactions(args[0]) + self.ack_roll(args[0])
        if cmd == "get" and len(args) == 1:
            r = self.events.get(args[0])
            return f"{event_id(r['id'])} {r['channel']} {r['nick']}: {r['text']}"
        if cmd == "receipts" and len(args) == 1:
            return self.events.receipts(args[0], names)
        if cmd == "thread" and len(args) == 1:
            return "\n".join(f"{event_id(r['id'])} {r['nick']}: {r['text']}" for r in self.events.thread(args[0])) or "No such thread."
        if cmd in ("board", "check") and len(args) <= 1:
            if cmd == "check" and not args:
                raise ValueError("check needs a topic")
            topic = args[0].lower() if args else ""
            state = "\n".join(filter(None, [self.who(topic), self.events.board(topic, {k: n for k, n in names.items() if self.present(self.clients[k])})])) or "No active room state."
            recent = self.events.db.execute("SELECT id,nick,text FROM events WHERE topic=? ORDER BY id DESC LIMIT 5", (topic,)).fetchall() if topic else []
            return state + "".join(f"\n{event_id(r['id'])} {r['nick']}: {short(r['text'])}" for r in reversed(recent))
        if cmd == "metrics":
            return self.events.metrics()
        if cmd == "request" and len(args) >= 4:
            name, target, resource = args[:3]
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", name) or not re.fullmatch(r"[a-z0-9_-]+", resource):
                raise ValueError("request id and topic must use lowercase letters, digits, - or _")
            targets = self.resolve(target)
            ref, note = self.publish(self.clients[key], "", f"Need: {name} {target} " + " ".join(args[3:]), targets, resource)
            return f"request {name}: {event_id(ref)}\n{note}".rstrip()
        if (cmd == "view" and len(args) > 1 and chan_ok(args[0].lower()) and args[0].lower() not in TOPICS
                and args[0].lower() not in LEGACY and not self.repo_of(args[0].lower())):
            self.views[args[0].lower()] = args[1:]
            self.logger.join(args[0].lower())
            self.logger.send(f"TOPIC {args[0].lower()} :A view of: {' '.join(args[1:])}")
            return f"{args[0].lower()} shows: {' '.join(args[1:])}"
        if cmd == "unview" and args and args[0].lower() in self.views:
            del self.views[args[0].lower()]
            return f"{args[0].lower()} is no view any more"
        if cmd == "views":
            repo = self.clients[key].repo if key in self.clients else ""
            return "\n".join(f"{v} shows: {' '.join(words)}" for v, words in self.views_of(repo).items())
        if cmd == "verb" and len(args) == 2 and re.fullmatch(r"[A-Z][A-Za-z]{1,20}:", args[0]) and args[1] in ("using", "waiting", "clear", "none"):
            self.verbs[args[0]] = "" if args[1] == "none" else args[1]
            return f"{args[0]} {'sets ' + args[1] if args[1] in ('using', 'waiting') else 'clears the status' if args[1] == 'clear' else 'sets no status'} on its topic"
        if cmd == "verbs":
            return "\n".join(f"{v} {e or '-'}" for v, e in sorted(self.verbs.items()))
        return HELP

    def ack_roll(self, ref):
        """On an owner line: the live recipients who have not reacted yet, so every lane sees who acked."""
        if self.events.get(ref)["nick"] != OWNER:
            return ""
        waiting = sorted(self.clients[k].nick for k in self.events.unreacted(ref)
                         if k in self.clients and k not in self.gone and self.present(self.clients[k]))
        return "\nNot yet: " + ", ".join(waiting) if waiting else "\nEvery live recipient has reacted."

    def address(self, text, names):
        """lc say --to NAME: the line opens with an @ for each named session that is a member of the room. Refused
        when none is; the answer names the ones that were not, and a Codex thread that reads it when it next runs."""
        if not names:
            return text, ""
        live = [x for k, x in self.clients.items() if k not in self.gone and (x.cwd or codex_membership(k))]
        found, missing = [], []
        for name in names:
            hit = next((x.nick for x in live if name.lower() in (x.nick.lower(), x.name.lower())), "")
            if hit:
                found.append(hit)
            else:
                missing.append(name)
        if not found:
            raise ValueError("not live in the room: " + ", ".join(missing))
        heads = " ".join("@" + n for n in dict.fromkeys(found) if not addressed(text, n))
        if heads:
            # A line that opens with a verb keeps it first: the @s go at its end.
            text = text + " " + heads if parse(text, self.verbs)[0] else heads + " " + text
        asleep = {n.lower() for x in live if not self.present(x) for n in (x.nick, x.name)}
        reached = [n + (" (asleep, reads it when it next runs)" if n.lower() in asleep else "") for n in names if n not in missing]
        return text, "to: " + ", ".join(reached) + ("; not live: " + ", ".join(missing) if missing else "")

    def resolve(self, target):
        if not target.startswith("@"):
            raise ValueError("request target must be @nick, @lead or @memory")
        value = self.expand_mentions(target)[1:].lower()
        targets = [k for k, c in self.clients.items() if k not in self.gone and
                   (c.nick.lower() == value or c.name.lower() == value or value in (c.role, c.role + "s") and c.role)]
        if not targets:
            raise ValueError(f"no live recipient for {target}; use lc irc status")
        return targets

    def expand_mentions(self, text, require_roles=False):
        live = [c for k, c in self.clients.items() if k not in self.gone]
        reserved = {"all"} | ROLE_GROUPS
        reserved.update(t for topics in self.state.values() for t in topics)

        def expand(match):
            value = match[1].lower()
            if require_roles and value in ROLE_GROUPS and not any(
                    mentions("@" + value, c.nick, c.role, self.state.get(c.key, {})) for c in live):
                available = ", ".join(sorted({"@" + c.role + " (" + c.nick + ")" for c in live if c.role}))
                raise ValueError(f"no live recipient for @{value}. Available roles: {available or 'none'}")
            if value in reserved:
                return match[0]
            exact = [c.nick for c in live if value in (c.nick.lower(), c.name.lower())]
            suffix = [c.nick for c in live if c.nick.lower().partition("-")[2] == value]
            partial = [c.nick for c in live if len(value) >= 2 and
                       (c.nick.lower().startswith(value) or c.nick.lower().partition("-")[2].startswith(value))]
            former = [c.nick for c in live if value in c.former]
            found = sorted(set(exact or former or suffix or partial))
            if len(found) > 1:
                raise ValueError(f"ambiguous @{match[1]}: " + ", ".join("@" + n for n in found))
            return "@" + found[0] if found else match[0]

        return re.sub(r"(?<![\w@])@([A-Za-z0-9_-]+)", expand, text)

    def audience(self, sender, chan, text, verb, topic, req, repo=None):
        recipients = set()
        owner = sender in ("irc-" + OWNER, "owner-phone") or sender in self.clients and self.clients[sender].nick == OWNER
        addresses = set(re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)", text.lower()))
        if repo is None:
            repo = self.repo_of(chan)  # a call in a repo's own channel reaches that repo's subscribers only
        # A line with an @ to one live lane is theirs. Saying one line in a repo's channel makes a lane its member,
        # so neither that membership nor the default Need: subscription passes such a line on to the others.
        # An @ to several lanes is a broadcast ("every lane, ... @a @b") and goes to every subscriber.
        named = {k for k, x in self.clients.items() if k != sender and k not in self.gone and
                 addressed(text, x.nick, x.role, self.state.get(k, {}))}
        for key, c in self.clients.items():
            if key == sender or key in self.gone:
                continue
            if not (c.cwd or codex_membership(key)):
                continue  # a script sender reads nothing
            words = [w for w in self.subs.get(key, SUBS)
                     if not self.leases.get(key, {}).get(w, {}).get("expires") or
                     self.leases[key][w]["expires"] > time.time()]
            topics = self.state.get(key, {})
            if owner and addresses and "all" not in addresses and not req:
                if mentions(" ".join("@" + a for a in addresses), c.nick, c.role, topics):
                    recipients.add(key)
                continue
            if req:
                interested = key in {req["requester"], req["owner"], *json.loads(req["targets"])}
                scoped = [w for w in words if "@" in w or not w.endswith(":")]
                interested |= matches(scoped, verb, req["id"]) or matches(scoped, verb, req["topic"])
                interested |= req["topic"] in topics
            else:
                theirs = len(named) == 1 and key not in named and self.feeds.get(key, FEED) != "all"
                if verb == "Need:" and (theirs or topic == OWNER.lower()):
                    words = [w for w in words if w != "Need:"]
                interested = (not repo or c.repo == repo) and (matches(words, verb, topic) or topic in topics)
                interested |= verb == "Need:" and topic == OWNER.lower() and "#lex" in c.chans
                interested |= not verb and (chan in c.chans and chan != "#general" and not (theirs and self.repo_of(chan)) or
                                             self.feeds.get(key, FEED) == "all" and chan == "#general")
            interested |= mentions(text, c.nick, c.role, topics) or "@all" in text
            interested |= owner and not req and ("all" in addresses or not addresses and (chan == "#general" or chan in c.chans))
            if interested:
                recipients.add(key)
        return recipients

    def publish(self, c, chan, text, targets=None, resource=None, repo=None):
        if SECRET.search(text):
            raise ValueError("refused: the line looks like a secret")
        text = self.expand_mentions(text, require_roles=c.key == "owner-phone" or c.nick == OWNER)
        verb, topic = parse(text, self.verbs)
        if verb == "Need:" and targets is None:
            m = re.match(r"Need: ([a-z0-9][a-z0-9_-]*) (@[A-Za-z0-9_-]+) .+", text)
            if m:
                targets = self.resolve(m[2])
        if verb == "Assign:":
            parts = text.split()
            if len(parts) < 3:
                raise ValueError("Assign: ID @target")
            targets = self.resolve(parts[2])
        req = self.events.transition(c.key, verb, topic, text, targets, resource)
        if req and req["first_event"] and not chan:
            chan = self.events.get(event_id(req["first_event"]))["channel"]
        repo = c.repo if repo is None else repo
        home, mirrors, note = self.place(c, chan, text, repo)
        ts = time.time_ns()
        if req:
            req.update(updated=ts, first_event=req["first_event"] or ts, last_event=ts)
        recipients = self.audience(c.key, home, text, verb, topic, req, repo if home in repo_views(repo) else None)
        if verb == "Update:" and not req:
            recipients = self.events.changed_recipients(c.key, topic, text, recipients)
        speaker = OWNER if c.key == "owner-phone" else c.nick
        self.events.append(ts, home, c.key, speaker, verb, req["topic"] if req else topic, text, recipients, req)
        self.join(c, home)
        for target in mirrors:
            self.logger.join(target)
        pieces = list(message_pieces(text, self.pills(c)))
        for target in [home, *mirrors]:
            for piece in pieces:
                c.send(f"PRIVMSG {target} :{piece}")
        for target in mirrors:
            record(target, c.nick, text, "m", ts)
        self.said(home, speaker, text, ts)
        note = "\n".join(x for x in (note, self.asleep(self.events.get(event_id(ts)))) if x)
        for key in recipients:
            for word, lease in list(self.leases.get(key, {}).items()):
                if lease.get("once") and (matches([word], verb, topic) or req and matches([word], verb, req["topic"])):
                    self.subs[key] = [w for w in self.subs.get(key, SUBS) if w != word]
                    del self.leases[key][word]
        if req:
            note += f"\nrequest {req['id']}: {req['state']}; lc irc receipts {event_id(ts)}"
        return ts, note.strip()

    def dropped(self, client):
        if client is self.logger:
            # The server is gone: launchd restarts the whole job.
            os.kill(os.getpid(), signal.SIGTERM)
        elif self.clients.get(client.key) is client:
            del self.clients[client.key]

    async def client(self, key, name):
        c = self.clients.get(key)
        if c is None:
            c = Client(self, key, name)
            await c.connect(sanitize(name))
            self.clients[key] = c
            for chan in {"#general"} | self.joins.get(key, set()) - set(LEGACY):
                self.join(c, chan)
            self.save()
        elif name and name != c.name:
            try:
                await c.rename(sanitize(name))
            except ValueError:
                await c.rename(sanitize(name)[:NICK_MAX - 5] + "-" + re.sub(r"[^A-Za-z0-9]", "", key)[-4:])
            c.name = name
            self.save()
        c.used = time.monotonic()
        if c.away:
            for chan in c.chans:
                c.send(f"JOIN {chan}")
            c.away = False
            self.save()
        return c

    def set_repo(self, c, repo):
        """The session joins its team repo's #<repo> and leaves the one of a repo it left. Like #gate before,
        #<repo>-gate has no session members: a verdict ring there reaches the lane it names, not the channel."""
        if repo == c.repo:
            return
        if c.repo:
            self.part(c, "#" + c.repo)
        c.repo = repo
        for chan, suffix in zip(repo_views(repo), REPO_VIEWS):
            if chan not in self.logger.chans:
                self.logger.join(chan)
                self.logger.send(f"TOPIC {chan} :{REPO_TOPICS[suffix]}")
        if repo:
            self.join(c, "#" + repo)
        self.save()

    def present(self, c):
        """Lists leave out a Codex member whose thread has not run in the last GONE_S."""
        return not (codex_membership(c.key) and c.away)

    def join(self, c, chan):
        self.logger.join(chan)
        c.join(chan)
        self.joins.setdefault(c.key, set()).add(chan)

    def part(self, c, chan):
        c.send(f"PART {chan}")
        c.chans.discard(chan)
        self.joins.get(c.key, set()).discard(chan)
        if chan in self.autojoins.get(c.key, []):
            self.autojoins[c.key].remove(chan)

    def in_lex(self, c):
        """#lex holds the sessions waiting for the owner's answer, and the general lead (TEAM.md, Talking)."""
        return c.role == "picard" or OWNER.lower() in self.state.get(c.key, {})

    def heard(self, line):
        """A line the logger connection received: PRIVMSG from a nick the bridge does not hold is logged;
        a LIST row makes the logger join that channel, so channels opened from Lex's client are logged."""
        m = re.match(r":([^! ]+)\S* PRIVMSG (#\S+) :(.*)", line)
        if m:
            nick, chan, text = m.groups()
            if not any(c.nick == nick for c in self.clients.values()):
                self.piece(nick, chan.lower(), text)
            return
        m = re.match(r":\S+ 322 \S+ (#\S+) ", line)
        if m and chan_ok(m.group(1).lower()):
            self.logger.join(m.group(1).lower())

    def piece(self, nick, chan, text):
        """One PRIVMSG from an outside client. A piece weechat cut from a longer message waits up to
        PIECE_GAP_S for the next one, so the message is one event with one ring."""
        key = (nick, chan)
        whole = text
        held = self.held.pop(key, None)
        if held:
            held[2].cancel()
            join = joiner(held[1], text, chan)
            if join is None:
                self.outside_line(nick, chan, held[0])
            else:
                whole = held[0] + join + text
        if split_limit(chan) - len(text.encode()) <= PIECE_WORD:
            self.held[key] = (whole, text, asyncio.get_running_loop().call_later(PIECE_GAP_S, self.release, key))
        else:
            self.outside_line(nick, chan, whole)

    def release(self, key=None):
        """Log a held message: its wait is over, or (no key) the bridge stops."""
        for k in [key] if key else list(self.held):
            held = self.held.pop(k, None)
            if held:
                self.outside_line(k[0], k[1], held[0])

    def outside_line(self, nick, chan, text):
        self.said(chan, nick, text)
        if chan == "#room":
            try:
                response = self.command("irc-" + nick, text)
            except (ValueError, KeyError) as e:
                response = str(e)
            for row in response.splitlines():
                for piece in message_pieces(row):
                    self.logger.send(f"PRIVMSG #room :{piece}")
            self.save()

    def place(self, c, chan, text, repo=""):
        """Where a line goes, after its verb changed the speaker's status: (home, mirrors, a note for the speaker).
        repo is the speaker's team repo: its own views take the calls, and a legacy channel named means one of them."""
        verb, topic = parse(text, self.verbs)
        if chan in LEGACY:
            chan = f"#{repo}{LEGACY[chan]}" if repo else ""
        views = self.views_of(repo)
        effect, note = self.verbs.get(verb, ""), ""
        if verb == "Need:" and topic == OWNER.lower():
            # An ask to the owner: the lane is on hold ("needs lex") until the owner answers it by name.
            effect, chan = "needs", chan or "#lex"
            asyncio.ensure_future(notify(f"{c.nick} needs {OWNER}", text))
        if verb == "Solved:" and topic == OWNER.lower():
            # The owner answered outside the room: the asking lane reports it, and its hold ends.
            effect = "clear"
        room = "#" + topic
        if effect and topic:
            mine = self.state.setdefault(c.key, {})
            if effect == "clear":
                mine.pop(topic, None)
                if topic == OWNER.lower():
                    self.events.solve(c.key, topic)
                if room in self.autojoins.get(c.key, []):
                    self.part(c, room)
                waiting = [w for k, w in self.clients.items() if self.state.get(k, {}).get(topic, [""])[0] == "waiting"]
                if waiting:
                    note = f"{topic}: waiting {', '.join(w.nick for w in waiting)} (told)"
            else:
                others = self.who(topic, but=c.key)
                mine[topic] = [effect, int(time.time()), text[:200]]
                note = (others + f". Talk to them in {room}." if others else f"{topic}: nobody else") if chan_ok(room) else ""
                if chan_ok(room):
                    if room not in c.chans:
                        self.autojoins.setdefault(c.key, []).append(room)
                    self.join(c, room)
            if not mine:
                self.state.pop(c.key, None)
        home = chan or next((v for v, words in views.items() if verb and verb in words), "#general")
        mirrors = [v for v, words in views.items() if v != home and (verb in words or topic in words) and verb]
        if effect and topic and chan_ok(room) and room != home and room not in mirrors:
            mirrors.append(room)
        if "@" + OWNER.lower() in text.lower() and home != "#lex" and "#lex" not in mirrors:
            # A line addressed to the owner from anywhere also shows in #lex.
            mirrors.append("#lex")
            asyncio.ensure_future(notify(f"{c.nick} to {OWNER}", text))
        return home, mirrors, note

    def said(self, chan, nick, text, ts=None):
        if ts is None:
            ts = time.time_ns()
            if SECRET.search(text):
                text = "[refused: the line looked like a secret]"
            try:
                text = self.expand_mentions(text, require_roles=nick == OWNER)
            except ValueError as e:
                for piece in message_pieces(str(e)):
                    self.logger.send(f"PRIVMSG {chan} :{piece}")
                return
            verb, topic = parse(text, self.verbs)
            targets, req = None, None
            m = re.match(r"(?:Need:|Assign:) ([a-z0-9][a-z0-9_-]*) (@[A-Za-z0-9_-]+)(?: .+)?$", text)
            try:
                if m:
                    targets = self.resolve(m[2])
                req = self.events.transition("irc-" + nick, verb, topic, text, targets)
            except ValueError as e:
                rejection = "Request not changed: " + str(e)
                for piece in message_pieces(rejection):
                    self.logger.send(f"PRIVMSG {chan} :{piece}")
                text, verb, topic = rejection, "", ""
            if req:
                req.update(updated=ts, first_event=req["first_event"] or ts, last_event=ts)
            recipients = self.audience("irc-" + nick, chan, text, verb, topic, req)
            if verb == "Update:" and not req:
                recipients = self.events.changed_recipients("irc-" + nick, topic, text, recipients)
            self.events.append(ts, chan, "irc-" + nick, nick, verb, req["topic"] if req else topic, text, recipients, req)
        text = record(chan, nick, text, ts=ts)
        if nick == OWNER:
            # The owner's line is shown at each lane's next step, not at its next minute.
            old = time.time() - HOOK_FLOOR_S - 1
            for f in glob.glob(os.path.join(STATE, "seen", "*")):
                os.utime(f, (old, old))
        try:
            event = self.events.get(event_id(ts))
        except ValueError:
            return
        asked = {c.key for c in list(self.clients.values()) if self.asks(c, event)}
        for key in asked:
            if self.clients[key].cwd:
                due = self.events.want_wake(key, event, int((OWNER_WAKE_S if nick == OWNER else WAKE_S) * 10**9))
                if due:
                    asyncio.get_running_loop().call_later(max(0, due - time.time_ns()) / 1e9, self.fire_wakes)
        self.fire_wakes()
        if nick == OWNER and asked and not roll_call(text):
            self.owner_to[chan] = (event["id"], asked)
        if nick == OWNER:
            # The owner's line that names a lane on hold for them is the answer: the hold ends.
            for key, topics in list(self.state.items()):
                c = self.clients.get(key)
                if c and OWNER.lower() in topics and mentions(text, c.nick):
                    topics.pop(OWNER.lower())
                    self.events.solve(key, OWNER.lower())
                    if not topics:
                        self.state.pop(key)
                    self.save()

    def asks(self, c, event):
        """Whether a room event is one this session must act on, so an idle one is woken for it (docs/design-one-room.md,
        rule 2). From the owner: a line that names it (its nick, role, topic or its identity's name, with or without @),
        @all, or a line that names nobody and answers it: the line before it is this session's, or the owner's last line
        here in OWNER_TALK_S went to it. From anyone else: @all, a question or a Need: to it, a script's line to it (the
        leash's verdicts), the answer to its own question, a release it waits for, and Need:, Reply:, Done: or Dropped:
        on its request. Every other line waits for the session's next hook read. The gate is woken by the owner only;
        the leash rings them itself."""
        if c.key in self.gone or not (c.cwd or codex_membership(c.key)) or event["sender"] == c.key or event["nick"] == c.nick:
            return False
        owner, text, verb, topics = event["nick"] == OWNER, event["text"], event["verb"], self.state.get(c.key, {})
        named = addressed(text, c.nick, c.role, topics)
        everyone = re.search(r"(?<![\w@])@all(?![\w-])", text, re.I)
        if owner:
            name = role_name(c.role)
            if (everyone or named or roll_call(text) or mentions(text, c.nick)
                    or name and re.search(rf"(?<![\w@-]){name}(?![\w-])", text, re.I)):
                return True
            lanes = [(x.nick, x.role, self.state.get(k, {})) for k, x in self.clients.items() if x.cwd or codex_membership(k)]
            if not names_nobody(text, lanes):
                return False
            live = {k for k, x in self.clients.items()
                    if k not in self.gone and (x.cwd or codex_membership(k)) and self.present(x)}
            lead = next((k for k in live if self.clients[k].role == "picard"), "")
            if answerer(self.events.previous_speaker(event["channel"], event["id"], OWNER), text, live, lead) == c.key:
                return True
            # The owner talks on with the session their last line here went to, even when another lane spoke between.
            last, keys = self.owner_to.get(event["channel"], (0, set()))
            return c.key in keys and event["id"] - last < OWNER_TALK_S * 10**9
        question = "?" in text
        if c.role == "gate" or not question and ACK.match(text):
            return False
        if everyone or verb == "Released:" and (named or topics.get(event["topic"], [""])[0] == "waiting"):
            return True
        if event["thread"]:
            req = self.events.request(event["thread"])
            if req and (c.key == req["requester"] and (question or verb in ("Reply:", "Done:", "Dropped:")) or
                        c.key in {req["owner"], *json.loads(req["targets"])} and (question or verb in ("Need:", "Assign:", "Reply:"))):
                return True
        if verb == "Need:" and mentions(text, c.nick):
            return True
        return named and (question or verb in ("Need:", "Assign:") or event["sender"].startswith(("from-", "irc-"))
                          or self.events.answers(event, c.key, c.nick))

    def asleep(self, event):
        """What lc say tells the sender of a plain line that names an idle session and wakes nobody."""
        idle = [x.nick for x in self.clients.values() if x.status == "idle" and x.role != "gate"
                and event["sender"] != x.key and addressed(event["text"], x.nick, x.role) and not self.asks(x, event)]
        if event["verb"] or not idle:
            return ""
        return f"idle, not woken by this line: {', '.join(idle)}. If they must act now, say Need: or ask a question."

    def inherit(self, c):
        """The first join of a handover's successor: the resources its predecessor waits for and its open requests
        become the successor's (succeed.sh writes the lineage file)."""
        try:
            with open(os.path.join(os.path.dirname(STATE), "lineage", c.key.upper())) as f:
                old = f.read().strip().split("\t")[1].lower()
        except (OSError, IndexError):
            return
        waits = {t: v for t, v in self.state.get(old, {}).items() if v[0] == "waiting"}
        for topic, value in waits.items():
            self.state[old].pop(topic)
            self.state.setdefault(c.key, {}).setdefault(topic, value)
        if waits and not self.state[old]:
            self.state.pop(old)
        moved = self.events.inherit(old, c.key)
        if waits or moved:
            print(f"handover {c.nick}: waits {sorted(waits)}, requests {moved}", flush=True)
            self.save()

    def fire_wakes(self):
        """Send the queued wakes that are due. The queue lives in events.sqlite3, so a restart keeps it."""
        for row in self.events.due_wakes():
            c = self.clients.get(row["recipient"])
            if c:
                asyncio.ensure_future(self.wake(c, row["channel"], row["nick"]))

    async def wake(self, c, chan, nick):
        """One nudge through the session's native cmux inbox: it reads the room at its next hook."""
        if not c.cwd or c.key in self.gone:
            return
        print(f"wake {c.nick}: {chan} {nick}", flush=True)
        surface = await asyncio.to_thread(surface_of, c.pid)
        if not surface:
            print(f"room delivery failed {c.nick}: no cmux surface for pid {c.pid}", file=sys.stderr, flush=True)
            return
        try:
            p = await asyncio.create_subprocess_exec(
                "cmux", "agent", "message", surface, "--from", nick, "--", ROOM_NUDGE,
                stdin=subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except OSError as e:
            print(f"room delivery failed {c.nick}: {e}", file=sys.stderr, flush=True)
            return
        try:
            stdout, stderr = await asyncio.wait_for(p.communicate(), 30)
            if p.returncode:
                detail = short((stderr or stdout).decode(errors="replace"), HOOK_CHARS)
                print(f"room delivery failed {c.nick}: {detail}", file=sys.stderr, flush=True)
            else:
                self.events.cost(c.key, "wake")
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            print(f"room delivery failed {c.nick}: timed out", file=sys.stderr, flush=True)

    async def scan(self):
        """Claude presence follows its process; Codex membership lasts until an explicit leave."""
        for path in glob.glob(os.path.join(STATE, "codex", "*.json")):
            key = "codex-" + os.path.basename(path)[:-5]
            if codex_membership(key) != path or key in self.clients:
                continue
            try:
                with open(path) as f:
                    membership = json.load(f)
                    chans = membership["chans"]
                if not isinstance(chans, list) or not all(isinstance(c, str) and chan_ok(c) for c in chans):
                    raise ValueError("invalid Codex channels")
                runtime = membership.get("runtime", {})
                if not isinstance(runtime, dict) or any(not isinstance(value, str) for value in runtime.values()):
                    raise ValueError("invalid Codex runtime")
                self.joins[key] = set(chans)
                self.codex_env[key] = runtime
                await self.client(key, membership.get("name") or "codex-" + key[-12:])
            except (OSError, ValueError, KeyError, TypeError, asyncio.TimeoutError) as e:
                print(f"membership {key}: {e}", file=sys.stderr, flush=True)
        # A session of a team repo joins at once. A session elsewhere (lex-claude has no team.json)
        # joins at its first line; from then on it stays, like a team lane, while its process lives,
        # and a bridge restart brings it back from nicks.json (joins).
        live = {}
        for d in sessions():
            if (d.get("kind", "interactive") == "interactive" and alive(d["pid"]) and d.get("cwd")
                    and (team_root(d["cwd"]) or d["sessionId"] in self.clients or d["sessionId"] in self.joins)):
                live[d["sessionId"]] = d
        for sid, d in live.items():
            self.gone.pop(sid, None)
            try:
                joined = sid not in self.clients
                c = await self.client(sid, d.get("name") or "lane-" + sid[:4])
                if joined:
                    self.inherit(c)
                c.cwd, c.status, c.pid = d["cwd"], d.get("status", ""), d["pid"]
                self.set_repo(c, await asyncio.to_thread(repo_name, c.cwd))
                role = await asyncio.to_thread(role_of, sid, c.cwd)
                if role != c.role:
                    c.role = role
                    self.save()
            except (OSError, ValueError, asyncio.TimeoutError) as e:
                print(f"session {sid}: {e}", file=sys.stderr, flush=True)
        now = time.monotonic()
        # A nick taken at the join got a suffix: the plain name comes back once nobody holds it.
        held = {c.nick.lower() for c in self.clients.values()}
        for sid in live:
            c = self.clients.get(sid)
            if c and c.nick != sanitize(c.name) and sanitize(c.name).lower() not in held:
                try:
                    await c.rename(sanitize(c.name))
                except (OSError, ValueError, asyncio.TimeoutError):
                    pass  # the next scan tries again
        pids = {d["pid"] for d in live.values()}
        for key, c in list(self.clients.items()):
            if self.in_lex(c) and "#lex" not in c.chans:
                self.join(c, "#lex")
            elif not self.in_lex(c) and "#lex" in c.chans:
                self.part(c, "#lex")
            membership = codex_membership(key)
            joined_codex = membership and os.path.isfile(membership)
            if c.cwd and key not in live:
                # A process that now runs another session (lc move, /new) has ended this one.
                if c.pid and (c.pid in pids or not alive(c.pid)) or now - self.gone.setdefault(key, now) > GONE_S:
                    self.quit(c)
            elif not c.cwd and not joined_codex and now - c.used > GONE_S:
                self.quit(c)
            elif joined_codex and now - c.used > 2 * SCAN_S and key not in self.codex_waking:
                if now - c.used > GONE_S and not c.away:
                    for chan in c.chans:
                        c.send(f"PART {chan}")
                    c.away = True
                pending = self.events.pending(key)
                asks = [r for r in pending if self.asks(c, r)]
                previous = self.codex_wakes.get(key, {})
                from codex import room_idle
                home = self.codex_env.get(key, {}).get("home") or os.path.expanduser("~/.codex")
                window = OWNER_WAKE_S if any(r["nick"] == OWNER for r in asks) else WAKE_S
                if (asks and previous.get("status") != "queued" and previous.get("event") != event_id(asks[0]["id"])
                        and time.time_ns() - self.events.last_wake(key) >= window * 10**9 and room_idle(key[6:], home)):
                    self.codex_waking.add(key)
                    self.events.woke(key)
                    asyncio.ensure_future(self.wake_codex(c, asks[0]["id"]))
        for key, leases in list(self.leases.items()):
            for word, lease in list(leases.items()):
                if lease.get("expires") and lease["expires"] <= time.time():
                    self.subs[key] = [w for w in self.subs.get(key, SUBS) if w != word]
                    del leases[word]
        self.fire_wakes()
        self.save()
        self.logger.send("LIST")

    async def wake_codex(self, c, event):
        """The native queue starts a loaded idle thread without touching its prompt box."""
        result = {"event": event_id(event), "status": "failed"}
        used = c.used
        process = None
        try:
            runtime = self.codex_env.get(c.key, {})
            env = dict(os.environ)
            if runtime.get("path"):
                env["PATH"] = runtime["path"]
            if runtime.get("home"):
                env["CODEX_HOME"] = runtime["home"]
            process = await asyncio.create_subprocess_exec(
                runtime.get("executable") or "codex", "queue", "--thread", c.key[6:], "--message",
                ROOM_NUDGE,
                env=env, stdin=subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            stdout, stderr = await asyncio.wait_for(process.communicate(), 15)
            if process.returncode:
                raise RuntimeError(short(stderr.decode(errors="replace"), HOOK_CHARS))
            result.update(status="queued", detail=short(stdout.decode(errors="replace"), HOOK_CHARS))
            self.events.cost(c.key, "wake")
        except (OSError, ValueError, RuntimeError, asyncio.TimeoutError) as e:
            if process and process.returncode is None:
                process.kill()
                await process.wait()
            result["detail"] = str(e) or "queue command timed out"
        finally:
            self.codex_waking.discard(c.key)
        if self.clients.get(c.key) is c and c.used == used and os.path.isfile(codex_membership(c.key)):
            self.codex_wakes[c.key] = result
            self.save()
        print(f"codex wake {c.nick}: {result['status']} {result.get('detail', '')}", flush=True)

    def quit(self, c):
        self.clients.pop(c.key, None)
        self.gone.pop(c.key, None)
        self.state.pop(c.key, None)
        try:
            c.send("QUIT")
            c.writer.close()
        except OSError:
            pass
        self.save()

    async def handle(self, reader, writer):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            if req["op"] in ("owner-say", "owner-cmd"):
                # This API is on the owner's mode-0600 Unix socket only.
                req.update(op=req["op"][6:], key="owner-phone", name=OWNER + "-phone")
            if req["op"] == "health":
                await self.logger.ping()
                writer.write((json.dumps({"ok": True, "role_roots": _common, "role_errors": _role_errors}) + "\n").encode())
                await writer.drain()
                writer.close()
                return
            if req["key"] not in self.clients and req.get("chans") is not None:
                self.joins[req["key"]] = {chan for chan in req["chans"] if chan_ok(chan)}
            if codex_membership(req["key"]) and req.get("runtime"):
                runtime = req["runtime"]
                if not isinstance(runtime, dict) or any(not isinstance(runtime.get(k), str) for k in ("path", "home", "executable")):
                    raise ValueError("invalid Codex runtime")
                self.codex_env[req["key"]] = runtime
            membership = codex_membership(req["key"])
            if membership:
                try:
                    with open(membership) as f:
                        req["name"] = json.load(f).get("name") or req["name"]
                except (OSError, ValueError):
                    pass
            c = await self.client(req["key"], req["name"])
            # A session's repo follows its session file; a Codex thread's or a script's, the cwd it says from.
            repo = c.repo if c.cwd else repo_name(req.get("cwd") or "")
            if membership:
                self.set_repo(c, repo)
            chan, info, ref = req.get("chan") or "", "", None
            if chan and not chan_ok(chan):
                raise ValueError("bad channel: use # followed by lowercase letters, digits, - or _")
            if req["op"] == "name":
                if req["text"]:
                    if not membership:
                        raise ValueError("Claude room names follow the native session name; use /rename or RenameSession")
                    name = req["text"]
                    if len(name) > NICK_MAX or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name):
                        raise ValueError(f"name must start with a letter and use at most {NICK_MAX} letters, digits, - or _")
                    if name.lower() in {OWNER.lower(), "room", "all"} | ROLE_GROUPS or any(
                            other.key != c.key and name.lower() in (other.nick.lower(), other.name.lower())
                            for other in self.clients.values()):
                        raise ValueError("name is already in use: " + name)
                    await c.rename(name)
                    c.name = name
                info = c.name
            elif req["op"] == "cmd":
                info = self.command(c.key, req["text"])
            elif req["op"] == "observe":
                item = json.loads(req["text"])
                if not all(isinstance(item.get(k), str) and item[k] for k in ("tool_id", "to", "message")):
                    raise ValueError("observation requires tool_id, to and message")
                text = "→ " + item["to"] + ": " + item["message"]
                if len(text.encode()) > 24000 or SECRET.search(text):
                    raise ValueError("observation is too large or contains a secret")
                chan, now = "#steps", time.time_ns()
                ref = self.events.append(now, chan, c.key, c.nick, "Observed:", "", text, [], observation=item["tool_id"])
                if ref == now:
                    self.join(c, chan)
                    for piece in message_pieces(text):
                        c.send(f"PRIVMSG {chan} :{piece}")
                    record(chan, c.nick, text, "m", now)
            elif req["op"] == "say":
                # One message: its lines stay together, a list written on one line is broken into its items.
                text = layout(req["text"])
                if SECRET.search(text):
                    raise ValueError("refused: the line looks like a secret")
                text, reached = self.address(text, req.get("to") or [])
                ref, info = self.publish(c, chan, text, repo=repo)
                info = "\n".join(x for x in (info, reached) if x)
                chan = self.events.get(event_id(ref))["channel"]
            elif req["op"] == "join":
                if chan == "#lex" and not self.in_lex(c):
                    raise ValueError(f"#lex holds only the sessions waiting for {OWNER}: say Need: {OWNER} <question>")
                self.join(c, chan)
                if chan in self.autojoins.get(c.key, []):
                    self.autojoins[c.key].remove(chan)
            elif req["op"] == "part":
                self.part(c, chan)
            elif req["op"] == "leave":
                path = codex_membership(c.key)
                if path:
                    try:
                        os.remove(path)
                    except FileNotFoundError:
                        pass
                self.quit(c)
                self.codex_wakes.pop(c.key, None)
                self.joins.pop(c.key, None)
            elif req["op"] != "poll":
                raise ValueError("unknown room operation")
            if req["op"] == "poll":
                if codex_membership(c.key):
                    from codex import clear_room_wakes
                    runtime = self.codex_env.get(c.key, {})
                    try:
                        removed = await asyncio.to_thread(clear_room_wakes, c.key[6:], ROOM_NUDGE,
                                                          runtime.get("executable") or "codex", runtime.get("home"))
                        if removed:
                            print(f"codex wake {c.nick}: removed {removed} obsolete nudges", flush=True)
                    except (OSError, ValueError, RuntimeError, TimeoutError) as e:
                        print(f"codex wake cleanup {c.nick}: {e}", file=sys.stderr, flush=True)
                self.codex_wakes.pop(c.key, None)
            if req["op"] != "leave":
                await c.writer.drain()
                path = codex_membership(c.key)
                if path:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    self.write("codex/" + c.key[6:] + ".json",
                               {"name": c.name, "chans": sorted(c.chans), "runtime": self.codex_env.get(c.key, {})})
            self.save()
            out = {"ok": True, "nick": c.nick, "chan": chan, "chans": sorted(c.chans), "info": info,
                   "event": event_id(ref) if ref else None}
        except Exception as e:  # the caller gets the reason, the bridge keeps serving
            out = {"ok": False, "err": f"{type(e).__name__}: {e}"}
        writer.write((json.dumps(out) + "\n").encode())
        await writer.drain()
        writer.close()

    def halt(self):
        """SIGTERM or SIGINT, run in the loop so held lines are logged between other lines."""
        self.release()
        raise SystemExit(0)

    async def run(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, self.halt)
        self.logger = Client(self, "room", "room log")
        for _ in range(50):
            try:
                await self.logger.connect("room")
                break
            except OSError:
                await asyncio.sleep(0.2)
        else:
            die(f"ngircd did not answer on 127.0.0.1:{PORT}")
        for chan, topic in TOPICS.items():
            self.logger.join(chan)
            self.logger.send(f"TOPIC {chan} :{topic}")
        if os.path.exists(SOCK):
            os.remove(SOCK)
        await self.scan()
        await asyncio.start_unix_server(self.handle, SOCK)
        os.chmod(SOCK, 0o600)
        while True:
            await self.scan()
            await asyncio.sleep(SCAN_S)


def serve():
    ngircd = shutil.which("ngircd") or "/opt/homebrew/sbin/ngircd"
    if not os.path.exists(ngircd):
        die("ngircd missing: brew install ngircd")
    os.makedirs(os.path.join(STATE, "seen"), exist_ok=True)
    conf = os.path.join(STATE, "ngircd.conf")
    with open(conf, "w") as f:
        f.write(CONF.format(port=PORT, state=STATE, nick=NICK_MAX))
    server = subprocess.Popen([ngircd, "-n", "-f", conf], stdin=subprocess.DEVNULL)

    def stop(*_):
        server.terminate()
        try:
            os.remove(SOCK)
        except OSError:
            pass
        os._exit(0 if _ else 1)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        asyncio.run(Bridge().run())
    except SystemExit:
        stop(signal.SIGTERM)
    finally:
        stop()


def me():
    """(key, name) of the caller: the Claude session above this process, a Codex process, Lex at a terminal, a script."""
    if os.environ.get("LC_ROOM_FROM"):
        name = os.environ["LC_ROOM_FROM"]
        return "from-" + sanitize(name), name
    if os.environ.get("CODEX_THREAD_ID"):
        sid = str(uuid.UUID(os.environ["CODEX_THREAD_ID"]))
        return "codex-" + sid, "codex-" + sid[-12:]
    by_pid = {d["pid"]: d for d in sessions()}
    pid = os.getpid()
    while pid > 1:
        if pid in by_pid:
            return by_pid[pid]["sessionId"], by_pid[pid].get("name") or "lane-" + by_pid[pid]["sessionId"][:4]
        r = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True).stdout.split(None, 1)
        if len(r) < 2:
            break
        if os.path.basename(r[1].strip()) == "codex":
            name = subprocess.run(["bash", os.path.join(HERE, "room.sh"), "__sender"], capture_output=True, text=True).stdout.strip()
            return f"codex-{pid}", name or f"codex-{pid}"
        pid = int(r[0])
    return ("lex", "Lex") if sys.stdin.isatty() else ("from-script", "script")


def here():
    """This process's working directory: a script's say goes to the channels of the team repo it runs in."""
    try:
        return os.getcwd()
    except OSError:
        return ""


def call(op, chan, text="", identity=None, **extra):
    key, name = identity or me()
    membership = codex_membership(key)
    req = {"op": op, "key": key, "name": name, "chan": chan, "text": text, "cwd": here(), **extra}
    if membership:
        req["runtime"] = {"path": os.environ.get("PATH", ""),
                          "home": os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"),
                          "executable": os.path.realpath(os.environ.get("CMUX_AGENT_LAUNCH_EXECUTABLE")
                                                         or shutil.which("codex") or "codex")}
        try:
            with open(membership) as f:
                req["chans"] = json.load(f)["chans"]
        except (OSError, ValueError, KeyError):
            pass
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(30)
    try:
        s.connect(SOCK)
        s.sendall((json.dumps(req) + "\n").encode())
        out = json.loads(s.makefile().readline() or "{}")
    except (OSError, ValueError) as e:
        die(f"irc down ({e}): nothing was sent. Use SendMessage; start it with lc irc up", 2)
    if not out.get("ok"):
        die(f"not sent: {out.get('err')}", 2)
    return out


def chan_and_rest(args):
    if args and args[0].startswith("#"):
        chan = args[0].lower()
        if not chan_ok(chan):
            die(f"bad channel {args[0]}: # then a-z, 0-9, - or _")
        return chan, args[1:]
    return "", args


def cmd_say(args):
    # --to counts wherever it stands: behind the text it was once said as words, and reached nobody.
    to, words = [], []
    args = iter(args)
    for arg in args:
        if arg != "--to":
            words.append(arg)
            continue
        name = next(args, "")
        if not name:
            die("--to needs a name. Nothing was sent.")
        to.append(name)
    chan, rest = chan_and_rest(words)
    text = " ".join(rest).strip()
    # A lone help flag is a question about the verb, never a room line.
    if not text or text in ("-h", "-help", "--help"):
        die("usage: lc say [--to NAME]... [#chan] TEXT")
    if SECRET.search(text):
        die("refused: the line looks like a secret (a key, a token, a password or the protected source). Nothing was sent.", 3)
    out = call("say", chan, text, to=to) if to else call("say", chan, text)
    print(f"said in {out['chan']} as {out['nick']}" + (f" ({out['event']})" if out.get("event") else "") +
          (f"\n{out['info']}" if out.get("info") else ""))


def cmd_read(args):
    chan, rest = chan_and_rest(args)
    chan = chan or "#general"
    n = int(rest[1]) if len(rest) == 2 and rest[0] == "-n" and rest[1].isdigit() else READ_LINES
    for ts, nick, text, _ in list(lines(chan))[-n:]:
        print(f"{time.strftime('%m-%d %H:%M', time.localtime(ts / 1e9))} {nick}: " + text.replace("\n", "\n    "))


def native_context(sid, text):
    removed = False

    def filter_message(match):
        nonlocal removed
        body = match[1].strip()
        if body == ROOM_NUDGE or body.startswith("[room ") and body.split("\n", 1)[-1].strip() == ROOM_NUDGE:
            removed = True
            return ""
        return match[0]

    text = re.sub(r"(?ms)^\[cmux agent message(?: \(\d+ of \d+\))?\].*?\n---\n(.*?)\n--- end of message [a-z0-9-]+ ---", filter_message, text).strip()
    if text:
        print(text)
    if removed:
        cmd_hook([sid, "--force"])


def cmd_hook(args):
    sid = args[0].lower()
    if not re.fullmatch(r"[a-z0-9_-]+", sid):
        return
    os.makedirs(os.path.join(STATE, "seen"), exist_ok=True)
    with open(os.path.join(STATE, "seen", sid + ".lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        events = Events(STATE) if os.path.isfile(os.path.join(STATE, "events.sqlite3")) else None
        try:
            hook_lines(args, events)
        finally:
            if events:
                events.close()


def hook_lines(args, events):
    """Lines a lane has not seen: calls, lines naming it and Lex's lines, at most HOOK_LINES, at most every HOOK_FLOOR_S."""
    sid = args[0].lower()
    seen_path = os.path.join(STATE, "seen", sid)
    try:
        if "--force" not in args and time.time() - os.path.getmtime(seen_path) < HOOK_FLOOR_S:
            return
        with open(seen_path) as f:
            seen = int(f.read().strip() or 0)
    except (OSError, ValueError):
        seen = None
    refresh_roles(sid)
    try:
        with open(os.path.join(STATE, "nicks.json")) as f:
            mine = json.load(f)[sid]
    except (OSError, ValueError, KeyError):
        return
    try:
        with open(os.path.join(STATE, "nicks.json")) as f:
            every = json.load(f)
    except (OSError, ValueError):
        every = {}
    first = seen is None
    cutoff = time.time_ns()
    if first:
        seen = cutoff - 3 * 3600 * 10**9
    archive = {r["id"]: r for r in events.rows(seen)} if events else {}
    if len(archive) == PAGE_SIZE:
        cutoff = min(cutoff, max(archive))
    recipients = events.recipients(seen, cutoff) if events else {}
    settled = events.settled(sid, seen) if events else set()
    subs, topics = set(mine.get("subs", SUBS)), set(mine.get("topics", []))
    views = set(mine.get("views", [])) | {"#general", "#room"}
    owner = every.get("_owner", OWNER)
    lanes = [v for k, v in every.items() if not k.startswith("_")]
    live = {k for k, v in every.items() if not k.startswith(("_", "from-")) and v.get("present", True) is True}
    lead = next((k for k, v in every.items() if not k.startswith("_") and v.get("role") == "picard"), "")
    rows, extra = [], {}
    for chan in sorted(set(mine["chans"]) | views | {r["channel"] for r in archive.values()}):
        history = {r[0]: r for r in lines(chan, seen - CONTEXT_S * 10**9) if not r[3] and r[0] <= cutoff}
        history.update({ts: (ts, r["nick"], r["text"], "") for ts, r in archive.items()
                        if r["channel"] == chan and ts <= cutoff and r["verb"] != "Observed:"})
        said = sorted(history.values())
        for i, (ts, nick, text, _) in enumerate(said):
            # Its own lines are left out; so are the record of a ring (its lanes got the ring) and mirrors.
            if ts <= seen or ts in settled or nick == mine["nick"]:
                continue
            archived = archive.get(ts)
            if archived and archived["verb"] == "Observed:":
                continue
            if archived and archived["sender"] == sid:
                continue
            verb, topic = parse(text, every.get("_verbs", list(VERBS)))
            earlier = [r for r in said[:i] if r[1] != owner]
            previous = events.previous_speaker(chan, ts, owner) if events and nick == owner else None
            unaddressed = nick == owner and names_nobody(text, [(v["nick"], v.get("role", ""), v.get("topics", [])) for v in lanes])
            answers_me, tag = False, ""
            if unaddressed:
                # One session answers a line to nobody (answerer); the others stay quiet on a question.
                if previous or not earlier:
                    who = answerer(previous, text, live, lead)
                else:
                    who = sid if earlier[-1][1] == mine["nick"] else ""
                answers_me = who == sid
                if answers_me:
                    asked = text.rstrip().endswith("?") and not (previous and previous["sender"] == sid)
                    tag = f" [{owner} names nobody: " + ("you answer this question]" if asked else "this answers your line before it]")
                elif who and text.rstrip().endswith("?"):
                    tag = f" [{owner} names nobody: {every[who]['nick']} answers it; do not answer]"
            replay = archived and nick != owner and not archived["thread"] and mine.get("feed", FEED) == "all" and chan in mine["chans"] and chan not in views
            if archived and sid not in recipients.get(ts, set()) and not answers_me and not replay:
                continue
            if archived and not answers_me:
                rows.append((ts, chan, nick, text + tag))
            elif nick == owner or mentions(text, mine["nick"], mine.get("role", ""), topics) or "@all" in text or answers_me:
                rows.append((ts, chan, nick, text + tag))
            elif verb:
                # A verb line is shown to the lanes subscribed to its verb or topic, or with a status on its topic.
                if archived or matches(subs, verb, topic) or topic in topics:
                    rows.append((ts, chan, nick, text))
                continue
            elif not first and chan not in views - {"#general"} and (chan != "#general" or mine.get("feed", FEED) == "all"):
                # Talk: #general, and the channels this lane joined (a lead's, a topic's).
                rows.append((ts, chan, nick, text))
            else:
                continue
            if verb or (mine.get("feed", FEED) == "focused" and nick != owner):
                continue
            # Talk comes with the verb lines said just before it that this lane was not shown, so it can be followed.
            for r in said[max(0, i - CONTEXT_LINES):i]:
                if r[1] == owner and r[0] in archive and sid not in recipients.get(r[0], set()):
                    continue
                v, t = parse(r[2], every.get("_verbs", list(VERBS)))
                if r[1] != mine["nick"] and v and not (v in subs or t in subs or t in topics) and not mentions(r[2], mine["nick"], mine.get("role", ""), topics):
                    extra.setdefault((ts, chan), {})[(r[0], chan)] = (r[0], chan, r[1], short(r[2]) + " [earlier line, for context]")
    rows.sort()
    latest, superseded = {}, []
    for row in rows:
        ts = row[0]
        entry = archive.get(ts, {})
        if entry.get("verb") == "Update:" and not entry.get("thread"):
            key = (entry["sender"], entry["topic"])
            if key in latest:
                superseded.append((latest[key], ts))
            latest[key] = ts
    replaced = {old for old, _ in superseded}
    rows = [r for r in rows if r[0] not in replaced]
    def own(nick, text):
        return nick == owner or roll_call(text) or addressed(text, mine["nick"], mine.get("role", ""), topics)

    def cut(nick, text):
        return text if len(text) <= (HOOK_OWN_CHARS if own(nick, text) else HOOK_CHARS) else text[:HOOK_CHARS] + "…"

    def fit(queue, size=0):
        """The rows from the head of the queue that one block holds; the rest stay unread."""
        got = []
        for r in queue:
            size += len(cut(r[2], r[3])) + 60  # its time, channel, nick and event id
            if got and size > HOOK_BLOCK_CHARS:
                break
            got.append(r)
        return got, size

    # A backlog of talk must not hold back a line for this lane, nor the release it waits for.
    priority = [r for r in rows if r[0] in archive and (own(r[2], r[3]) or archive[r[0]]["verb"] == "Released:")]
    chosen, size = fit((priority + [r for r in rows if r not in priority])[:HOOK_LINES])
    pending = len(rows) - len(chosen)
    omitted = [r[0] for r in rows if r not in chosen]
    next_seen = min(omitted) - 1 if omitted else cutoff
    rows = chosen
    shown = {(r[0], r[1]) for r in rows}
    context = {}
    for key in shown:
        context.update(extra.get(key, {}))
    spare = HOOK_LINES - len(rows)
    rows += [] if pending else fit([row for key, row in sorted(context.items()) if key not in shown][:spare], size)[0]
    rows.sort()
    if rows or (first and every.get("_who")):
        # The how-to text goes in full once per HEAD_EVERY per session (and after a restart of the hook state);
        # in between, one short line carries the same commands, so a busy lane does not pay for it on every tool call.
        head_path = seen_path + ".head"
        try:
            full = time.time() - os.path.getmtime(head_path) > HEAD_EVERY
        except OSError:
            full = True
        owner_line = any(r[2] == owner for r in rows)
        if full:
            head = "[room] Lines from IRC, not typed in this chat. Reply: lc say [#chan] \"<text>\". Omit your nick; do not repeat room replies in this chat. Prefer reactions for simple acknowledgements. Full message: lc irc get EVENT. React: lc irc react EVENT EMOJI (👀 read, 👍 agree, 🔧 working, ✅ done, ⏳ waiting, ❓ question). Requests: Taking: ID accepts; Done: ID result + evidence finishes."
            if owner_line:
                head += (f" Lines from {owner} are the owner's: react to each at once with lc irc react EVENT 👀, do what it asks of you,"
                         " then react ✅. For an ack or a small change to your own setup the reaction is the whole answer: the turn ends with no text (TEAM.md, Talking)."
                         " The react reply lists who else reacted and who has not yet. Answer in the room only what the owner asked the room.")
            try:
                open(head_path, "w").close()
            except OSError:
                pass
        else:
            head = "[room] IRC lines, not this chat (lc say; lc irc react EVENT EMOJI; lc irc get EVENT)."
            if owner_line:
                head += f" {owner}'s lines: react 👀, do it, react ✅; an ack ends with no text."
        if full and events:
            wakes, reads, chars = events.hour_cost(sid)
            head += (f"\nRoom cost to you in the last hour: {wakes} wakes, {reads} room reads of {chars} characters"
                     f" (about {chars // 4} tokens at 4 characters a token).")
        if first and every.get("_who"):
            head += "\nIn use now (lc irc who):\n" + every["_who"]
        more = f"\n({pending} unread lines remain for the next room read)" if pending else ""
        body = "\n".join(
            f"{time.strftime('%H:%M', time.localtime(ts / 1e9))} {chan} {nick}: {cut(nick, text)}" +
            (f" [{event_id(ts)}]" if ts in archive else "")
            for ts, chan, nick, text in rows)
        output = f"{head}\n{body}{more}"
        print(output, flush=True)
        if events:
            events.cost(sid, "hook", len(output))
    if events:
        events.emitted(sid, [r[0] for r in rows])
        replacements = dict(superseded)
        for old in replacements:
            new = replacements[old]
            while new in replacements:
                new = replacements[new]
            replacements[old] = new
        events.coalesced(sid, replacements.items())
    try:
        with open(seen_path, "w") as f:
            f.write(str(next_seen))
    except OSError:
        return


def cmd_sendmessage(hook):
    """PreToolUse on SendMessage (docs/design-one-room.md, rule 5): a message from a team-repo session to a session
    live in the room goes to the room as one @TO line, and the tool call is denied once the bridge returns the
    event id. A target outside the room, a session outside a team repo or a failed post lets the call through."""
    tool = hook.get("tool_input") or {}
    to, message = tool.get("to"), tool.get("message")
    sid = str(hook.get("session_id", "")).lower()
    if hook.get("tool_name") != "SendMessage" or not isinstance(to, str) or not isinstance(message, str) or not message.strip():
        return
    session = next((x for x in sessions() if x["sessionId"] == sid and x.get("kind", "interactive") == "interactive"), None)
    if not session or not team_root(hook.get("cwd") or session.get("cwd") or "") or SECRET.search(message):
        return
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            out = call("say", "", layout(message), identity=(sid, session["name"]), to=[to])
    except SystemExit:
        return
    if not out.get("event"):
        return
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"Sent to the room instead, as {out['event']} in {out['chan']} (@{to}): the room "
                                    "reaches every session on every account and keeps the history. Do not resend it."
                                    + "".join("\n" + x for x in out.get("info", "").split("\n") if x.startswith("idle, "))}}))


def bridge_healthy():
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(2)
            s.connect(SOCK)
            s.sendall(b'{"op": "health"}\n')
            with s.makefile() as f:
                return json.loads(f.readline()).get("ok") is True
    except (OSError, ValueError):
        return False


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def cmd_up():
    os.makedirs(STATE, exist_ok=True)
    path = os.pathsep.join(dict.fromkeys(["/opt/homebrew/sbin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))
    with open(PLIST, "w") as f:
        f.write(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>{LABEL}</string>
<key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>{os.path.join(HERE, "room-irc.py")}</string><string>serve</string></array>
<key>EnvironmentVariables</key><dict><key>PATH</key><string>{path}</string></dict>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>StandardOutPath</key><string>{STATE}/bridge.out</string>
<key>StandardErrorPath</key><string>{STATE}/bridge.out</string>
</dict></plist>
""")
    uid = os.getuid()
    launchctl("bootout", f"gui/{uid}/{LABEL}")
    # bootout returns before the old job is gone, and bootstrap fails (error 5) until it is.
    for _ in range(50):
        r = launchctl("bootstrap", f"gui/{uid}", PLIST)
        if r.returncode == 0:
            break
        time.sleep(0.2)
    else:
        die(f"launchctl bootstrap failed: {r.stderr.strip()}")
    for _ in range(50):
        if bridge_healthy():
            print(f"room up: 127.0.0.1:{PORT}, channels #general, #lex and #<repo>, #<repo>-gate per team repo. Client: lc irc client")
            return
        time.sleep(0.2)
    die(f"the bridge did not come up: read {STATE}/bridge.out")


# weechat set up for the room: one server, the channels, joins and channel details hidden, and a
# message shown as a blank line, the name and time, then the text at full width.
CLIENT = [
    "/server add room 127.0.0.1/{port} -notls -nicks={owner} -autoconnect -autojoin={chans}",
    "/set irc.look.server_buffer merge_with_core",
    "/filter addreplace joinquit * irc_join,irc_part,irc_quit,irc_nick *",
    "/filter addreplace roominfo * irc_329,irc_333,irc_366,irc_353 *",
    '/set weechat.look.highlight_disable_regex "{home}"',
    '/set weechat.look.buffer_time_format ""',
    "/set weechat.look.prefix_align none",
    '/set weechat.look.prefix_suffix ""',
    '/set weechat.look.prefix_same_nick ""',
    "/set weechat.look.buffer_notify_default message",
    "/bar hide nicklist",
    # An empty row between the last message and the status bar.
    "/bar add spacer window bottom 1 0 spacer_blank",
    "/bar set spacer priority 800",
    "/bar add room_rule window bottom 1 0 room_divider",
    "/bar set room_rule priority 780",
    "/bar set input color_bg 234",
    "/bar set spacer color_bg 234",
    '/set weechat.bar.input.items "  [input_prompt]+(away),[input_search],[input_paste],input_text"',
    "/bar set input priority 900",
    "/bar add room_input_gap window bottom 1 0 spacer_blank",
    "/bar set room_input_gap priority 950",
    "/bar set room_input_gap color_bg 234",
    "/bar set status priority 1000",
    "/bar add room_bottom window bottom 1 0 spacer_blank",
    "/bar set room_bottom priority 1100",
    "/bar set room_bottom color_bg 234",
    "/mute /trigger del slack",
    "/mute /trigger del slack_hdr",
    "/set weechat.color.chat_highlight default",
    "/set weechat.color.chat_highlight_bg default",
    # A click on a name in a message's header brings that lane's cmux tab to the front.
    "/set weechat.look.mouse on",
    "/mouse enable",
    "/key bindctxt mouse @chat(irc.room.*):button1 hsignal:room_go",
    '/trigger addreplace room_go hsignal room_go "${{_chat_line_tags}} =~ slack_hdr" "" "/exec -bg -nosh python3 {here}/room-irc.py go ${{_chat_word}}"',
    # The client script owns the layout, mentions, reactions and completion.
    '/set weechat.completion.default_template "%(nicks)|%(irc_channels)|%(room_at)"',
    '/set weechat.completion.nick_completer ""',
    # @pic completes to @Picard: an identity name is capitalised, and the owner types lowercase.
    "/set weechat.completion.case_sensitive off",
    # Accounts on this Mac and their usage, refreshed by room_at every 5 minutes.
    "/bar add room_accounts root right 0 1 room_members,room_accounts",
    "/bar set room_accounts items room_members,room_accounts",
    "/bar set room_accounts color_bg 234",
    "/mute /script unload room_at",
    "/script load room_at.py",
    "/save",
    "/connect room",
]


def fifo_dirs():
    dirs = [os.path.join(os.environ["XDG_RUNTIME_DIR"], "weechat")] if os.environ.get("XDG_RUNTIME_DIR") else []
    return [*dirs, os.path.expanduser("~/.cache/weechat")]


def cmd_client_install():
    """Copy room-client.py into weechat's autoload, then reload it in every running weechat.

    lc update runs this, so the owner's open client never keeps an old script."""
    scripts = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "weechat", "python", "autoload")
    os.makedirs(scripts, exist_ok=True)
    shutil.copyfile(os.path.join(HERE, "room-client.py"), os.path.join(scripts, "room_at.py"))
    reloaded = 0
    for fifo in [f for d in fifo_dirs() for f in glob.glob(os.path.join(d, "weechat_fifo_*"))]:
        try:
            # A pipe whose weechat is gone has no reader: ENXIO, skipped instead of blocking.
            fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            continue
        with os.fdopen(fd, "w") as f:
            f.write("*/python reload room_at\n")
        reloaded += 1
    print(f"room client: {os.path.join(scripts, 'room_at.py')}, reloaded in {reloaded} running weechat")


ROWS_LOCK = os.path.join(STATE, "rows.lock")


def cmd_row(args):
    """Set this lane's row in the owner's lanes table. It writes rows.json only: no room line, no wake."""
    usage = 'usage: lc irc row PERCENT|- "next action" "blocker or -" | lc irc row clear'
    # "-" is a standing lane (the memory lane, the gate, a reader): no percent, shown as "standing".
    if args != ["clear"] and (len(args) != 3 or not (args[0] == "-" or re.fullmatch(r"\d{1,3}%?", args[0]) and int(args[0].rstrip("%")) <= 100)):
        die(usage)
    key, name = me()
    if key == "lex" or key.startswith("from-"):
        die("a row belongs to a lane: run it from the lane's own session")
    clean = lambda t: " ".join(t.split())[:300]
    os.makedirs(STATE, exist_ok=True)
    path = os.path.join(STATE, "rows.json")
    with open(ROWS_LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path) as f:
                rows = json.load(f)
        except (OSError, ValueError):
            rows = {}
        if args == ["clear"]:
            rows.pop(key, None)
        else:
            rows[key] = {"name": name, "pct": None if args[0] == "-" else int(args[0].rstrip("%")), "next": clean(args[1]),
                         "blocker": "" if args[2].strip() in ("", "-") else clean(args[2]), "at": int(time.time())}
        # Rows of ended sessions are dropped here; the client hides them at once. A Claude session is
        # live while its session file exists, a Codex thread while the bridge lists it.
        live = {d["sessionId"] for d in sessions()}
        try:
            with open(os.path.join(STATE, "nicks.json")) as f:
                live |= {k for k in json.load(f) if k.startswith("codex-")}
        except (OSError, ValueError):
            pass
        rows = {k: v for k, v in rows.items() if k in live or k == key}
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(rows, f)
        os.replace(tmp, path)
    if args != ["clear"]:
        pct = "standing" if rows[key]["pct"] is None else f"{rows[key]['pct']}%"
    print(f"row {name}: " + ("cleared" if args == ["clear"] else f"{pct} | {rows[key]['next']} | {rows[key]['blocker'] or '-'}"))


def cmd_client():
    """Start weechat on the room. A child writes the setup into weechat's command pipe once it is there."""
    weechat = shutil.which("weechat")
    if not weechat:
        die("weechat missing: brew install weechat")
    cmd_client_install()
    try:
        with open(os.path.join(STATE, "nicks.json")) as f:
            views = {chan for v in json.load(f).values() if isinstance(v, dict) for chan in v.get("views", [])}
    except (OSError, ValueError):
        views = set()
    # The views of the live sessions: each team repo's #<repo> and #<repo>-gate, and the views lanes added.
    chans = ",".join(["#lex", "#general", *sorted(views), "#room", "#steps"])
    if os.fork() == 0:
        pid = os.getppid()
        fifos = [os.path.join(d, f"weechat_fifo_{pid}") for d in fifo_dirs()]
        for _ in range(100):
            fifo = next((f for f in fifos if os.path.exists(f)), "")
            if fifo:
                with open(fifo, "w") as f:
                    for line in CLIENT:
                        f.write("*" + line.format(port=PORT, owner=OWNER, home=os.path.expanduser("~"), here=HERE, chans=chans) + "\n")
                break
            time.sleep(0.2)
        os._exit(0)
    os.execv(weechat, ["weechat"])


def cmd_go(args):
    """Bring the cmux tab of a lane to the front: the owner's click on a name in lc irc client."""
    want = sanitize(args[0].strip("@,:;.()"))
    live = subprocess.run(["bash", os.path.join(HERE, "room.sh"), "__live"], capture_output=True, text=True).stdout
    surface = next((r[3] for r in (row.split("\t") for row in live.splitlines()) if len(r) > 3 and r[3] and sanitize(r[0]) == want), "")
    if not surface:
        die(f"no live lane named {want} in cmux")
    tree = json.loads(subprocess.run(["cmux", "--json", "tree", "--all"], capture_output=True, text=True).stdout)
    for w in tree["windows"]:
        for ws in w["workspaces"]:
            for pane in ws["panes"]:
                if surface in pane.get("surface_refs", []):
                    if "--dry" not in args:
                        for cmd in (["focus-window", "--window", w["ref"]], ["select-workspace", "--workspace", ws["ref"], "--window", w["ref"]],
                                    ["focus-pane", "--pane", pane["ref"], "--workspace", ws["ref"], "--window", w["ref"]]):
                            subprocess.run(["cmux", *cmd], capture_output=True)
                    print(f"{want}: {ws['title']} ({ws['ref']})")
                    return
    die(f"surface {surface} of {want} is not in the cmux tree")


def cmd_down():
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if os.path.exists(PLIST):
        os.remove(PLIST)
    print("room down")


def cmd_status():
    up = bridge_healthy()
    print(f"bridge: {'up' if up else 'down'} (127.0.0.1:{PORT})")
    if not up:
        sys.exit(2)
    try:
        with open(os.path.join(STATE, "nicks.json")) as f:
            nicks = json.load(f)
    except (OSError, ValueError):
        nicks = {}
    for v in sorted((v for k, v in nicks.items() if not k.startswith("_") and v.get("present", True)), key=lambda v: v["nick"]):
        wake = v.get("wake")
        detail = f"; wake {wake['status']}: {wake.get('detail', '')}" if wake else ""
        print(f"{v['nick']}\t{' '.join(v['chans'])}{detail}")


def main(argv):
    cmd, args = (argv[0] if argv else ""), argv[1:]
    if cmd == "serve":
        serve()
    elif cmd == "say":
        cmd_say(args)
    elif cmd == "read":
        cmd_read(args)
    elif cmd == "name":
        print(call("name", "", " ".join(args))["info"])
    elif cmd in ("who", "sub", "unsub", "subs", "view", "unview", "views", "verb", "verbs", "feed",
                 "request", "get", "thread", "receipts", "react", "unreact", "reactions", "board", "check", "metrics"):
        print(call("cmd", "", shlex.join(argv))["info"])
    elif cmd in ("join", "part") and args and chan_ok(args[0].lower()):
        print(f"{cmd} {args[0].lower()} as {call(cmd, args[0].lower())['nick']}")
    elif cmd == "poll":
        call("poll", "")
        cmd_hook([me()[0], "--force"])
    elif cmd == "leave":
        print(f"left as {call('leave', '')['nick']}")
    elif cmd == "go" and args:
        cmd_go(args)
    elif cmd == "row":
        cmd_row(args)
    elif cmd == "client-install":
        cmd_client_install()
    elif cmd == "hook" and args:
        cmd_hook(args)
    elif cmd == "native-context" and args:
        native_context(args[0].lower(), sys.stdin.read())
    elif cmd == "observe":
        hook = json.load(sys.stdin)
        if hook.get("hook_event_name") != "PostToolUse" or hook.get("tool_name") != "SendMessage":
            return
        sid = str(hook.get("session_id", "")).lower()
        session = next((s for s in sessions() if s["sessionId"] == sid and s.get("kind") == "interactive"), None)
        tool = hook.get("tool_input", {})
        if session and hook.get("tool_use_id") and tool.get("to") and tool.get("message"):
            call("observe", "#steps", json.dumps({"tool_id": hook["tool_use_id"], "to": tool["to"], "message": tool["message"]}),
                 identity=(sid, session["name"]))
    elif cmd == "sendmessage":
        cmd_sendmessage(json.load(sys.stdin))
    elif cmd == "roles-sync":
        refresh_roles(args[0].lower() if args else "")
    elif cmd in ("up", "down", "status", "client"):
        {"up": cmd_up, "down": cmd_down, "status": cmd_status, "client": cmd_client}[cmd]()
    else:
        die(__doc__.split("\n\n")[1])


if __name__ == "__main__":
    main(sys.argv[1:])
