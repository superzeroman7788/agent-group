#!/usr/bin/env python3
"""
Demo: boss approves message → codex-fe runner wakes → trace + pending result.

Prereqs:
  - python3 cli.py serve  (8766)
  - python3 runners/codex_fe_runner.py  (background)
  - codex CLI on PATH (or runner logs RUNNER_BLOCKED but still POSTs trace)

Writes evidence to evidence/wake-demo/
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVD = ROOT / "evidence" / "wake-demo"
BASE = "http://127.0.0.1:8766"
PROJECT = "think-act"


def http(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"content-type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.loads(res.read().decode())


def main() -> int:
    EVD.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log = []

    def step(name: str, data: dict) -> None:
        row = {"at": datetime.now(timezone.utc).isoformat(), "step": name, **data}
        log.append(row)
        print(json.dumps(row, ensure_ascii=False))

    try:
        http("GET", f"/api/state?project={PROJECT}")
    except urllib.error.URLError as exc:
        print(f"FAIL: server not up at {BASE}: {exc}", file=sys.stderr)
        return 1

    msg = http("POST", "/api/messages", {
        "project": PROJECT,
        "sender": "codex-pm",
        "target": "codex-fe",
        "kind": "action",
        "subject": f"wake-demo {stamp}",
        "body": "【自动回合验收】请在前端 docs 写一行 wake-demo _ack,不要自批闸门。",
        "status": "pending",
    })
    step("create_pending_message", msg)

    http("POST", f"/api/messages/{msg['id']}/approve", {})
    step("boss_approve_message", {"message_id": msg["id"]})

    trace_id = None
    result_id = None
    for _ in range(90):
        time.sleep(2)
        state = http("GET", f"/api/state?project={PROJECT}")
        for t in state.get("agents", []):
            if t.get("name") == "codex-fe":
                step("poll_agent", {"last_event": t.get("last_event")})
        traces = http(
            "GET",
            f"/api/role-items?project={PROJECT}&role=codex-fe&unread_only=false",
        ).get("traces") or []
        for tr in traces:
            if "wake" in (tr.get("title") or "").lower() or stamp in (tr.get("body") or ""):
                trace_id = tr.get("item_id") or tr.get("id")
                break
        for r in state.get("results") or []:
            if r.get("assignee") in ("codex-fe", "codex") and r.get("review_status") == "pending":
                if stamp in (r.get("verdict") or "") or "wake" in (r.get("verdict") or "").lower():
                    result_id = r.get("id")
                    break
        if trace_id and not result_id:
            for r in state.get("results") or []:
                if r.get("assignee") in ("codex-fe", "codex") and r.get("review_status") == "pending":
                    if r.get("task_id") == 3:
                        result_id = r.get("id")
                        break
        if trace_id:
            step("seen_trace", {"trace_id": trace_id})
        if trace_id and result_id:
            step("PASS", {"trace_id": trace_id, "result_id": result_id})
            (EVD / "demo.json").write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
            return 0

    step("FAIL", {"reason": "timeout waiting trace+pending result", "trace_id": trace_id})
    (EVD / "demo.json").write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
