#!/usr/bin/env python3
"""Drive a throwaway Chrome through browser/relay.mjs and the lc-browser extension.

python3 tests/integration_browser.py

Needs Google Chrome, node with browser/node_modules (npm ci in browser/) and agent-browser.
"""

import concurrent.futures
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
AB = shutil.which("agent-browser-bg") or shutil.which("agent-browser")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.load(r)


def wait(check, what, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if check():
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise AssertionError(f"timed out waiting for {what}")


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = f"<title>lc page {self.path}</title><a href='/next'>next</a>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Relay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        cls.port, cdp = free_port(), free_port()
        cls.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=cls.web.serve_forever, daemon=True).start()
        cls.site = f"http://127.0.0.1:{cls.web.server_address[1]}"

        ext = tmp / "extension"
        shutil.copytree(ROOT / "browser/extension", ext, ignore=shutil.ignore_patterns("config.js"))
        (ext / "config.js").write_text(f"export const PORT = {cls.port};\n")

        cls.procs = [
            subprocess.Popen(["node", str(ROOT / "browser/relay.mjs"), str(cls.port)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
            subprocess.Popen([CHROME, f"--user-data-dir={tmp / 'chrome'}", f"--remote-debugging-port={cdp}",
                              "--enable-unsafe-extension-debugging", "--no-first-run",
                              "--no-default-browser-check", "about:blank"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
        ]
        wait(lambda: get(f"http://127.0.0.1:{cdp}/json/version"), "Chrome")
        cls.user_tabs = {t["id"] for t in get(f"http://127.0.0.1:{cdp}/json/list") if t["type"] == "page"}
        load = ("const W=require('ws');fetch(process.argv[1]).then(r=>r.json()).then(v=>{const w=new W(v.webSocketDebuggerUrl);"
                "w.on('open',()=>w.send(JSON.stringify({id:1,method:'Extensions.loadUnpacked',params:{path:process.argv[2]}})));"
                "w.on('message',m=>{console.log(m.toString());process.exit(0)})})")
        out = subprocess.run(["node", "-e", load, f"http://127.0.0.1:{cdp}/json/version", str(ext)],
                             cwd=ROOT / "browser", capture_output=True, text=True, timeout=30)
        assert '"result"' in out.stdout, out.stdout + out.stderr
        wait(lambda: get(f"http://127.0.0.1:{cls.port}/status")["extension"], "the extension to connect")
        cls.cdp = cdp
        cls.sessions = []

    @classmethod
    def tearDownClass(cls):
        for s in cls.sessions:
            subprocess.run([AB, "--session", s, "--cdp", str(cls.port), "close"], capture_output=True, timeout=30)
        for p in cls.procs:
            p.terminate()
        cls.web.shutdown()
        time.sleep(1)
        cls.tmp.cleanup()

    def ab(self, session, *args):
        if session not in self.sessions:
            self.sessions.append(session)
        env = {**os.environ, "AGENT_BROWSER_SESSION": session, "AGENT_BROWSER_PIN_TAB": "1"}
        r = subprocess.run([AB, "--cdp", str(self.port), *args], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.strip()

    def test_new_tab_is_read_loaded(self):
        self.ab("lcb-read", "tab", "new", f"{self.site}/read")
        self.assertEqual(self.ab("lcb-read", "get", "title"), "lc page /read")
        self.assertEqual(self.ab("lcb-read", "eval", "document.links.length"), "1")

    def test_parallel_agents_stay_in_their_own_tab(self):
        def run(name):
            self.ab(f"lcb-par-{name}", "tab", "new", f"{self.site}/{name}")
            return {self.ab(f"lcb-par-{name}", "eval", "location.pathname") for _ in range(3)}

        names = ["a", "b", "c"]
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            seen = dict(zip(names, pool.map(run, names)))
        for name in names:
            self.assertEqual(seen[name], {f'"/{name}"'})

    def test_tabs_outside_the_agents_group_are_hidden(self):
        self.ab("lcb-hidden", "tab", "new", f"{self.site}/hidden")
        relay = get(f"http://127.0.0.1:{self.port}/json/list")
        self.assertIn(f"{self.site}/hidden", {t["url"] for t in relay})
        self.assertTrue(self.user_tabs)
        self.assertFalse(self.user_tabs & {t["targetId"] for t in relay})

    def test_lc_browser_reports_the_relay(self):
        env = {**os.environ, "LEX_CLAUDE_BROWSER_PORT": str(self.port)}
        r = subprocess.run(["bash", str(ROOT / "bin/lex-claude"), "browser"], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["relay"])
        self.assertTrue(out["extension"])


if __name__ == "__main__":
    unittest.main()
