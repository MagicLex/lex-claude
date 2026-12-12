#!/usr/bin/env python3
"""Private mobile view of the existing room ledger and local bridge."""

import argparse
from contextlib import closing
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import ipaddress
import json
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
CHANNEL = re.compile(r"#[a-z0-9_-]+\Z")
EMOJI = ("👀", "👍", "🔧", "✅", "⏳", "❓")


def bridge(state, op, text, channel=""):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(str(state / "bridge.sock"))
        sock.sendall((json.dumps({"op": op, "chan": channel, "text": text}) + "\n").encode())
        with sock.makefile("rb") as stream:
            result = json.loads(stream.readline(65536))
    if not result.get("ok"):
        raise ValueError(result.get("err", "Room bridge refused the message."))
    return result


def snapshot(state, channel, after=0, before=0):
    if not CHANNEL.fullmatch(channel):
        raise ValueError("Invalid channel.")
    with closing(sqlite3.connect(f"file:{state / 'events.sqlite3'}?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        order = "ASC" if after else "DESC"
        rows = list(db.execute(f"SELECT * FROM events WHERE channel=? AND id>? AND (?=0 OR id<?) ORDER BY id {order} LIMIT 60",
                               (channel, after, before, before)))
        if not after:
            rows.reverse()
        messages = [{**dict(row), "id": "e" + format(row["id"], "x"), "time": row["id"] // 1000000000} for row in rows]
        reactions = {}
        # Reactions may change without a new message. Keep the current window fresh.
        for row in db.execute("""SELECT r.event,r.emoji,r.nick,r.actor FROM reactions r
                JOIN events e ON e.id=r.event WHERE e.channel=?
                AND e.id IN (SELECT id FROM events WHERE channel=? ORDER BY id DESC LIMIT 300)
                ORDER BY r.event,r.emoji,r.nick""", (channel, channel)):
            ref = "e" + format(row["event"], "x")
            group = reactions.setdefault(ref, {}).setdefault(row["emoji"], {"names": [], "mine": False})
            group["names"].append(row["nick"])
            group["mine"] |= row["actor"] == "owner-phone"
        totals = {"e" + format(row[0], "x"): row[1] for row in db.execute("""SELECT d.event,count(*) FROM deliveries d
            JOIN events e ON e.id=d.event WHERE e.channel=?
            AND e.id IN (SELECT id FROM events WHERE channel=? ORDER BY id DESC LIMIT 300)
            GROUP BY d.event""", (channel, channel))}
        channels = [r[0] for r in db.execute("SELECT DISTINCT channel FROM events ORDER BY channel")]
    try:
        nicks = json.loads((state / "nicks.json").read_text())
        owner = nicks.get("_owner", "")
        status = json.loads((state / "room.json").read_text()).get("status", {})
        peers = [{**p, "pills": ([p["role"]] if p.get("role") else []) + [value[0] + " " + topic for topic, value in status.get(key, {}).items()]}
                 for key, p in nicks.items() if isinstance(p, dict) and p.get("nick")]
    except (OSError, ValueError):
        peers, owner = [], ""
    return {"messages": messages, "reactions": reactions, "totals": totals, "channels": channels,
            "owner": owner, "peers": [{k: p.get(k, "") for k in ("nick", "role", "topics", "pills")} for p in peers]}


def article(row, owner):
    ref, nick = html.escape(row["id"]), html.escape(row["nick"])
    stamp = time.strftime("%H:%M", time.localtime(row["time"]))
    own = " own" if row["nick"] == owner else ""
    return (f'<article class="message{own}" id="{ref}" data-nick="{nick}">'
            f'<header><button class="nick" data-mention="{nick}">{nick}</button><time>{stamp}</time>'
            f'<button class="reply" data-reply="{ref}" aria-label="Reply to message">↩</button>'
            f'<button class="react" data-react="{ref}" aria-label="React to message">＋</button></header>'
            f'<p>{html.escape(row["text"])}</p><div class="reactions"></div></article>')


class Handler(BaseHTTPRequestHandler):
    server_version = "Room"

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, fmt, *args):
        # Paths, headers and bodies can contain credentials or room text.
        if args and isinstance(args[1] if len(args) > 1 else None, str) and args[1].startswith("5"):
            print("mobile room request failed", flush=True)

    def authorized(self):
        if self.headers.get("Host") != self.server.authority:
            return False
        candidate = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if not candidate:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
                candidate = cookie["room"].value if "room" in cookie else ""
            except Exception:
                return False
        return secrets.compare_digest(candidate, self.server.token)

    def reply(self, status, content, kind="application/json", cookie=False):
        if not isinstance(content, bytes):
            content = (json.dumps(content) if kind == "application/json" else content).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", f"room={self.server.token}; HttpOnly; SameSite=Strict; Path=/")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        if not self.authorized():
            self.reply(401, {"error": "Open Room from the installed phone app."})
            return
        path = urlsplit(self.path)
        try:
            if path.path == "/private":
                try:
                    note = self.server.private_note.read_text()
                except FileNotFoundError:
                    note = "No private note."
                page = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                        '<meta name="viewport" content="width=device-width,initial-scale=1">'
                        '<title>Private note</title><link rel="stylesheet" href="/app.css"></head>'
                        '<body><header id="top"><div><strong>Private note</strong>'
                        '<span id="status">Only in this phone view. Not sent to the room.</span></div>'
                        '<a href="/">Room</a></header><main><article class="message"><p>'
                        + html.escape(note) + '</p></article></main></body></html>')
                self.reply(200, page, "text/html")
                return
            if path.path in ("/app.js", "/app.css"):
                kind = "text/javascript" if path.path.endswith(".js") else "text/css"
                self.reply(200, (HERE / path.path[1:]).read_bytes(), kind)
                return
            if path.path not in ("/", "/api/state"):
                self.reply(404, {"error": "Not found."})
                return
            query = parse_qs(path.query)
            channel = query.get("channel", ["#general"])[0]
            after = int(query.get("after", ["0"])[0], 16)
            before = int(query.get("before", ["0"])[0], 16)
            if not 0 <= after <= 2**63 - 1 or not 0 <= before <= 2**63 - 1:
                raise ValueError("Invalid message cursor.")
            state = snapshot(self.server.state, channel, after, before)
            if path.path == "/api/state":
                self.reply(200, state)
            else:
                page = (HERE / "index.html").read_text().replace("OWNER_NAME", html.escape(state["owner"]), 1).replace("<!-- MESSAGES -->", "".join(article(row, state["owner"]) for row in state["messages"]), 1)
                self.reply(200, page, "text/html", cookie=True)
        except ValueError as error:
            self.reply(400, {"error": str(error)})
        except (sqlite3.Error, OSError):
            self.reply(503, {"error": "Room is unavailable. Reconnecting shortly."})

    def do_POST(self):
        if not self.authorized():
            self.reply(401, {"error": "Room authentication failed."})
            return
        if self.headers.get("X-Room") != "1" or self.headers.get("Origin", "http://" + self.server.authority) != "http://" + self.server.authority:
            self.reply(403, {"error": "Invalid request origin."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 2 or size > 16384 or self.headers.get_content_type() != "application/json":
                raise ValueError("Invalid request body.")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Request body must be an object.")
            if self.path == "/api/send":
                text, channel = data["text"].strip(), data["channel"]
                if not isinstance(text, str) or not text or len(text) > 4000 or not CHANNEL.fullmatch(channel):
                    raise ValueError("Send 1 to 4000 characters to a room channel.")
                result = bridge(self.server.state, "owner-say", text, channel)
            elif self.path == "/api/react":
                ref, emoji = data["event"], data["emoji"]
                if not re.fullmatch(r"e[0-9a-f]{1,16}", ref) or emoji not in EMOJI:
                    raise ValueError("Invalid reaction.")
                verb = "unreact" if data.get("remove") else "react"
                result = bridge(self.server.state, "owner-cmd", f"{verb} {ref} {emoji}")
            else:
                self.reply(404, {"error": "Not found."})
                return
            self.reply(200, result)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            self.reply(400, {"error": str(error)})
        except (OSError, TimeoutError):
            self.reply(503, {"error": "Delivery uncertain. Check the room before sending again."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", required=True, help="This Mac's tailnet IPv4 address")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--state", type=Path, default=Path.home() / ".claude/lex-claude/state/irc")
    parser.add_argument("--token-file", type=Path, required=True)
    args = parser.parse_args()
    if ipaddress.ip_address(args.bind) not in ipaddress.ip_network("100.64.0.0/10"):
        parser.error("--bind must be this machine's tailnet IPv4 address")
    token = args.token_file.read_text().strip()
    if len(token) < 32:
        parser.error("token file must hold at least 32 random characters")
    server = ThreadingHTTPServer((args.bind, args.port), Handler)
    server.daemon_threads = True
    server.state, server.token, server.authority = args.state.resolve(), token, f"{args.bind}:{args.port}"
    server.private_note = args.token_file.resolve().with_name("private.txt")
    print(f"Mobile room listening on {server.authority}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
