#!/usr/bin/env python3
"""Result card: agent claim pending; only boss approve makes pass/fail effective."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import room  # noqa: E402


class ResultGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"
        self.config = json.loads((ROOT / "config" / "room.json").read_text())
        self.conn = room.connect(self.db)
        room.init_db(self.conn, self.config)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_agent_submit_pending_boss_approves(self) -> None:
        task_id = room.assign_task(
            self.conn, "think-act", "gate test", "cursor", "implement", by="you"
        )["id"]
        result_id = room.add_result(
            self.conn, task_id,
            verdict="业务结论句",
            test_status="pass",
            test_detail="pytest -q",
            verifier="cursor",
        )
        row = self.conn.execute(
            "SELECT * FROM results WHERE id = ?", (result_id,)
        ).fetchone()
        self.assertEqual(row["review_status"], "pending")
        self.assertEqual(row["test_status"], "none")
        self.assertEqual(row["claimed_test_status"], "pass")
        task = self.conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        self.assertNotEqual(task["status"], "done")

        room.decide_result(
            self.conn, result_id, "approved",
            decided_by="you", effective_test_status="pass",
        )
        row2 = self.conn.execute(
            "SELECT * FROM results WHERE id = ?", (result_id,)
        ).fetchone()
        self.assertEqual(row2["review_status"], "approved")
        self.assertEqual(row2["test_status"], "pass")
        self.assertEqual(row2["is_human_decision"], 1)
        task2 = self.conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        self.assertEqual(task2["status"], "done")

    def test_non_boss_cannot_approve(self) -> None:
        task_id = room.assign_task(
            self.conn, "think-act", "x", "cursor", "implement", by="you"
        )["id"]
        result_id = room.add_result(self.conn, task_id, verdict="y", test_status="pass")
        with self.assertRaises(PermissionError):
            room.decide_result(self.conn, result_id, "approved", decided_by="cursor")


if __name__ == "__main__":
    unittest.main()
