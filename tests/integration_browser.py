#!/usr/bin/env python3
"""Run `lc browser` against a throwaway HOME, then against the live Chrome.

python3 tests/integration_browser.py
"""

import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
LC = ROOT / "bin" / "lex-claude"


def lc(*args, home=None, port=None):
    env = dict(os.environ)
    if home:
        env["HOME"] = str(home)
    if port:
        env["LEX_CLAUDE_AGENT_CHROME_PORT"] = str(port)
    return subprocess.run(["bash", str(LC), "browser", *args], text=True,
                          capture_output=True, env=env, timeout=30)


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Offline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.data = self.home / "chrome-data"
        self.data.mkdir()
        (self.data / "Local State").write_text(json.dumps({"profile": {
            "last_used": "Profile 2",
            "info_cache": {
                "Default": {"name": "Main", "user_name": "main@example.com"},
                "Profile 2": {"name": "Test", "user_name": ""},
            }}}))
        install = self.home / ".claude" / "lex-claude"
        install.mkdir(parents=True)
        (install / ".chrome-dir").write_text(str(self.data))
        self.default = self.home / "Library" / "Application Support" / "Google" / "Chrome"
        self.default.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_reads_profiles_and_accounts(self):
        port = closed_port()
        r = lc(home=self.home, port=port)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["port"], port)
        self.assertFalse(out["up"])
        self.assertEqual(out["dir"], str(self.data))
        self.assertEqual(out["last_used"], "Profile 2")
        self.assertIn({"profile": "Default", "name": "Main", "account": "main@example.com"}, out["profiles"])
        self.assertIn({"profile": "Profile 2", "name": "Test", "account": ""}, out["profiles"])

    def test_use_refuses_the_default_dir(self):
        r = lc("use", str(self.default), home=self.home)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("default data dir", r.stderr)

    def test_move_refuses_an_existing_dest(self):
        r = lc("move", str(self.data), home=self.home)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("exists", r.stderr)
        self.assertTrue(self.default.is_dir())

    def test_open_refuses_an_unknown_profile(self):
        r = lc("open", "nobody@example.com", "https://example.com", home=self.home)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no profile matches", r.stderr)


class Live(unittest.TestCase):
    """The Chrome launchd runs for agents: up, and a tab opens in a profile picked by account."""

    def test_open_by_account(self):
        info = json.loads(lc().stdout)
        self.assertTrue(info["up"], "the agents' Chrome is not answering: lc doctor")
        account = next(p["account"] for p in info["profiles"] if p["account"])
        url = "https://example.com/?lc-browser-test"
        r = lc("open", account, url)
        self.assertEqual(r.returncode, 0, r.stderr)
        target = r.stdout.strip()
        base = f"http://127.0.0.1:{info['port']}"
        try:
            pages = json.load(urllib.request.urlopen(f"{base}/json/list", timeout=5))
            self.assertIn(url, [p["url"] for p in pages if p["id"] == target])
        finally:
            urllib.request.urlopen(f"{base}/json/close/{target}", timeout=5).read()


if __name__ == "__main__":
    unittest.main()
