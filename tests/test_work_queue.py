#!/usr/bin/env python3
"""work_queue enqueue + wake long-poll delivery."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import room, workbench as wb  # noqa: E402


class WorkQueueTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"
        self.config = json.loads((ROOT / "config" / "room.json").read_text())
        self.conn = room.connect(self.db)
        room.init_db(self.conn, self.config)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_message_approve_does_not_enqueue_wake(self) -> None:
        """Hard gate wake is agent-room watcher; agent-group must not self-deliver."""
        mid = room.add_message(
            self.conn, "think-act", "codex-pm", "codex-fe",
            body="demo body", subject="wake demo", status="pending",
        )
        room.decide_message(self.conn, mid, "approved", decided_by="you")
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM work_queue WHERE agent = 'codex-fe'"
        ).fetchone()
        self.assertEqual(row["n"], 0)

    def test_pop_wake_job(self) -> None:
        wb.enqueue_wake(
            self.conn, "think-act", "codex-fe", "task_assigned", "task", 99, "t",
        )
        job = wb.pop_wake_job(self.conn, "think-act", "codex-fe")
        self.assertIsNotNone(job)
        self.assertEqual(job["ref_id"], 99)
        again = wb.pop_wake_job(self.conn, "think-act", "codex-fe")
        self.assertIsNone(again)


if __name__ == "__main__":
    unittest.main()
