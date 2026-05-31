#!/usr/bin/env python3
"""Retired MCP proof: default path is HTTP + agent-room gate, not workbench-mcp."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKBENCH = ROOT.parent / "workbench-mcp"
SERVER = WORKBENCH / "server.py"
sys.path.insert(0, str(ROOT))

from core import room  # noqa: E402


def post(base: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(f"{base}{path}", data=data, headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as res:
        return json.loads(res.read().decode("utf-8"))


def mcp(base: str, req: dict) -> dict:
    cmd = [sys.executable, str(SERVER), "--api-base", base]
    env = os.environ.copy()
    env["WORKBENCH_MCP_ENABLE_LEGACY"] = "1"
    proc = subprocess.run(cmd, input=json.dumps(req) + "\n", text=True, capture_output=True, timeout=15, env=env)
    out = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()][0]
    return out


def assert_workbench_mcp_retired_by_default() -> None:
    proc = subprocess.run(
        [sys.executable, str(SERVER), "--api-base", "http://127.0.0.1:1"],
        input='{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}\n',
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode == 78, proc
    assert "retired from the default agent path" in proc.stderr


def main() -> None:
    assert_workbench_mcp_retired_by_default()
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "g.sqlite"
        config = room.load_config(ROOT / "config" / "room.json")
        room.BoardHandler.db_path = db
        room.BoardHandler.config = config
        room.BoardHandler.docs_root = Path(td)
        with room.connect(db) as conn:
            room.init_db(conn, config)
        httpd = HTTPServer(("127.0.0.1", 0), room.BoardHandler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        time.sleep(0.1)
        try:
            listed = mcp(base, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            names = {t["name"] for t in listed["result"]["tools"]}
            assert names == {"connect", "send", "inbox", "report_status"}, names

            bad = mcp(base, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "create_task", "arguments": {},
            }})
            assert "error" in bad

            gated = post(base, "/api/tasks", {
                "project": "think-act", "title": "schema", "assignee": "codex",
                "action_class": "change_schema", "by": "codex-pm",
            })
            assert gated["status"] == "awaiting"

            msg = post(base, "/api/messages", {
                "project": "think-act", "sender": "codex-pm", "target": "you",
                "kind": "action", "subject": "复核", "body": "请批", "status": "pending",
            })

            from core import room as r
            conn = r.connect(db)
            try:
                r.decide_message(conn, msg["id"], "approved", decided_by="codex")
                raise AssertionError("agent must not approve")
            except PermissionError:
                pass
            r.decide_message(conn, msg["id"], "approved", decided_by="you")

            state = json.loads(urllib.request.urlopen(f"{base}/api/state?project=think-act").read())
            assert not any(m["id"] == msg["id"] for m in state["pending"])
        finally:
            httpd.shutdown()
    print("mcp_gate_e2e ok")


if __name__ == "__main__":
    main()
