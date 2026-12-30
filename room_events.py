"""Durable room events, request ownership and hook receipts. Uses the local SQLite store."""

import json
import os
import re
import sqlite3
import time
import unicodedata

PAGE_SIZE = 1000
# The roles lc team role accepts. Each one is a room mention group: @picard, @leads.
ROLES = ("gate", "memory", "picard", "lead", "lane")
# An acknowledgement or a progress line, after any @names it opens with.
ACK = re.compile(r"(?:@[\w-]+[,:]?\s+)*(?:Heard|Update):")


def publish_role(directory, sid, source, role):
    sid = sid.lower()
    if not re.fullmatch(r"[a-z0-9_-]+", sid) or role not in ("",) + ROLES:
        raise ValueError("invalid room role snapshot")
    path = os.path.join(directory, "roles", sid + ".json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + f".{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump({"source": source, "role": role, "updated_ns": time.time_ns()}, f)
    os.replace(tmp, path)


def event_id(value):
    return "e" + format(value, "x")


def event_number(value):
    if not re.fullmatch(r"e[0-9a-f]{1,16}", value):
        raise ValueError("event id must be e followed by hexadecimal digits")
    return int(value[1:], 16)


def matches(words, verb, topic):
    return any(w == verb or w.lower() == topic or w == verb + "@" + topic for w in words)


class Events:
    def __init__(self, directory):
        self.db = sqlite3.connect(os.path.join(directory, "events.sqlite3"), timeout=2)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, channel TEXT NOT NULL, sender TEXT NOT NULL,
                nick TEXT NOT NULL, verb TEXT NOT NULL, topic TEXT NOT NULL,
                thread TEXT NOT NULL, text TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS events_topic ON events(topic, id);
            CREATE INDEX IF NOT EXISTS events_channel ON events(channel, id);
            CREATE INDEX IF NOT EXISTS events_sender_topic ON events(sender, topic, verb, id);
            CREATE INDEX IF NOT EXISTS events_thread ON events(thread, id);
            CREATE TABLE IF NOT EXISTS observations (
                sender TEXT NOT NULL, tool_id TEXT NOT NULL, event INTEGER NOT NULL,
                PRIMARY KEY(sender, tool_id));
            CREATE TABLE IF NOT EXISTS reactions (
                event INTEGER NOT NULL REFERENCES events(id), actor TEXT NOT NULL,
                nick TEXT NOT NULL, emoji TEXT NOT NULL, updated INTEGER NOT NULL,
                PRIMARY KEY(event, actor, emoji));
            CREATE TABLE IF NOT EXISTS solved (
                event INTEGER PRIMARY KEY REFERENCES events(id), at INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS deliveries (
                event INTEGER NOT NULL REFERENCES events(id), recipient TEXT NOT NULL,
                emitted INTEGER, superseded INTEGER, PRIMARY KEY(event, recipient));
            CREATE INDEX IF NOT EXISTS deliveries_recipient ON deliveries(recipient, emitted, event);
            CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, requester TEXT NOT NULL, targets TEXT NOT NULL,
                topic TEXT NOT NULL, owner TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
                updated INTEGER NOT NULL, first_event INTEGER NOT NULL, last_event INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS wakes (
                recipient TEXT PRIMARY KEY, last INTEGER NOT NULL DEFAULT 0, due INTEGER,
                event INTEGER, channel TEXT NOT NULL DEFAULT '', nick TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS costs (
                recipient TEXT NOT NULL, at INTEGER NOT NULL, kind TEXT NOT NULL, chars INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS costs_recipient ON costs(recipient, at);
            CREATE INDEX IF NOT EXISTS costs_at ON costs(at);
        """)

    def close(self):
        self.db.close()

    def inherit(self, old, new):
        """A handover: the open requests of session old, asked, owned or addressed to it, become session new's."""
        moved = []
        with self.db:
            for r in self.db.execute("SELECT * FROM requests WHERE state IN ('open','accepted')").fetchall():
                targets = json.loads(r["targets"])
                if old in (r["requester"], r["owner"], *targets):
                    swap = lambda key: new if key == old else key
                    self.db.execute("UPDATE requests SET requester=?, owner=?, targets=? WHERE id=?",
                                    (swap(r["requester"]), swap(r["owner"]), json.dumps([swap(t) for t in targets]), r["id"]))
                    moved.append(r["id"])
        return moved

    def answers(self, event, sid, nick):
        """Whether an event answers sid: its sender has said nothing to sid but Heard: or Update: since sid's
        last question or Need: to them, asked in the last day."""
        name = lambda text, who: re.search(rf"(?<![A-Za-z0-9_-]){re.escape(who)}(?![A-Za-z0-9_-])", text, re.I)
        asked = next((r["id"] for r in self.db.execute(
            "SELECT id,verb,text FROM events WHERE sender=? AND id<? AND id>? ORDER BY id DESC",
            (sid, event["id"], event["id"] - 86400 * 10**9))
            if ("?" in r["text"] or r["verb"] == "Need:") and name(r["text"], event["nick"])), None)
        return asked is not None and not any(
            name(r["text"], nick) and not ACK.match(r["text"]) for r in self.db.execute(
                "SELECT text FROM events WHERE sender=? AND id>? AND id<?", (event["sender"], asked, event["id"])))

    def previous_speaker(self, channel, before, owner):
        row = self.db.execute("""SELECT * FROM events WHERE channel=? AND id<?
            AND nick<>? AND verb<>'Observed:' ORDER BY id DESC LIMIT 1""",
            (channel, before, owner)).fetchone()
        return dict(row) if row else None

    def request(self, name):
        row = self.db.execute("SELECT * FROM requests WHERE id=?", (name,)).fetchone()
        return dict(row) if row else None

    def append(self, ts, channel, sender, nick, verb, topic, text, recipients, request=None, observation=None):
        thread = request["id"] if request else ""
        with self.db:
            if observation:
                prior = self.db.execute("SELECT event FROM observations WHERE sender=? AND tool_id=?", (sender, observation)).fetchone()
                if prior:
                    return prior[0]
                self.db.execute("INSERT INTO observations VALUES (?,?,?)", (sender, observation, ts))
            if request:
                self.db.execute("""INSERT INTO requests VALUES (:id,:requester,:targets,:topic,
                    :owner,:state,:updated,:first_event,:last_event)
                    ON CONFLICT(id) DO UPDATE SET owner=excluded.owner, targets=excluded.targets, state=excluded.state,
                    updated=excluded.updated, last_event=excluded.last_event""", request)
            self.db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
                            (ts, channel, sender, nick, verb, topic, thread, text))
            self.db.executemany("INSERT INTO deliveries(event,recipient) VALUES (?,?)",
                                [(ts, sid) for sid in set(recipients) if sid != sender])
        return ts

    def changed_recipients(self, sender, topic, text, recipients):
        changed = set()
        for sid in recipients:
            row = self.db.execute("""SELECT e.text FROM events e JOIN deliveries d ON d.event=e.id
                WHERE e.sender=? AND e.topic=? AND e.verb='Update:' AND d.recipient=?
                ORDER BY e.id DESC LIMIT 1""", (sender, topic, sid)).fetchone()
            if row is None or row[0] != text:
                changed.add(sid)
        return changed

    def pending(self, sid):
        return [dict(row) for row in self.db.execute("""SELECT e.* FROM events e
            JOIN deliveries d ON d.event=e.id WHERE d.recipient=? AND d.emitted IS NULL
            AND d.superseded IS NULL ORDER BY e.id DESC LIMIT ?""", (sid, PAGE_SIZE))]

    def want_wake(self, sid, event, window):
        """Queue one wake for an event that asks sid to act: due now, or at the end of the window that
        sid's last wake opened. A wake already queued carries the later events too, and comes forward for
        an event with a shorter window."""
        now = time.time_ns()
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO deliveries(event,recipient) VALUES (?,?)", (event["id"], sid))
            row = self.db.execute("SELECT last,due FROM wakes WHERE recipient=?", (sid,)).fetchone()
            due = max(now, (row["last"] if row else 0) + window)
            if row and row["due"]:
                if due >= row["due"]:
                    return None
                self.db.execute("UPDATE wakes SET due=? WHERE recipient=?", (due, sid))
                return due
            self.db.execute("""INSERT INTO wakes(recipient,due,event,channel,nick) VALUES (?,?,?,?,?)
                ON CONFLICT(recipient) DO UPDATE SET due=excluded.due, event=excluded.event,
                channel=excluded.channel, nick=excluded.nick""",
                            (sid, due, event["id"], event["channel"], event["nick"]))
        return due

    def due_wakes(self):
        """Queued wakes whose time has come. Each is taken off the queue; one whose lines the session
        already read at a hook is dropped without a wake."""
        now = time.time_ns()
        due = []
        with self.db:
            for row in self.db.execute("SELECT * FROM wakes WHERE due IS NOT NULL AND due<=?", (now,)).fetchall():
                unread = self.db.execute("""SELECT 1 FROM deliveries WHERE recipient=? AND event>=?
                    AND emitted IS NULL AND superseded IS NULL LIMIT 1""", (row["recipient"], row["event"])).fetchone()
                if unread:
                    self.db.execute("UPDATE wakes SET due=NULL, event=NULL, last=? WHERE recipient=?", (now, row["recipient"]))
                    due.append(dict(row))
                else:
                    self.db.execute("UPDATE wakes SET due=NULL, event=NULL WHERE recipient=?", (row["recipient"],))
        return due

    def last_wake(self, sid):
        row = self.db.execute("SELECT last FROM wakes WHERE recipient=?", (sid,)).fetchone()
        return row["last"] if row else 0

    def cost(self, recipient, kind, chars=0):
        """What the room cost a session: one row per wake sent and per hook output (its characters). A day is kept."""
        now = time.time_ns()
        with self.db:
            self.db.execute("INSERT INTO costs VALUES (?,?,?,?)", (recipient, now, kind, chars))
            self.db.execute("DELETE FROM costs WHERE at < ?", (now - 86400 * 10**9,))

    def hour_cost(self, recipient):
        """(wakes, hook outputs, hook characters) of the last hour."""
        got = {r["kind"]: (r["n"], r["chars"] or 0) for r in self.db.execute(
            "SELECT kind, COUNT(*) AS n, SUM(chars) AS chars FROM costs WHERE recipient=? AND at>=? GROUP BY kind",
            (recipient, time.time_ns() - 3600 * 10**9))}
        return got.get("wake", (0, 0))[0], got.get("hook", (0, 0))[0], got.get("hook", (0, 0))[1]

    def woke(self, sid):
        with self.db:
            self.db.execute("""INSERT INTO wakes(recipient,last) VALUES (?,?)
                ON CONFLICT(recipient) DO UPDATE SET last=excluded.last""", (sid, time.time_ns()))

    def transition(self, sender, verb, topic, text, targets=None, resource=None):
        """Validate before publishing. Delivery alone never accepts a request."""
        req = self.request(topic)
        if verb == "Assign:":
            if not req or sender not in (req["requester"], req["owner"]):
                raise ValueError("only the requester or owner can reassign a request")
            if req["state"] in ("done", "cancelled"):
                raise ValueError("a closed request cannot be reassigned")
            if not targets:
                raise ValueError("Assign: needs a live @target")
            req.update(targets=json.dumps(targets), owner="", state="open")
        elif targets is not None:
            if req:
                raise ValueError(f"request {topic} already exists; use Reply: {topic} or a new id")
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", topic):
                raise ValueError("request id must use lowercase letters, digits, - or _")
            req = dict(id=topic, requester=sender, targets=json.dumps(targets), topic=resource or topic,
                       owner="", state="open", updated=0, first_event=0, last_event=0)
        elif req:
            if verb in ("Taking:", "Done:", "Dropped:", "Cancel:"):
                if req["state"] in ("done", "cancelled"):
                    raise ValueError(f"request {topic} is {req['state']}; use a new request id")
                if verb == "Taking:":
                    if req["owner"] and req["owner"] != sender:
                        raise ValueError(f"request {topic} already has an owner")
                    if sender not in json.loads(req["targets"]) and sender != req["requester"]:
                        raise ValueError(f"request {topic} is addressed to another lane")
                    req.update(owner=sender, state="accepted")
                elif verb == "Cancel:":
                    if sender != req["requester"]:
                        raise ValueError("only the requester can cancel this request")
                    req["state"] = "cancelled"
                else:
                    if req["owner"] != sender:
                        raise ValueError("only the owner can finish or release this request")
                    if verb == "Done:":
                        if len(text.split(None, 2)) < 3:
                            raise ValueError("Done: needs a result and an evidence reference")
                        req["state"] = "done"
                    else:
                        req.update(owner="", state="open")
        return req

    def get(self, ref):
        row = self.db.execute("SELECT * FROM events WHERE id=?", (event_number(ref),)).fetchone()
        if row is None:
            raise ValueError(f"event {ref} not found")
        return dict(row)

    def solve(self, sender, topic):
        """The sender's asks about a topic are answered: the client draws "solved" on each Need: line."""
        with self.db:
            self.db.execute("""INSERT OR IGNORE INTO solved SELECT id,? FROM events
                WHERE sender=? AND verb='Need:' AND topic=?""", (time.time_ns(), sender, topic))

    def react(self, ref, actor, nick, emoji, remove=False):
        row = self.get(ref)
        if not emoji or len(emoji) > 16 or any(
                ch != "\u200d" and unicodedata.category(ch)[0] not in "SM" for ch in emoji):
            raise ValueError("a reaction must be a short emoji or symbol, without text or whitespace")
        with self.db:
            if remove:
                self.db.execute("DELETE FROM reactions WHERE event=? AND actor=? AND emoji=?", (row["id"], actor, emoji))
            else:
                self.db.execute("""INSERT INTO reactions VALUES (?,?,?,?,?)
                    ON CONFLICT(event,actor,emoji) DO UPDATE SET nick=excluded.nick, updated=excluded.updated""",
                                (row["id"], actor, nick, emoji, time.time_ns()))
        return self.reactions(ref)

    def reactions(self, ref):
        row = self.get(ref)
        groups = {}
        for r in self.db.execute("SELECT emoji,nick FROM reactions WHERE event=? ORDER BY emoji,nick", (row["id"],)):
            groups.setdefault(r["emoji"], []).append(r["nick"])
        return "\n".join(emoji + " " + ", ".join(names) for emoji, names in groups.items()) or "No reactions."

    def unreacted(self, ref):
        """The recipients of an event who have not reacted to it."""
        row = self.get(ref)
        return [r[0] for r in self.db.execute("""SELECT recipient FROM deliveries WHERE event=?
            AND recipient NOT IN (SELECT actor FROM reactions WHERE event=?) ORDER BY recipient""", (row["id"], row["id"]))]

    def rows(self, after=0):
        return [dict(r) for r in self.db.execute("SELECT * FROM events WHERE id>? ORDER BY id LIMIT ?", (after, PAGE_SIZE))]

    def emitted(self, sid, ids):
        now = time.time_ns()
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO deliveries(event,recipient) SELECT id,? FROM events WHERE id=?",
                                [(sid, ts) for ts in ids])
            self.db.executemany("UPDATE deliveries SET emitted=COALESCE(emitted,?) WHERE event=? AND recipient=?",
                                [(now, ts, sid) for ts in ids])

    def coalesced(self, sid, pairs):
        with self.db:
            self.db.executemany("UPDATE deliveries SET superseded=? WHERE event=? AND recipient=? AND emitted IS NULL",
                                [(new, old, sid) for old, new in pairs])

    def recipients(self, after=0, until=2**63 - 1):
        result = {}
        for row in self.db.execute("SELECT event,recipient FROM deliveries WHERE event>? AND event<=?", (after, until)):
            result.setdefault(row["event"], set()).add(row["recipient"])
        return result

    def settled(self, sid, after):
        return {r[0] for r in self.db.execute(
            "SELECT event FROM deliveries WHERE recipient=? AND event>? AND (emitted IS NOT NULL OR superseded IS NOT NULL)",
            (sid, after))}

    def receipts(self, ref, names):
        req = self.request(ref)
        row = self.get(event_id(req["first_event"]) if req else ref)
        receipts = self.db.execute("SELECT recipient,emitted,superseded FROM deliveries WHERE event=? ORDER BY recipient", (row["id"],))
        result = [f"{names.get(r['recipient'], r['recipient'])}: " +
                  ("emitted to hook" if r["emitted"] else "superseded by " + event_id(r["superseded"]) if r["superseded"] else "queued for hook") for r in receipts]
        if req:
            owner = names.get(req["owner"], req["owner"] or "unclaimed")
            result.insert(0, f"{ref}: {req['state']}; owner {owner}")
        return "\n".join(result) or "No agent recipients. IRC display is separate."

    def board(self, topic, names, here):
        query = "SELECT * FROM requests WHERE state IN ('open','accepted')"
        args = ()
        if topic:
            query += " AND (topic=? OR id=?)"
            args = (topic, topic)
        rows = self.db.execute(query + " ORDER BY updated", args)
        result = []
        for r in rows:
            if here.isdisjoint([r["requester"], r["owner"], *json.loads(r["targets"])]):
                continue  # Everyone it concerns is gone: succession moves a live lane's requests to its successor.
            owner = names.get(r["owner"], r["owner"]) + ("" if r["owner"] in here else " (offline)") if r["owner"] else "unclaimed"
            result.append(f"{r['id']} [{r['topic']}]: {r['state']}, {owner}; latest {event_id(r['last_event'])}")
        return "\n".join(result)

    def thread(self, name, limit=20):
        return [dict(r) for r in reversed(self.db.execute(
            "SELECT * FROM events WHERE thread=? ORDER BY id DESC LIMIT ?", (name, limit)).fetchall())]

    def metrics(self):
        events = self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        sent, emitted, superseded = self.db.execute("SELECT COUNT(*),COUNT(emitted),COUNT(superseded) FROM deliveries").fetchone()
        outstanding = self.db.execute("SELECT COUNT(*) FROM requests WHERE state='open'").fetchone()[0]
        return f"events: {events}; queued deliveries: {sent - emitted - superseded}; emitted deliveries: {emitted}; superseded: {superseded}; unclaimed requests: {outstanding}"
