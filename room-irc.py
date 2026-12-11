#!/usr/bin/env python3
"""The lanes' room: a local IRC server (ngircd) and the bridge that puts every session in it.

  room-irc.py serve                    launchd runs this: starts ngircd, holds one nick per live session
  room-irc.py say [#chan] TEXT         post as the session this runs under (channel by the opening call, else #general)
  room-irc.py ring [#chan] TEXT        the record of a ring room.sh delivered: logged, wakes nobody
  room-irc.py read [#chan] [-n N]      the last N lines of a channel (default #general, 50)
  room-irc.py join|part #chan          this session joins or leaves a channel
  room-irc.py poll|leave              read this session's new lines, or leave the room
  room-irc.py who [TOPIC]              who uses and who waits for what
  room-irc.py sub|unsub WORD...        this session's hook also shows lines with that verb or topic; subs lists them
  room-irc.py view #chan WORD...       a channel that shows the lines with those verbs or topics; unview, views
  room-irc.py verb Name: using|waiting|clear|none   a new verb and what it does to the speaker's status; verbs
  room-irc.py hook SESSION_ID          new lines for a lane, for room-inbox.sh's additionalContext
  room-irc.py up|down|status           install and start, or stop, the launchd job
  room-irc.py client                   weechat on the room, set up for it (the owner's view)
  room-irc.py go NAME                  bring that lane's cmux tab to the front

A line opens with a verb (Using:, Waiting:, Released:, Taking:, Landed:, Need:, any "Word:") and the
word after it is its topic. Using: and Waiting: give the speaker that status on the topic, Released:
clears it and tells the lanes waiting for it. Need: Lex <question> is an ask to the owner: it goes to
#lex, notifies them and holds the lane ("needs lex") until the owner answers it by name. A channel is a view: #general (talk and asks), #using,
#work, #gate, one per topic in use (#dev0), #lead-<name>, and any a lane or Lex adds (lc irc view).
#room takes the same settings typed as text.

The server listens on 127.0.0.1 only. Lex reads and writes with any IRC client on that port.

The bridge keeps a nick per live Claude session of a team repo (a cwd under a checkout with
.claude/team.json), keyed by session id: a rename or lc move is a NICK change. Codex threads
join by CODEX_THREAD_ID; scripts and Lex's shell get a nick at their first say.
State in ~/.claude/lex-claude/state/irc:
  <channel>.log   "epoch ns<TAB>nick<TAB>text", newest LOG_MAX bytes; "r" after the time marks a ring's record
  nicks.json      session id -> nick, name, channels, topics and subscriptions, for the hook
  room.json       statuses, subscriptions, added verbs and views
  seen/<sid>      the last line a lane's hook showed

A lane's hook shows it the talk of #general and of the channels it joined, the lines whose verb
or topic it is subscribed to (Need:, Taking:, Dropped: at first), the lines about a topic it has a
status on, and any line that names its nick. An idle lane is woken (lc room --to) only by a line that names its nick, or by
Lex's @all; the gate is never woken from here (team/TEAM.md, Gate queue).
"""

import asyncio
import glob
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid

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
HOOK_LINES = 40
HOOK_CHARS = 300
CONTEXT_LINES = 3  # the lines before a talk line that go with it, each cut at CONTEXT_CHARS
CONTEXT_CHARS = 200
CONTEXT_S = 900
PIECE = 380  # Payload bytes, leaving space for the server prefix, channel and CRLF.
MORE = "\u2060"  # word joiner, zero width: opens every piece of a message after its first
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
    "#general": f"Talk and asks, read at each lane's next step. Need: <lane> wakes that lane. Only {OWNER}'s @all wakes other idle lanes; the gate is exempt.",
    "#using": "Shared resources. Using: a lane works on it now. Waiting: wants it. Released: free again.",
    "#work": "Work log. Taking: a lane starts a piece of work. Landed: it is on main. Dropped / Stood down: stopped.",
    "#gate": "Review queue. Filed: a lane asks for a review. gate -> lane: id: PASS, FIX or REJECT is the verdict.",
    "#lex": "Asks to the owner. Need: Lex <question> puts the lane on hold here until Lex answers it by name.",
    "#room": "Control. Type: who [topic] | views | view #chan word... | unview #chan | verbs | verb Name: using|waiting|clear|none | help",
}
# A verb is the call a line opens with; the word after it is the line's topic ("Using: dev0 ..." is about dev0).
# What a verb does to the speaker's status on that topic. A lane can add verbs (lc irc verb).
VERBS = {"Using:": "using", "Waiting:": "waiting", "Released:": "clear", "Taking:": "", "Landed:": "", "Dropped:": "",
         "Need:": "", "Filed:": "", "Stood down": ""}
# A view is a channel that shows the lines of some verbs or topics. A line goes to the first view
# that lists its verb (its home, logged there), else to #general, and is mirrored to every other
# view that lists its verb or topic and, for a verb that sets a status, to the topic's own channel.
VIEWS = {"#using": ["Using:", "Waiting:", "Released:"], "#work": ["Taking:", "Landed:", "Dropped:", "Stood down"], "#gate": ["Filed:"]}
# What a lane's hook shows it with no subscription of its own: asks, and what stops two lanes doing one piece of work.
SUBS = ["Need:", "Taking:", "Dropped:"]
HELP = ("who [topic] | sub word... | unsub word... | subs | view #chan word... | unview #chan | views | "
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
            out.append(d)
    return out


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


_common = {}


def role_of(sid, cwd):
    """The team role (gate, memory, lead, lane) lc team role recorded for a session, else ""."""
    if cwd not in _common:
        r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd, capture_output=True, text=True)
        _common[cwd] = "" if r.returncode else r.stdout.strip()
    for name in (sid, sid.upper()):
        try:
            with open(os.path.join(_common[cwd], "lc-team", "roles", name)) as f:
                return f.read().strip()
        except OSError:
            pass
    return ""


async def notify(title, text):
    """A desktop notification, best effort."""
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
    first, bold, colour = True, False, ""
    for row in text.split("\n"):
        tokens = re.findall(r"\x03\d{0,2}(?:,\d{1,2})?|.", (pills if first else "") + paint(row))
        while True:
            prefix = ("" if first else MORE) + ("\x02" if bold else "") + colour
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
            while tokens and tokens[0] == " ":
                tokens.pop(0)
            for token in part:
                if token == "\x02":
                    bold = not bold
                elif token.startswith("\x03"):
                    colour = token if len(token) > 1 else ""
                elif token == "\x0f":
                    bold, colour = False, ""
            yield prefix + "".join(part) + ("\x0f" if bold or colour else "")
            first = False
            if not tokens:
                break


def record(chan, nick, text, flag=""):
    """Append one line to the channel log; a line that looks like a secret is logged as refused.
    A letter after the time marks a line the hook leaves out: r the record of a ring (room.sh),
    m the mirror of a line whose home is another channel."""
    if SECRET.search(text):
        text = "[refused: the line looked like a secret]"
    path = log_path(chan)
    with open(path, "a") as f:
        row = text.replace("\n", "\\n")
        f.write(f"{time.time_ns()}{flag}\t{nick}\t{row}\n")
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


def before(chan, ts=None):
    """The lines said in a channel in the CONTEXT_S before ts (now when None), oldest first, mirrors and ring records left out."""
    end = ts or time.time_ns() + 1
    return [r for r in lines(chan, end - CONTEXT_S * 10**9) if r[0] < end and not r[3]]


def short(text, n=CONTEXT_CHARS):
    text = " ".join(text.split())
    return text[:n] + ("…" if len(text) > n else "")


def mentions(text, nick, role="", topics=()):
    """Whether a line is addressed to a lane: by its nick, by its role (@lead, @leads, @memory) or by a
    topic it has a status on (@dev0)."""
    if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(nick)}(?![A-Za-z0-9_-])", text):
        return True
    groups = {g.lower() for g in re.findall(r"@([A-Za-z0-9_-]+)", text)}
    return bool(groups & ({role, role + "s"} if role else set()) or groups & set(topics))


class Client:
    """One IRC connection: a nick, its channels, and a reader that answers PING."""

    def __init__(self, bridge, key, name):
        self.bridge, self.key, self.name = bridge, key, name
        self.nick, self.chans, self.writer, self.used = "", set(), None, time.monotonic()
        self.cwd, self.status, self.role = "", "", ""
        self.pings = {}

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
                elif self is self.bridge.logger:
                    self.bridge.heard(line)
        except (ConnectionError, OSError):
            pass
        self.bridge.dropped(self)

    def join(self, chan):
        if chan not in self.chans:
            self.send(f"JOIN {chan}")
            self.chans.add(chan)

    def rename(self, want):
        if want != self.nick:
            self.send(f"NICK {want}")
            self.nick = want


class Bridge:
    def __init__(self):
        self.clients = {}  # key -> Client; a Claude session's key is its session id
        self.logger = None
        self.gone = {}  # session id -> when its process was last seen missing
        self.joins = self.load_joins()
        self.load_room()

    def load_joins(self):
        try:
            with open(os.path.join(STATE, "nicks.json")) as f:
                return {k: set(v.get("chans", [])) for k, v in json.load(f).items() if not k.startswith("_")}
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
        self.verbs = {**VERBS, **d.get("verbs", {})}
        self.views = {**VIEWS, **d.get("views", {})}

    def write(self, name, data):
        tmp = os.path.join(STATE, name + ".tmp")
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, os.path.join(STATE, name))

    def save(self):
        self.write("room.json", {
            "status": self.state, "subs": self.subs,
            "verbs": {k: v for k, v in self.verbs.items() if VERBS.get(k) != v},
            "views": {k: v for k, v in self.views.items() if VIEWS.get(k) != v}})
        data = {k: {"nick": c.nick, "name": c.name, "role": c.role, "chans": sorted(c.chans), "topics": sorted(self.state.get(k, {})),
                    "subs": self.subs.get(k, SUBS)} for k, c in self.clients.items()}
        self.write("nicks.json", {**data, "_verbs": sorted(self.verbs), "_who": self.who(), "_owner": OWNER})

    def who(self, topic="", but=""):
        """One line per topic: who uses it and who waits for it."""
        by = {}
        for key, topics in self.state.items():
            c = self.clients.get(key)
            if c is None or key == but:
                continue
            for t, (state, since, _) in topics.items():
                by.setdefault(t, {}).setdefault(state, []).append(f"{c.nick} ({time.strftime('%H:%M', time.localtime(since))})")
        rows = [f"{t}: " + "; ".join(f"{state} {', '.join(names)}" for state, names in sorted(by[t].items()))
                for t in sorted(by) if not topic or t == topic]
        return "\n".join(rows)

    def pills(self, c):
        """The speaker's role and statuses, "[[lead|using dev0]] " before the text: lc irc client shows them as
        blocks beside the name; another IRC client shows the brackets."""
        pills = ([c.role] if c.role and c.role != "lane" else []) + [f"{v[0]} {t}" for t, v in sorted(self.state.get(c.key, {}).items())]
        return f"[[{'|'.join(pills)}]] " if pills else ""

    def command(self, key, line):
        """The room's settings, from lc irc and from the #room channel."""
        w = line.split()
        cmd, args = (w[0].lower() if w else "help"), w[1:]
        if cmd == "who":
            return self.who(args[0].lower() if args else "") or "nothing is in use"
        if cmd in ("sub", "unsub") and args:
            mine = set(self.subs.get(key, SUBS))
            mine = mine | set(args) if cmd == "sub" else mine - set(args)
            self.subs[key] = sorted(mine)
            return "subscribed to: " + " ".join(self.subs[key])
        if cmd == "subs":
            return "subscribed to: " + " ".join(self.subs.get(key, SUBS)) + ". Plus the topics of your own statuses, and lines naming you."
        if cmd == "view" and len(args) > 1 and chan_ok(args[0].lower()) and args[0].lower() not in TOPICS:
            self.views[args[0].lower()] = args[1:]
            self.logger.join(args[0].lower())
            self.logger.send(f"TOPIC {args[0].lower()} :A view of: {' '.join(args[1:])}")
            return f"{args[0].lower()} shows: {' '.join(args[1:])}"
        if cmd == "unview" and args and args[0].lower() in self.views and args[0].lower() not in VIEWS:
            del self.views[args[0].lower()]
            return f"{args[0].lower()} is no view any more"
        if cmd == "views":
            return "\n".join(f"{v} shows: {' '.join(words)}" for v, words in sorted(self.views.items()))
        if cmd == "verb" and len(args) == 2 and re.fullmatch(r"[A-Z][A-Za-z]{1,20}:", args[0]) and args[1] in ("using", "waiting", "clear", "none"):
            self.verbs[args[0]] = "" if args[1] == "none" else args[1]
            return f"{args[0]} {'sets ' + args[1] if args[1] in ('using', 'waiting') else 'clears the status' if args[1] == 'clear' else 'sets no status'} on its topic"
        if cmd == "verbs":
            return "\n".join(f"{v} {e or '-'}" for v, e in sorted(self.verbs.items()))
        return HELP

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
            for chan in {"#general", "#using", "#work"} | self.joins.get(key, set()):
                self.join(c, chan)
            self.save()
        elif name and name != c.name:
            c.name = name
            c.rename(sanitize(name))
            self.save()
        c.used = time.monotonic()
        return c

    def join(self, c, chan):
        self.logger.join(chan)
        c.join(chan)
        self.joins.setdefault(c.key, set()).add(chan)

    def heard(self, line):
        """A line the logger connection received: PRIVMSG from a nick the bridge does not hold is logged;
        a LIST row makes the logger join that channel, so channels opened from Lex's client are logged."""
        m = re.match(r":([^! ]+)\S* PRIVMSG (#\S+) :(.*)", line)
        if m:
            nick, chan, text = m.groups()
            if not any(c.nick == nick for c in self.clients.values()):
                self.said(chan.lower(), nick, text)
                if chan.lower() == "#room":
                    for row in self.command("irc-" + nick, text).splitlines():
                        for piece in message_pieces(row):
                            self.logger.send(f"PRIVMSG #room :{piece}")
                    self.save()
            return
        m = re.match(r":\S+ 322 \S+ (#\S+) ", line)
        if m and chan_ok(m.group(1).lower()):
            self.logger.join(m.group(1).lower())

    def place(self, c, chan, text):
        """Where a line goes, after its verb changed the speaker's status: (home, mirrors, a note for the speaker)."""
        verb, topic = parse(text, self.verbs)
        effect, note = self.verbs.get(verb, ""), ""
        if verb == "Need:" and topic == OWNER.lower():
            # An ask to the owner: the lane is on hold ("needs lex") until the owner answers it by name.
            effect, chan = "needs", chan or "#lex"
            asyncio.ensure_future(notify(f"{c.nick} needs {OWNER}", text))
        room = "#" + topic
        if effect and topic:
            mine = self.state.setdefault(c.key, {})
            if effect == "clear":
                mine.pop(topic, None)
                waiting = [w for k, w in self.clients.items() if self.state.get(k, {}).get(topic, [""])[0] == "waiting"]
                for w in waiting:
                    if w.status in ("idle", "shell"):
                        asyncio.ensure_future(self.wake(w, "#using", c.nick, text))
                if waiting:
                    note = f"{topic}: waiting {', '.join(w.nick for w in waiting)} (told)"
            else:
                others = self.who(topic, but=c.key)
                mine[topic] = [effect, int(time.time()), text[:200]]
                note = (others + f". Talk to them in {room}." if others else f"{topic}: nobody else") if chan_ok(room) else ""
                if chan_ok(room):
                    self.join(c, room)
            if not mine:
                self.state.pop(c.key, None)
        home = chan or next((v for v, words in self.views.items() if verb and verb in words), "#general")
        mirrors = [v for v, words in self.views.items() if v != home and (verb in words or topic in words) and verb]
        if effect and topic and chan_ok(room) and room != home and room not in mirrors:
            mirrors.append(room)
        if "@" + OWNER.lower() in text.lower() and home != "#lex" and "#lex" not in mirrors:
            # A line addressed to the owner from anywhere also shows in #lex.
            mirrors.append("#lex")
            asyncio.ensure_future(notify(f"{c.nick} to {OWNER}", text))
        return home, mirrors, note

    def said(self, chan, nick, text):
        text = record(chan, nick, text)
        everyone = nick == OWNER and "@all" in text
        if nick == OWNER:
            # The owner's line is shown at each lane's next step, not at its next minute.
            old = time.time() - HOOK_FLOOR_S - 1
            for f in glob.glob(os.path.join(STATE, "seen", "*")):
                os.utime(f, (old, old))
            lanes = [c for c in self.clients.values() if c.cwd]
            if not everyone and not any(mentions(text, c.nick, c.role, self.state.get(c.key, {})) for c in lanes):
                # It names nobody: it answers the lane that spoke before it.
                said = [r for r in before(chan) if r[1] != OWNER]
                for c in lanes:
                    if said and c.nick == said[-1][1] and c.status in ("idle", "shell"):
                        asyncio.ensure_future(self.wake(c, chan, nick, text))
            # The owner's line that names a lane on hold for them is the answer: the hold ends.
            for key, topics in list(self.state.items()):
                c = self.clients.get(key)
                if c and OWNER.lower() in topics and mentions(text, c.nick):
                    topics.pop(OWNER.lower())
                    if not topics:
                        self.state.pop(key)
                    self.save()
        for c in list(self.clients.values()):
            if c.nick == nick or not c.cwd or chan not in c.chans and chan != "#gate":
                continue
            if (everyone or mentions(text, c.nick, c.role, self.state.get(c.key, {}))) and c.status in ("idle", "shell"):
                asyncio.ensure_future(self.wake(c, chan, nick, text))

    async def wake(self, c, chan, nick, text):
        if c.role == "gate":
            return
        print(f"wake {c.nick}: {chan} {nick}", flush=True)
        said = [r for r in before(chan) if r[2] != text][-CONTEXT_LINES:]
        earlier = "".join(f"\n{time.strftime('%H:%M', time.localtime(ts / 1e9))} {who}: {short(row)}" for ts, who, row, _ in said)
        earlier = f"\n\nThe lines before it in {chan}:{earlier}" if earlier else ""
        env = {**os.environ, "LC_ROOM_FROM": nick, "LC_ROOM_NOLOG": "1"}
        p = await asyncio.create_subprocess_exec(
            "bash", os.path.join(HERE, "room.sh"), "room", "--to", c.name, "--wait", "0", "--", f"{chan} {nick}: {text}{earlier}",
            cwd=c.cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        await p.wait()

    async def scan(self):
        """Every live Claude session of a team repo holds its nick; one gone for GONE_S quits."""
        live = {}
        for d in sessions():
            if d.get("kind", "interactive") == "interactive" and alive(d["pid"]) and team_root(d.get("cwd") or ""):
                live[d["sessionId"]] = d
        for sid, d in live.items():
            self.gone.pop(sid, None)
            try:
                c = await self.client(sid, d.get("name") or "lane-" + sid[:4])
                c.cwd, c.status = d["cwd"], d.get("status", "")
                role = await asyncio.to_thread(role_of, sid, c.cwd)
                if role != c.role:
                    c.role = role
                    self.save()
            except (OSError, asyncio.TimeoutError) as e:
                print(f"session {sid}: {e}", file=sys.stderr, flush=True)
        now = time.monotonic()
        for key, c in list(self.clients.items()):
            if c.cwd and key not in live:
                if now - self.gone.setdefault(key, now) > GONE_S:
                    self.quit(c)
            elif not c.cwd and now - c.used > GONE_S:
                self.quit(c)
        self.logger.send("LIST")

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
            if req["op"] == "health":
                await self.logger.ping()
                writer.write(b'{"ok": true}\n')
                await writer.drain()
                writer.close()
                return
            if req["key"] not in self.clients and req.get("chans") is not None:
                self.joins[req["key"]] = {chan for chan in req["chans"] if chan_ok(chan)}
            c = await self.client(req["key"], req["name"])
            chan, info = req.get("chan") or "", ""
            if req["op"] == "cmd":
                info = self.command(c.key, req["text"])
            elif req["op"] in ("say", "ring"):
                # A ring's record is only logged: room.sh already delivered the ring, so it wakes nobody.
                ring = req["op"] == "ring"
                # One message: its lines stay together, a list written on one line is broken into its items.
                text = layout(req["text"])
                home, mirrors, note = (chan or "#general", [], "") if ring else self.place(c, chan, text)
                info = note
                self.join(c, home)
                for target in mirrors:
                    self.logger.join(target)
                pieces = list(message_pieces(text, self.pills(c)))
                for target in [home, *mirrors]:
                    for piece in pieces:
                        c.send(f"PRIVMSG {target} :{piece}")
                for target in mirrors:
                    record(target, c.nick, text, "m")
                if ring:
                    record(home, c.nick, text, "r")
                else:
                    self.said(home, c.nick, text)
                chan = home
            elif req["op"] == "join":
                self.join(c, chan)
            elif req["op"] == "part":
                c.send(f"PART {chan}")
                c.chans.discard(chan)
                self.joins.get(c.key, set()).discard(chan)
            elif req["op"] == "leave":
                self.quit(c)
                self.joins.pop(c.key, None)
            elif req["op"] != "poll":
                raise ValueError("unknown room operation")
            if req["op"] != "leave":
                await c.writer.drain()
            self.save()
            out = {"ok": True, "nick": c.nick, "chan": chan, "chans": sorted(c.chans), "info": info}
        except Exception as e:  # the caller gets the reason, the bridge keeps serving
            out = {"ok": False, "err": f"{type(e).__name__}: {e}"}
        writer.write((json.dumps(out) + "\n").encode())
        await writer.drain()
        writer.close()

    async def run(self):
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


def call(op, chan, text=""):
    key, name = me()
    membership = os.path.join(STATE, "codex", key[6:] + ".json") if key.startswith("codex-") else None
    req = {"op": op, "key": key, "name": name, "chan": chan, "text": text}
    if membership:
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
    if membership:
        if op == "leave":
            try:
                os.remove(membership)
            except FileNotFoundError:
                pass
        else:
            os.makedirs(os.path.dirname(membership), exist_ok=True)
            tmp = membership + f".{os.getpid()}.tmp"
            with open(tmp, "w") as f:
                json.dump({"chans": out.get("chans", ["#general", "#using", "#work"])}, f)
            os.replace(tmp, membership)
    return out


def chan_and_rest(args):
    if args and args[0].startswith("#"):
        chan = args[0].lower()
        if not chan_ok(chan):
            die(f"bad channel {args[0]}: # then a-z, 0-9, - or _")
        return chan, args[1:]
    return "", args


def cmd_say(args, ring=False):
    chan, rest = chan_and_rest(args)
    text = " ".join(rest).strip()
    if not text:
        die("usage: lc say [#chan] TEXT")
    if SECRET.search(text):
        die("refused: the line looks like a secret (a key, a token, a password or the protected source). Nothing was sent.", 3)
    out = call("ring" if ring else "say", chan, text)
    print(f"said in {out['chan']} as {out['nick']}" + (f"\n{out['info']}" if out.get("info") else ""))


def cmd_read(args):
    chan, rest = chan_and_rest(args)
    chan = chan or "#general"
    n = int(rest[1]) if len(rest) == 2 and rest[0] == "-n" and rest[1].isdigit() else 50
    for ts, nick, text, _ in list(lines(chan))[-n:]:
        print(f"{time.strftime('%m-%d %H:%M', time.localtime(ts / 1e9))} {nick}: " + text.replace("\n", "\n    "))


def cmd_hook(args):
    """Lines a lane has not seen: calls, lines naming it and Lex's lines, at most HOOK_LINES, at most every HOOK_FLOOR_S."""
    sid = args[0].lower()
    seen_path = os.path.join(STATE, "seen", sid)
    try:
        if time.time() - os.path.getmtime(seen_path) < HOOK_FLOOR_S:
            return
        with open(seen_path) as f:
            seen = int(f.read().strip() or 0)
    except (OSError, ValueError):
        seen = None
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
    subs, topics = set(mine.get("subs", SUBS)), set(mine.get("topics", []))
    views = set(VIEWS) | {"#general", "#room"}
    owner = every.get("_owner", OWNER)
    lanes = [v for k, v in every.items() if not k.startswith("_")]
    rows, extra = [], {}
    for chan in sorted(set(mine["chans"]) | views):
        said = [r for r in lines(chan, seen - CONTEXT_S * 10**9) if not r[3] and r[0] <= cutoff]
        for i, (ts, nick, text, _) in enumerate(said):
            # Its own lines are left out; so are the record of a ring (its lanes got the ring) and mirrors.
            if ts <= seen or nick == mine["nick"]:
                continue
            verb, topic = parse(text, every.get("_verbs", list(VERBS)))
            earlier = [r for r in said[:i] if r[1] != owner]
            answers_me = (nick == owner and "@all" not in text and earlier and earlier[-1][1] == mine["nick"]
                          and not any(mentions(text, v["nick"], v.get("role", ""), v.get("topics", [])) for v in lanes))
            if mentions(text, mine["nick"], mine.get("role", ""), topics) or "@all" in text or answers_me:
                rows.append((ts, chan, nick, text + (f" [{owner} names nobody: this answers your line before it]" if answers_me else "")))
            elif verb:
                # A verb line is shown to the lanes subscribed to its verb or topic, or with a status on its topic.
                if verb in subs or topic in subs or topic in topics:
                    rows.append((ts, chan, nick, text))
                continue
            elif not first and chan not in views - {"#general"}:
                # Talk: #general, and the channels this lane joined (a lead's, a topic's).
                rows.append((ts, chan, nick, text))
            else:
                continue
            if verb:
                continue
            # Talk comes with the verb lines said just before it that this lane was not shown, so it can be followed.
            for r in said[max(0, i - CONTEXT_LINES):i]:
                v, t = parse(r[2], every.get("_verbs", list(VERBS)))
                if r[1] != mine["nick"] and v and not (v in subs or t in subs or t in topics) and not mentions(r[2], mine["nick"], mine.get("role", ""), topics):
                    extra.setdefault((ts, chan), {})[(r[0], chan)] = (r[0], chan, r[1], short(r[2]) + " [earlier line, for context]")
    rows.sort()
    pending = max(0, len(rows) - HOOK_LINES)
    rows = rows[:HOOK_LINES]
    next_seen = rows[-1][0] if pending else cutoff
    shown = {(r[0], r[1]) for r in rows}
    context = {}
    for key in shown:
        context.update(extra.get(key, {}))
    spare = HOOK_LINES - len(rows)
    rows += [row for key, row in sorted(context.items()) if key not in shown][:spare]
    rows.sort()
    if rows or (first and every.get("_who")):
        head = "[room] Lines from the lanes' room (IRC), not typed in this chat. Answer with: lc say [#chan] \"<text>\". Your nick is already in the header; omit your own name from the text. Read back: lc irc read [#chan]."
        if first and every.get("_who"):
            head += "\nIn use now (lc irc who):\n" + every["_who"]
        more = f"\n({pending} unread lines remain for the next room read)" if pending else ""
        body = "\n".join(
            f"{time.strftime('%H:%M', time.localtime(ts / 1e9))} {chan} {nick}: {text[:HOOK_CHARS]}{'…' if len(text) > HOOK_CHARS else ''}"
            for ts, chan, nick, text in rows)
        print(f"{head}\n{body}{more}", flush=True)
    try:
        with open(seen_path, "w") as f:
            f.write(str(next_seen))
    except OSError:
        return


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
            print(f"room up: 127.0.0.1:{PORT}, channels #general and #gate. Client: weechat, /server add room 127.0.0.1/{PORT} -notls")
            return
        time.sleep(0.2)
    die(f"the bridge did not come up: read {STATE}/bridge.out")


# weechat set up for the room: one server, the channels, joins and channel details hidden, and a
# message shown as a blank line, the name and time, then the text at full width.
CLIENT = [
    "/server add room 127.0.0.1/{port} -notls -nicks={owner} -autoconnect -autojoin=#lex,#general,#using,#work,#gate,#room",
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
    "/bar set spacer priority 400",
    # A line that names the owner gets a yellow bar before its header and its text, and "for you" in the header.
    '/trigger addreplace slack line "formatted;irc.room.*;irc_privmsg" "" "/.*/${{if:${{highlight}}?${{color:yellow}}▌${{esc:\\x20}}}}/prefix"',
    "/set weechat.color.chat_highlight default",
    "/set weechat.color.chat_highlight_bg default",
    '/trigger addreplace slack_hdr line "formatted;irc.room.*;irc_privmsg" "${{tg_message_nocolor}} !~ ^\u2060" '
    # The pills "[[a|b]] " that open a line: kept apart in tg_message_nocolor as coloured blocks, cut from the message.
    '"/^([^[]|\\[[^[]).*$//tg_message_nocolor /^\\[\\[([^]]*)\\]\\].*$/${{re:1}}/tg_message_nocolor '
    '/\\|/${{esc:\\x20}}${{color:reset}}${{esc:\\x20}}${{color:black,cyan}}${{esc:\\x20}}/tg_message_nocolor '
    '/^(.+)$/${{color:black,cyan}}${{esc:\\x20}}${{re:1}}${{esc:\\x20}}${{color:reset}}${{esc:\\x20}}${{esc:\\x20}}/tg_message_nocolor '
    '/^\\[\\[[^]]*\\]\\].//message" '
    '"/print -buffer ${{buffer_name}} -tags no_log,slack_hdr -escape \\t ;/print -buffer ${{buffer_name}} -tags no_log,slack_hdr -escape '
    '\\t${{if:${{highlight}}?${{color:yellow}}▌${{esc:\\x20}}}}${{info:nick_color,${{tg_tag_nick}}}}${{color:bold}}${{tg_tag_nick}}${{color:reset}}  '
    '${{tg_message_nocolor}}${{color:darkgray}}${{date:%H:%M}}'
    '${{if:${{highlight}}?${{esc:\\x20}}${{esc:\\x20}}${{color:black,yellow}}${{esc:\\x20}}for${{esc:\\x20}}you${{esc:\\x20}}}}"',
    # A click on a name in a message's header brings that lane's cmux tab to the front.
    "/set weechat.look.mouse on",
    "/mouse enable",
    "/key bindctxt mouse @chat(irc.room.*):button1 hsignal:room_go",
    '/trigger addreplace room_go hsignal room_go "${{_chat_line_tags}} =~ slack_hdr" "" "/exec -bg -nosh python3 {here}/room-irc.py go ${{_chat_word}}"',
    # Tab completes @name, @leads and @all (the script lc irc client writes, AT_SCRIPT).
    '/set weechat.completion.default_template "%(nicks)|%(irc_channels)|%(room_at)"',
    '/set weechat.completion.nick_completer ""',
    "/script load room_at.py",
    "/save",
    "/connect room",
]


AT_SCRIPT = '''import weechat

weechat.register("room_at", "lex-claude", "1", "MIT", "Tab completes @name in the lanes' room", "", "")


def room_at(data, item, buffer, completion):
    nicks = weechat.infolist_get("nicklist", buffer, "")
    while weechat.infolist_next(nicks):
        if weechat.infolist_string(nicks, "type") == "nick":
            weechat.completion_list_add(completion, "@" + weechat.infolist_string(nicks, "name"), 0, weechat.WEECHAT_LIST_POS_SORT)
    weechat.infolist_free(nicks)
    for group in ("all", "leads", "memory"):
        weechat.completion_list_add(completion, "@" + group, 0, weechat.WEECHAT_LIST_POS_SORT)
    return weechat.WEECHAT_RC_OK


weechat.hook_completion("room_at", "@names of the lanes' room", "room_at", "")
'''


def cmd_client():
    """Start weechat on the room. A child writes the setup into weechat's command pipe once it is there."""
    weechat = shutil.which("weechat")
    if not weechat:
        die("weechat missing: brew install weechat")
    scripts = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "weechat", "python", "autoload")
    os.makedirs(scripts, exist_ok=True)
    with open(os.path.join(scripts, "room_at.py"), "w") as f:
        f.write(AT_SCRIPT)
    if os.fork() == 0:
        pid = os.getppid()
        dirs = [os.path.join(os.environ["XDG_RUNTIME_DIR"], "weechat")] if os.environ.get("XDG_RUNTIME_DIR") else []
        fifos = [os.path.join(d, f"weechat_fifo_{pid}") for d in [*dirs, os.path.expanduser("~/.cache/weechat")]]
        for _ in range(100):
            fifo = next((f for f in fifos if os.path.exists(f)), "")
            if fifo:
                with open(fifo, "w") as f:
                    for line in CLIENT:
                        f.write("*" + line.format(port=PORT, owner=OWNER, home=os.path.expanduser("~"), here=HERE) + "\n")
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
    for v in sorted((v for k, v in nicks.items() if not k.startswith("_")), key=lambda v: v["nick"]):
        print(f"{v['nick']}\t{' '.join(v['chans'])}")


def main(argv):
    cmd, args = (argv[0] if argv else ""), argv[1:]
    if cmd == "serve":
        serve()
    elif cmd in ("say", "ring"):
        cmd_say(args, cmd == "ring")
    elif cmd == "read":
        cmd_read(args)
    elif cmd in ("who", "sub", "unsub", "subs", "view", "unview", "views", "verb", "verbs"):
        print(call("cmd", "", " ".join(argv))["info"])
    elif cmd in ("join", "part") and args and chan_ok(args[0].lower()):
        print(f"{cmd} {args[0].lower()} as {call(cmd, args[0].lower())['nick']}")
    elif cmd == "poll":
        call("poll", "")
        cmd_hook([me()[0]])
    elif cmd == "leave":
        print(f"left as {call('leave', '')['nick']}")
    elif cmd == "go" and args:
        cmd_go(args)
    elif cmd == "hook" and args:
        cmd_hook(args)
    elif cmd in ("up", "down", "status", "client"):
        {"up": cmd_up, "down": cmd_down, "status": cmd_status, "client": cmd_client}[cmd]()
    else:
        die(__doc__.split("\n\n")[1])


if __name__ == "__main__":
    main(sys.argv[1:])
