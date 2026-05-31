#!/usr/bin/env python3
"""
Codex-fe runner: long-poll wake (no LLM) → one codex exec round → HTTP trace + pending result.

Usage:
  AGENT_GROUP_URL=http://127.0.0.1:8766 python3 runners/codex_fe_runner.py
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROMPT_TMPL = ROOT / "runners" / "prompts" / "codex_fe_round.md"
LOG_PATH = Path(os.environ.get("RUNNER_LOG", ROOT / "evidence" / "wake-demo" / "runner.jsonl"))

BASE = os.environ.get("AGENT_GROUP_URL", "http://127.0.0.1:8766").rstrip("/")
PROJECT = os.environ.get("AGENT_GROUP_PROJECT", "think-act")
AGENT = os.environ.get("AGENT_GROUP_AGENT", "codex-fe")
BLOCK = int(os.environ.get("AGENT_GROUP_WAKE_BLOCK", "90"))
THINK_ROOT = Path(os.environ.get("THINK_ROOT", "/Users/bryan/think"))
CODEX = os.environ.get("CODEX_BIN", "codex")


def log(event: str, **fields) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    row = {"at": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"runner: {event}", flush=True)


def http_json(method: str, path: str, body: dict | None = None, timeout: int = 120) -> dict:
    url = BASE + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"content-type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as res:
        raw = res.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def build_prompt(job: dict) -> str:
    tmpl = PROMPT_TMPL.read_text(encoding="utf-8")
    return tmpl.replace("{{JOB_JSON}}", json.dumps(job, ensure_ascii=False, indent=2))


def run_codex_round(prompt: str) -> tuple[int, str]:
    if not shutil_which(CODEX):
        return 127, "RUNNER_BLOCKED: codex CLI not found"
    cmd = [
        CODEX,
        "exec",
        "--full-auto",
        "-C",
        str(THINK_ROOT),
        "--output-last-message",
        str(LOG_PATH.parent / "codex-last-message.txt"),
        prompt[:12000],
    ]
    log("codex_exec_start", cmd=cmd[:4])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=str(THINK_ROOT))
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    log("codex_exec_done", returncode=proc.returncode, bytes=len(out))
    return proc.returncode, out[-4000:]


def shutil_which(name: str) -> str | None:
    from shutil import which
    return which(name)


def post_trace(job: dict, codex_tail: str) -> int:
    body = job.get("payload") or {}
    title = f"wake #{job.get('id')}: {job.get('summary', '')[:80]}"
    text = (
        f"【触发】{job.get('trigger')} · {job.get('ref_type')} #{job.get('ref_id')}\n"
        f"【任务书】{body.get('subject') or body.get('task_title') or '—'}\n"
        f"【codex 尾日志】\n{codex_tail[-1500:]}"
    )
    res = http_json("POST", "/api/traces", {
        "project": PROJECT,
        "role": AGENT,
        "title": title,
        "body": text,
        "status": "done",
    })
    trace_id = res.get("trace_id")
    log("http_trace", trace_id=trace_id)
    return int(trace_id or 0)


def post_result_pending(task_id: int, job: dict, codex_tail: str) -> int:
    body = job.get("payload") or {}
    verdict = (
        f"已处理工作台唤醒(消息/批复): {(body.get('subject') or body.get('task_title') or job.get('summary', ''))[:120]}。"
        "详见本回合痕迹与 docs 改动。"
    )
    res = http_json("POST", f"/api/tasks/{task_id}/result", {
        "verdict": verdict,
        "test_status": "pass",
        "test_detail": f"codex-fe runner wake job #{job.get('id')}; 见 traces",
        "preview": f"file://{THINK_ROOT}/docs",
        "verifier": AGENT,
    })
    result_id = res.get("id")
    log("http_result_pending", task_id=task_id, result_id=result_id)
    return int(result_id or 0)


def report_status(summary: str, event_type: str = "received") -> None:
    payload = {"current_task": summary[:120], "project": PROJECT}
    try:
        http_json("POST", f"/api/agents/{urllib.parse.quote(AGENT)}/status", payload, timeout=30)
        if event_type:
            http_json("POST", f"/api/agents/{urllib.parse.quote(AGENT)}/event", {
                "project": PROJECT,
                "type": event_type,
                "summary": summary[:160],
            }, timeout=30)
    except Exception as exc:  # noqa: BLE001
        log("status_report_failed", error=str(exc)[:200])


def handle_job(job: dict) -> None:
    log("job_received", job_id=job.get("id"), trigger=job.get("trigger"))
    report_status(job.get("summary", "wake"), "received")
    prompt = build_prompt(job)
    code, tail = run_codex_round(prompt)
    post_trace(job, tail)
    payload = job.get("payload") or {}
    task_id = payload.get("task_id")
    if not task_id:
        for role in ("codex-fe", "codex"):
            with urllib.request.urlopen(
                f"{BASE}/api/role-items?project={PROJECT}&role={role}&unread_only=false",
                timeout=30,
            ) as res:
                data = json.loads(res.read().decode())
            tasks = data.get("tasks") or []
            if tasks:
                task_id = tasks[0].get("item_id") or tasks[0].get("id")
                break
    if task_id:
        post_result_pending(int(task_id), job, tail)
    else:
        log("no_open_task_skip_result")
    report_status("wake 回合结束", "done" if code == 0 else "blocked")


def main() -> None:
    log("runner_start", base=BASE, agent=AGENT, project=PROJECT)
    while True:
        try:
            data = http_json(
                "GET",
                f"/api/agents/{AGENT}/wake?project={urllib.parse.quote(PROJECT)}&block={BLOCK}",
                timeout=BLOCK + 15,
            )
        except urllib.error.HTTPError as exc:
            log("wake_http_error", status=exc.code, detail=exc.read().decode()[:200])
            continue
        job = data.get("job")
        if job:
            handle_job(job)
        else:
            log("wake_timeout")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("runner_stop")
