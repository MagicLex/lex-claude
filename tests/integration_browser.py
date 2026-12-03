#!/usr/bin/env python3
"""Drive two throwaway Chromes (two profiles) through browser/relay.mjs and the lc-browser extension.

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
CHROME_APP = "/Applications/Google Chrome.app"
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
        cls.port = free_port()
        cls.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=cls.web.serve_forever, daemon=True).start()
        cls.site = f"http://127.0.0.1:{cls.web.server_address[1]}"

        ext = tmp / "extension"
        shutil.copytree(ROOT / "browser/extension", ext, ignore=shutil.ignore_patterns("config.js"))
        (ext / "config.js").write_text(f"export const PORT = {cls.port};\n")

        cls.procs = [subprocess.Popen(["node", str(ROOT / "browser/relay.mjs"), str(cls.port)],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
        cls.sessions = []
        # Two Chromes stand in for two profiles; neither is signed in, so each gets a no-account key.
        cls.cdp, cls.user_tabs, cls.accounts = [], set(), []
        for name in ("a", "b"):
            cdp = free_port()
            # open -g starts Chrome in the background: the test never takes the screen.
            subprocess.run(["open", "-g", "-n", "-a", CHROME_APP, "--args", f"--user-data-dir={tmp / name}",
                            f"--remote-debugging-port={cdp}", "--enable-unsafe-extension-debugging",
                            "--no-first-run", "--no-default-browser-check", "about:blank"], check=True)
            wait(lambda: get(f"http://127.0.0.1:{cdp}/json/version"), "Chrome")
            cls.user_tabs |= {t["id"] for t in get(f"http://127.0.0.1:{cdp}/json/list") if t["type"] == "page"}
            load = ("const W=require('ws');fetch(process.argv[1]).then(r=>r.json()).then(v=>{const w=new W(v.webSocketDebuggerUrl);"
                    "w.on('open',()=>w.send(JSON.stringify({id:1,method:'Extensions.loadUnpacked',params:{path:process.argv[2]}})));"
                    "w.on('message',m=>{console.log(m.toString());process.exit(0)})})")
            out = subprocess.run(["node", "-e", load, f"http://127.0.0.1:{cdp}/json/version", str(ext)],
                                 cwd=ROOT / "browser", capture_output=True, text=True, timeout=30)
            assert '"result"' in out.stdout, out.stdout + out.stderr
            n = len(cls.accounts) + 1
            wait(lambda: len(get(f"http://127.0.0.1:{cls.port}/status")["profiles"]) == n, f"extension {name} to connect")
            cls.cdp.append(cdp)
            cls.accounts = [p["account"] for p in get(f"http://127.0.0.1:{cls.port}/status")["profiles"]]

    @classmethod
    def tearDownClass(cls):
        for s, cdp in cls.sessions:
            subprocess.run([AB, "--session", s, "--cdp", cdp, "close"], capture_output=True, timeout=30)
        for p in cls.procs:
            p.terminate()
        chromes = ["-f", "--", f"--user-data-dir={cls.tmp.name}/"]
        subprocess.run(["pkill", *chromes])
        cls.web.shutdown()
        wait(lambda: subprocess.run(["pgrep", *chromes], capture_output=True).returncode == 1, "Chrome to exit", 15)
        cls.tmp.cleanup()

    def ab(self, session, *args, cdp=None):
        cdp = cdp or str(self.port)
        if (session, cdp) not in self.sessions:
            # agent-browser keeps a session's tab in <session>.target across runs; an old one points at a gone Chrome.
            (Path.home() / ".agent-browser" / f"{session}.target").unlink(missing_ok=True)
            self.sessions.append((session, cdp))
        env = {**os.environ, "AGENT_BROWSER_SESSION": session, "AGENT_BROWSER_PIN_TAB": "1"}
        r = subprocess.run([AB, "--cdp", cdp, *args], capture_output=True, text=True, env=env, timeout=60)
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

    def blanks(self):
        return sum(t["url"] == "about:blank" for t in get(f"http://127.0.0.1:{self.port}/json/list"))

    def test_tab_new_closes_the_session_blank_tab(self):
        before = self.blanks()
        self.ab("lcb-blank", "tab", "new", f"{self.site}/blank")
        self.assertEqual(self.ab("lcb-blank", "get", "title"), "lc page /blank")
        wait(lambda: self.blanks() <= before, "the session blank tab to close", 15)

    def test_closed_session_leaves_no_blank_tab(self):
        before = self.blanks()
        self.ab("lcb-idle", "tab", "list")
        self.assertGreater(self.blanks(), before)
        self.ab("lcb-idle", "close")
        wait(lambda: self.blanks() <= before, "the session blank tab to close", 15)

    def test_tabs_outside_the_agents_group_are_hidden(self):
        self.ab("lcb-hidden", "tab", "new", f"{self.site}/hidden")
        relay = get(f"http://127.0.0.1:{self.port}/json/list")
        self.assertIn(f"{self.site}/hidden", {t["url"] for t in relay})
        self.assertTrue(self.user_tabs)
        self.assertFalse(self.user_tabs & {t["targetId"] for t in relay})

    def chrome_urls(self, i):
        return {t["url"] for t in get(f"http://127.0.0.1:{self.cdp[i]}/json/list") if t["type"] == "page"}

    def test_default_is_the_first_profile(self):
        self.ab("lcb-default", "open", f"{self.site}/default")
        self.assertIn(f"{self.site}/default", self.chrome_urls(0))
        self.assertNotIn(f"{self.site}/default", self.chrome_urls(1))

    def test_account_url_picks_the_profile_and_hides_the_other(self):
        ws = f"ws://127.0.0.1:{self.port}/devtools/browser/{self.accounts[1]}"
        self.ab("lcb-other", "open", f"{self.site}/other", cdp=ws)
        self.assertEqual(self.ab("lcb-other", "get", "title", cdp=ws), "lc page /other")
        self.assertIn(f"{self.site}/other", self.chrome_urls(1))
        self.assertNotIn(f"{self.site}/other", self.chrome_urls(0))
        self.ab("lcb-first", "open", f"{self.site}/first")
        listed = self.ab("lcb-other", "tab", "list", cdp=ws)
        self.assertIn("/other", listed)
        self.assertNotIn("/first", listed)

    def test_lc_browser_reports_the_relay(self):
        env = {**os.environ, "LEX_CLAUDE_BROWSER_PORT": str(self.port)}
        r = subprocess.run(["bash", str(ROOT / "bin/lex-claude"), "browser"], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["relay"])
        self.assertEqual([p["account"] for p in out["connected"]], self.accounts)
        self.assertEqual(out["default"], self.accounts[0])


if __name__ == "__main__":
    unittest.main()
