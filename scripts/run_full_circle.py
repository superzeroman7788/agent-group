#!/usr/bin/env python3
"""
Real full-circle on the NEW UI (agent-group HTTP, port from config).

Boss: discussion + dispatch + approve review
Agent: MCP transport (status) + HTTP workflow (trace + result)
Evidence: agent-group/evidence/<run-id>/
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import room  # noqa: E402

WORKBENCH = Path(os.environ.get("WORKBENCH_MCP_ROOT", str(ROOT.parent / "workbench-mcp")))
MCP_SERVER = WORKBENCH / "server.py"


def post(base: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(
        f"{base}{path}", data=data if body else None, method="POST",
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.loads(res.read().decode("utf-8"))


def get(base: str, path: str) -> dict:
    with urllib.request.urlopen(f"{base}{path}", timeout=20) as res:
        return json.loads(res.read().decode("utf-8"))


def mcp_call(base: str, db_unused: Path, requests: list[dict]) -> list[dict]:
    cmd = [sys.executable, str(MCP_SERVER), "--api-base", base]
    body = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(cmd, input=body, text=True, capture_output=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr)
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def tool_req(i: int, name: str, args: dict) -> dict:
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}


def parse_tool(resp: dict) -> dict:
    if "error" in resp:
        raise RuntimeError(resp["error"])
    return json.loads(resp["result"]["content"][0]["text"])


def main() -> None:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    evidence = ROOT / "evidence" / run_id
    evidence.mkdir(parents=True, exist_ok=True)
    docs = evidence / "docs"
    docs.mkdir()
    (docs / "draft").mkdir()
    (docs / "draft" / "workbench-decisions.md").write_text("# Decisions\n", encoding="utf-8")

    db = evidence / "circle.sqlite"
    config = room.load_config(ROOT / "config" / "room.json")
    config = json.loads(json.dumps(config))
    config["docs_root"] = str(docs)

    log: list[dict] = []

    def step(name: str, payload: dict) -> None:
        log.append({"step": name, "at": datetime.now(timezone.utc).isoformat(), **payload})
        print(f"  ✓ {name}")

    room.BoardHandler.db_path = db
    room.BoardHandler.config = config
    room.BoardHandler.docs_root = docs
    with room.connect(db) as conn:
        room.init_db(conn, config)

    httpd = HTTPServer(("127.0.0.1", 0), room.BoardHandler)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    time.sleep(0.2)
    os.environ["AGENT_GROUP_URL"] = base

    try:
        # Boss UI path: discussion
        d = post(base, "/api/discussions", {
            "project": "think-act",
            "title": "真闭环: 工作台替换 8766",
            "initial_note": "验收标准: 新 UI 跑通一整圈,代码默认藏。",
            "owner": "you",
        })
        step("boss_discussion", d)
        post(base, f"/api/discussions/{d['discussion_id']}/finalize", {
            "conclusion": "结论: agent-group 为唯一工作流;MCP 仅传消息。",
            "doc_path": "draft/workbench-decisions.md",
            "append_to_doc": True,
        })
        step("boss_finalize", {"discussion_id": d["discussion_id"]})

        # Boss dispatch
        task = post(base, "/api/tasks", {
            "project": "think-act",
            "title": "真闭环: 实现并提交结果卡",
            "assignee": "cursor",
            "action_class": "implement",
            "by": "you",
        })
        task_id = task["id"]
        step("boss_dispatch", task)

        tools = mcp_call(base, db, [{"jsonrpc": "2.0", "id": 0, "method": "tools/list", "params": {}}])
        names = {t["name"] for t in tools[0]["result"]["tools"]}
        assert names == {"connect", "send", "inbox", "report_status"}, f"MCP tools mismatch: {names}"
        step("mcp_tools", {"tools": sorted(names)})

        # MCP transport: report_status (workbench-mcp v0.4; no list_projects)
        mcp_out = mcp_call(base, db, [
            tool_req(1, "report_status", {
                "project": "think-act",
                "role": "cursor",
                "current_task": "真闭环任务执行中",
                "event_type": "received",
                "summary": "开始执行 run_full_circle",
            }),
        ])
        step("mcp_report_status", parse_tool(mcp_out[0]))

        # HTTP workflow (not MCP): trace + result + review
        post(base, "/api/traces", {
            "project": "think-act",
            "role": "cursor",
            "title": "执行痕迹",
            "body": "【已完成】run_full_circle\n【证据】scripts/run_full_circle.py",
            "status": "done",
        })
        step("http_trace", {"ok": True})

        res = post(base, f"/api/tasks/{task_id}/result", {
            "verdict": "新 UI 真闭环:老板派活→MCP 报状态→HTTP 交结果卡,可在老板页验收。",
            "test_status": "pass",
            "test_detail": "run_full_circle.py",
            "preview": f"{base}/",
            "verifier": "cursor",
        })
        step("http_result", res)

        rev = post(base, "/api/messages", {
            "project": "think-act",
            "sender": "codex-pm",
            "target": "you",
            "kind": "action",
            "subject": "结果请老板过目",
            "body": "见结果验收 Tab",
            "context": "type=result",
            "status": "pending",
        })
        step("http_review", rev)

        post(base, f"/api/messages/{rev['id']}/approve", {})
        step("boss_approve_review", {"message_id": rev["id"]})

        state = get(base, "/api/state?project=think-act")
        assert state["results"], "expected result card"
        assert state["results"][0]["test_status"] == "pass"
        step("final_state", {"results": len(state["results"]), "pending": state["counts"]["pending"]})

        shot = evidence / "workbench.png"
        try:
            subprocess.run(
                ["npx", "playwright", "screenshot", "--viewport-size=1280,900", base, str(shot)],
                check=True, capture_output=True, timeout=90,
            )
            step("screenshot", {"file": shot.name})
        except Exception as exc:  # noqa: BLE001
            step("screenshot_skipped", {"reason": str(exc)})

        summary = {
            "ok": True,
            "ui": base,
            "task_id": task_id,
            "verdict": state["results"][0]["verdict"],
            "test_status": state["results"][0]["test_status"],
        }
        (evidence / "run.json").write_text(
            json.dumps({"summary": summary, "log": log}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\n✅ 真闭环 OK — 证据: {evidence}")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    main()
