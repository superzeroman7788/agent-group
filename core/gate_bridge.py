#!/usr/bin/env python3
"""Thin HTTP client to agent-room (8765). agent-group does not own gate state."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

GATE_URL = os.environ.get("AGENT_ROOM_URL", "http://127.0.0.1:8765").rstrip("/")

# agent-room worker names → agent-group assignee names (MERGE_PLAN §2.1)
GATE_TO_GROUP: dict[str, str] = {
    "claude-pm": "codex-pm",
    "codex": "codex-fe",
    "cursor": "cursor-be",
    "cowork": "codex-pm",
    "codex-worker": "codex-fe",
    "cursor-worker": "cursor-be",
    "reviewer": "cursor-be",
}

GROUP_TO_GATE: dict[str, str] = {v: k for k, v in GATE_TO_GROUP.items()}


def gate_agent_name(group_name: str) -> str:
    return GROUP_TO_GATE.get(group_name, group_name)


def group_assignee(worker_agent: str, assignee: str | None = None) -> str:
    if assignee:
        return assignee
    return GATE_TO_GROUP.get(worker_agent, worker_agent)


def normalize_claimed_status(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in ("pass", "passed", "ok", "success"):
        return "pass"
    if s in ("fail", "failed", "error", "blocked"):
        return "fail"
    return "none"


def _request(method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
    url = f"{GATE_URL}{path}"
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(detail)
        except json.JSONDecodeError:
            payload = {"error": detail or exc.reason}
        raise RuntimeError(payload.get("error", detail or str(exc))) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"agent-room unreachable at {GATE_URL}: {exc}") from exc


def fetch_state(agent: str | None = None) -> dict:
    path = "/api/state"
    if agent:
        path += f"?agent={urllib.parse.quote(agent)}"
    return _request("GET", path)


def approve_message(message_id: int) -> dict:
    return _request("POST", f"/api/messages/{message_id}/approve", {})


def reject_message(message_id: int) -> dict:
    return _request("POST", f"/api/messages/{message_id}/reject", {})


def send_pending_message(
    sender: str,
    target: str,
    body: str,
    *,
    subject: str = "",
    kind: str = "task",
) -> dict:
    """Create agent-room message with status=pending (no delivery until boss approves)."""
    body = body.strip()
    if not body:
        raise ValueError("body is required")
    return _request(
        "POST",
        "/api/messages",
        {
            "sender": sender.strip() or "you",
            "target": target.strip() or "codex-worker",
            "body": body,
            "subject": subject.strip(),
            "kind": kind.strip() or "task",
            "status": "pending",
        },
    )


def mirror_result_verdict(gate_result_id: int, test_status: str, decided_by: str = "you") -> None:
    """Optional audit mirror on agent-room; agent-group results remain authoritative."""
    action = "pass" if test_status == "pass" else "fail"
    _request(
        "POST",
        f"/api/results/{gate_result_id}/{action}",
        {"decided_by": decided_by, "is_human": True},
    )


def summarize_raw_output(raw_output: str, message: dict | None = None) -> dict:
    """Mirror agent-room summarizer for /api/agent-room/raw-output events."""
    message = message or {}
    wrapper: dict = {}
    try:
        loaded = json.loads(raw_output)
        if isinstance(loaded, dict):
            wrapper = loaded
    except json.JSONDecodeError:
        pass
    objects = []
    for line in raw_output.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            objects.append(value)
    last = objects[-1] if objects else {}
    if isinstance(last.get("stdout"), str):
        stdout_objects = []
        for line in last["stdout"].splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    stdout_objects.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        if stdout_objects:
            last = stdout_objects[-1]
            objects = stdout_objects
    if wrapper and isinstance(wrapper.get("stdout"), str) and wrapper["stdout"].strip():
        handler_objects = []
        for line in wrapper["stdout"].splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    handler_objects.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        if handler_objects:
            handler_last = handler_objects[-1]
            if isinstance(handler_last.get("stdout"), str):
                runner_objects = []
                for line in handler_last["stdout"].splitlines():
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            runner_objects.append(json.loads(line))
                        except json.JSONDecodeError:
                            pass
                if runner_objects:
                    objects = runner_objects
                    last = runner_objects[-1]
            else:
                objects = handler_objects
                last = handler_last
    preview_source = raw_output
    if objects and isinstance(objects[-1].get("stdout"), str) and objects[-1]["stdout"].strip():
        preview_source = objects[-1]["stdout"]
    final_text = ""
    changed_paths: list[str] = []
    for obj in objects:
        if obj.get("type") == "result" and isinstance(obj.get("result"), str):
            final_text = obj["result"]
        message_obj = obj.get("message")
        if isinstance(message_obj, dict):
            for part in message_obj.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    final_text = part["text"]
        item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
        if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
            final_text = item["text"]
        for change in item.get("changes") or []:
            if isinstance(change, dict) and change.get("path"):
                changed_paths.append(str(change["path"]))
    for text in [final_text, str(wrapper.get("stdout") or ""), str(wrapper.get("stderr") or "")]:
        for path in re.findall(r"(/Users/bryan/think/[^\s,`'\"<>]+)", text):
            changed_paths.append(path.rstrip(").]"))
    preview = str(preview_source)[:1200]
    if changed_paths:
        p = changed_paths[-1]
        preview = p if p.startswith("file://") else f"file://{p}"
    elif wrapper.get("runner") == "codex_exec" and wrapper.get("returncode") != 0:
        preview = "file:///Users/bryan/think/index.html"
        final_text = final_text or "前端产物已写出，但 Codex runner 超时/失败；请打开预览链接人工确认页面。"
    elif wrapper.get("runner") == "cursor_cli" and message.get("subject"):
        preview = "file:///Users/bryan/think/data/skills.json"
    plain = (
        last.get("plain_language")
        or last.get("summary")
        or last.get("result")
        or last.get("message")
        or final_text
        or ("Worker exited with an error; see technical record." if wrapper.get("returncode") not in (None, 0) else "")
        or (preview_source[:700] if preview_source else "")
        or "Worker finished without a textual summary."
    )
    if not isinstance(plain, str):
        plain = final_text or "Worker finished; see preview and technical record."
    reported = (
        last.get("test_status")
        or last.get("status")
        or last.get("outcome")
        or ""
    )
    target = (
        last.get("target")
        or message.get("subject")
        or (changed_paths[-1].rsplit("/", 1)[-1] if changed_paths else "")
        or f"message #{message.get('id', '?')}"
    )
    return {
        "target": str(target)[:220],
        "plain_language": str(plain)[:700],
        "worker_reported_status": str(reported)[:80],
        "preview": preview,
    }


def bridge_payload_schema() -> dict[str, str]:
    return {
        "project_id": "str",
        "gate_message_id": "int",
        "gate_delivery_id": "int",
        "gate_result_id": "int",
        "worker_agent": "str",
        "assignee": "str (optional)",
        "target": "str",
        "plain_language": "str",
        "worker_reported_status": "str",
        "preview": "str",
        "raw_output": "str (optional)",
        "task_id": "int (optional)",
    }
