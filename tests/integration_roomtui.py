#!/usr/bin/env python3
"""Read a room directory while room.sh deletes a room under it.

python3 tests/integration_roomtui.py
"""

from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
