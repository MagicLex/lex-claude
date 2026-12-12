#!/usr/bin/env python3
"""Read-only integration checks against the running phone service and real ledger."""

import argparse
import html
import http.cookiejar
import json
from pathlib import Path
import sqlite3
import urllib.error
import urllib.request

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--endpoint", required=True)
parser.add_argument("--token-file", type=Path, required=True)
parser.add_argument("--state", type=Path, default=Path.home() / ".claude/lex-claude/state/irc")
args = parser.parse_args()
url = args.endpoint.rstrip("/")
token = args.token_file.read_text().strip()
jar = http.cookiejar.CookieJar()
client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def request(path, headers=None, body=None, expected=200):
    payload = json.dumps(body).encode() if body is not None else None
    try:
        response = client.open(urllib.request.Request(url + path, data=payload, headers=headers or {}), timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    assert response.status == expected, (path, response.status, expected)
    return response, response.read()


request("/", expected=401)
request("/private", expected=401)
_, page = request("/", {"Authorization": "Bearer " + token})
assert b'<article class="message' in page, "Initial HTML must contain room content."
assert b'href="/private"' in page
response, private_page = request("/private")
assert response.headers["Cache-Control"] == "no-store"
note_path = args.token_file.resolve().with_name("private.txt")
note = note_path.read_text() if note_path.exists() else "No private note."
assert ('<p>' + html.escape(note) + '</p>').encode() in private_page
assert b'<script' not in private_page
response, script = request("/app.js")
assert response.headers["Content-Security-Policy"].startswith("default-src 'self'")
assert script.startswith(b"'use strict'")
_, raw = request("/api/state")
state = json.loads(raw)
assert state["messages"] and state["peers"]
with sqlite3.connect(f"file:{args.state / 'events.sqlite3'}?mode=ro", uri=True) as db:
    for row in state["messages"]:
        source = db.execute("SELECT nick,text FROM events WHERE id=?", (int(row["id"][1:], 16),)).fetchone()
        assert source == (row["nick"], row["text"]), "Mobile content differs from the ledger."
request("/api/send", {"Content-Type": "application/json", "Origin": "http://untrusted.invalid", "X-Room": "1"},
        {"channel": "#general", "text": "must not send"}, expected=403)
request("/api/send", {"Content-Type": "application/json", "X-Room": "1"}, [], expected=400)
request("/api/state?after=ffffffffffffffffffffffffffffffff", expected=400)
request("/api/react", {"Content-Type": "application/json", "X-Room": "1"}, {"event": "bad", "emoji": "👀"}, expected=400)
request("/api/send", {"Content-Type": "application/json", "X-Room": "1"}, {"channel": "#general", "text": ""}, expected=400)
print("PASS: authentication, private note, SSR, cookie assets, ledger content, CSRF, cursor bounds, invalid reaction and empty message.")
