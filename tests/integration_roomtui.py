#!/usr/bin/env python3
"""Read a room directory while room.sh deletes a room under it, and prune old rooms.

python3 tests/integration_roomtui.py
"""

from datetime import date, timedelta
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import roomtui  # noqa: E402


class RoomIds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_room_deleted_between_glob_and_stat_is_skipped(self):
        (self.d / "20261129-132124-1.log").write_text("")
        (self.d / "20261129-132125-2.log").write_text("")
        (self.d / "20261129-132125-2.lex").write_text("13:21:25\tLex > a\thi\n")
        listed = list(self.d.glob("*.log"))
        (self.d / "20261129-132124-1.log").unlink()
        with mock.patch.object(Path, "glob", return_value=iter(listed)):
            self.assertEqual(roomtui.room_ids(self.d), ["20261129-132125-2"])

    def test_room_files_gone_read_as_empty(self):
        room = roomtui.Room(self.d, "20261129-132124-1")
        self.assertEqual((room.lex, room.replies, room.to), ([], [], []))


class Prune(unittest.TestCase):
    def test_rooms_past_keep_days_are_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            old = (date.today() - timedelta(days=8)).strftime("%Y%m%d") + "-090000-1"
            kept = (date.today() - timedelta(days=6)).strftime("%Y%m%d") + "-090000-2"
            for rid in (old, kept):
                for ext in (".log", ".lex", ".to", ".sid"):
                    (d / f"{rid}{ext}").write_text("")
            (d / "notes.txt").write_text("")
            env = {**os.environ, "LEX_CLAUDE_ROOM_DIR": tmp, "LEX_CLAUDE_ROOM_KEEP_DAYS": "7"}
            p = subprocess.run(["bash", str(ROOT / "room.sh"), "prune"], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(p.returncode, 0, p.stderr)
            left = sorted(f.name for f in d.iterdir())
            self.assertEqual(left, sorted([".pruned", "notes.txt"] + [f"{kept}{e}" for e in (".lex", ".log", ".sid", ".to")]))


if __name__ == "__main__":
    unittest.main()
