#!/usr/bin/env python3
"""Bridge ingest: idempotent gate_result_id, pending-only authority fields."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import gate_bridge as gb  # noqa: E402
from core import room  # noqa: E402


class GateBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"
        self.config = json.loads((ROOT / "config" / "room.json").read_text())
        self.conn = room.connect(self.db)
        room.init_db(self.conn, self.config)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_bridge_idempotent(self) -> None:
        payload = {
            "project_id": "think-act",
            "gate_message_id": 1,
            "gate_delivery_id": 99,
            "gate_result_id": 99,
            "worker_agent": "codex",
            "assignee": "codex-fe",
            "target": "验收目标",
            "plain_language": "大白话结论",
            "worker_reported_status": "pass",
            "preview": "preview text",
            "raw_output": "raw",
        }
        first = room.ingest_bridge_gate_result(self.conn, payload)
        second = room.ingest_bridge_gate_result(self.conn, payload)
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["id"], second["id"])
        row = self.conn.execute(
            "SELECT * FROM results WHERE id = ?", (first["id"],)
        ).fetchone()
        self.assertEqual(row["review_status"], "pending")
        self.assertEqual(row["test_status"], "none")
        self.assertEqual(row["claimed_test_status"], "pass")
        self.assertEqual(row["is_human_decision"], 0)
        self.assertEqual(row["gate_result_id"], 99)

    def test_raw_output_webhook_shape(self) -> None:
        raw = json.dumps(
            {"plain_language": "done", "test_status": "pass", "target": "t1"},
            ensure_ascii=False,
        )
        out = room.ingest_agent_room_raw_output(
            self.conn,
            {
                "delivery_id": 42,
                "message_id": 7,
                "worker": "codex",
                "raw_output": raw,
            },
            "think-act",
        )
        self.assertTrue(out["created"])
        row = self.conn.execute("SELECT gate_delivery_id, verdict FROM results WHERE id = ?", (out["id"],)).fetchone()
        self.assertEqual(row["gate_delivery_id"], 42)
        self.assertIn("done", row["verdict"])

    def test_normalize_claimed(self) -> None:
        self.assertEqual(gb.normalize_claimed_status("PASS"), "pass")
        self.assertEqual(gb.normalize_claimed_status(""), "none")

    def test_summarize_codex_agent_message(self) -> None:
        raw = (
            '{"type":"thread.started"}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"已写入项目简介复测。"}}\n'
            '{"type":"item.completed","item":{"type":"file_change","changes":[{"path":"docs/intro-retest.md"}]}}\n'
        )
        s = gb.summarize_raw_output(raw, {"id": 3, "subject": "写项目简介复测"})
        self.assertIn("简介", s["plain_language"])
        self.assertTrue(s["preview"].startswith("file://"))
        self.assertIn("intro-retest", s["preview"])


if __name__ == "__main__":
    unittest.main()
