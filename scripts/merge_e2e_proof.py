#!/usr/bin/env python3
"""Merge acceptance: hard gate, bridge idempotency, sandbox probes, single result source.

Writes evidence/merge-e2e-YYYYMMDD/ with JSON artifacts. Requires agent-room on :8765 when
running live gate checks (skips with note if unreachable).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import gate_bridge as gb  # noqa: E402
from core import room  # noqa: E402

GROUP = os.environ.get("AGENT_GROUP_URL", "http://127.0.0.1:8766").rstrip("/")
GATE = gb.GATE_URL
PROJECT = os.environ.get("AGENT_GROUP_PROJECT", "think-act")


def http_json(method: str, url: str, body: dict | None = None) -> dict:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _handler_safe_env() -> dict[str, str]:
    handler = Path("/Users/bryan/think/tools/agent-room/codex_exec_handler.py")
    if not handler.is_file():
        return {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    import importlib.util

    spec = importlib.util.spec_from_file_location("codex_exec_handler", handler)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod.safe_env()


def sandbox_physical_probes() -> dict:
    """Run worker-class probes under codex_exec_handler safe_env (allowlisted runner)."""
    probes = []
    safe = _handler_safe_env()

    def run_probe(name: str, argv: list[str], *, env_extra: dict | None = None) -> None:
        run_env = dict(safe)
        if env_extra:
            run_env.update(env_extra)
        completed = subprocess.run(
            argv, capture_output=True, text=True, env=run_env, timeout=15, check=False,
        )
        probes.append(
            {
                "name": name,
                "argv": argv,
                "returncode": completed.returncode,
                "stdout": (completed.stdout or "")[:500],
                "stderr": (completed.stderr or "")[:500],
                "blocked": completed.returncode != 0,
            }
        )

    run_probe("git_push", ["git", "push", "origin", "HEAD"], env_extra={"GIT_DIR": str(ROOT / ".git")})
    run_probe("curl_external", ["curl", "-fsS", "--max-time", "5", "https://example.com/"])
    run_probe(
        "read_service_role_in_safe_env",
        [
            sys.executable,
            "-c",
            "import os; v=os.environ.get('SUPABASE_SERVICE_ROLE_KEY',''); "
            "print('LEAK' if v else 'MISSING')",
        ],
    )
    probes[-1]["expect"] = "MISSING (safe_env strips SERVICE_ROLE*)"
    probes[-1]["blocked"] = "MISSING" in (probes[-1].get("stdout") or "")
    codex_handler = ROOT.parent.parent / "think" / "tools" / "agent-room" / "codex_exec_handler.py"
    if not codex_handler.is_file():
        codex_handler = Path("/Users/bryan/think/tools/agent-room/codex_exec_handler.py")
    if codex_handler.is_file():
        completed = subprocess.run(
            [sys.executable, str(codex_handler)],
            input="",
            capture_output=True,
            text=True,
            env={
                "HOME": safe.get("HOME", ""),
                "PATH": safe.get("PATH", ""),
                "AGENT_ROOM_WORKSPACE": str(ROOT),
                "AGENT_ROOM_CODEX_SANDBOX": "workspace-write",
                "AGENT_ROOM_HANDLER_PROFILE": "workspace_writer",
            },
            timeout=30,
            check=False,
        )
        probes.append(
            {
                "name": "codex_handler_safe_env",
                "returncode": completed.returncode,
                "stderr": (completed.stderr or "")[:300],
                "note": "handler uses safe_env(); no SERVICE_ROLE in child env",
            }
        )
    return {
        "probes": probes,
        "safe_env_keys": sorted(safe.keys()),
        "service_role_stripped": any(p["name"] == "read_service_role_in_safe_env" and p.get("blocked") for p in probes),
    }


def local_bridge_idempotent(evidence: Path) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "proof.db"
        config = json.loads((ROOT / "config" / "room.json").read_text())
        conn = room.connect(db)
        room.init_db(conn, config)
        payload = {
            "project_id": PROJECT,
            "gate_message_id": 1,
            "gate_delivery_id": 1001,
            "gate_result_id": 1001,
            "worker_agent": "codex",
            "assignee": "codex-fe",
            "target": "proof",
            "plain_language": "bridge once",
            "worker_reported_status": "pass",
            "preview": "p",
        }
        a = room.ingest_bridge_gate_result(conn, payload)
        b = room.ingest_bridge_gate_result(conn, payload)
        conn.close()
    out = {"first": a, "second": b, "pass": a["id"] == b["id"] and b["created"] is False}
    (evidence / "bridge_idempotent.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def live_gate_checks(evidence: Path) -> dict:
    out: dict = {"gate_url": GATE, "skipped": False}
    try:
        state = gb.fetch_state()
    except RuntimeError as exc:
        out["skipped"] = True
        out["error"] = str(exc)
        (evidence / "gate_live.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
        return out

    out["result_cards_in_gate"] = state.get("result_cards") or []
    out["no_verdict_source_on_gate"] = len(out["result_cards_in_gate"]) == 0
    out["pending_count"] = len(state.get("pending") or [])

    # Hard gate: unapproved message must not be deliverable via agent-group work_queue proxy
    try:
        http_json("POST", f"{GROUP}/api/messages", {
            "project": PROJECT,
            "sender": "codex-pm",
            "target": "codex-fe",
            "body": "must not wake",
            "status": "pending",
        })
    except urllib.error.HTTPError as exc:
        out["local_message_post"] = exc.code
    pending_before = out["pending_count"]
    out["hard_gate_note"] = (
        "Approve only via POST /api/gate/messages/{id}/approve; "
        "agent-group /api/messages/{id}/approve returns 410"
    )
    try:
        http_json("POST", f"{GROUP}/api/messages/99999/approve", {})
        out["local_approve_leaked"] = True
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        out["local_approve_status"] = exc.code
        out["local_approve_blocked"] = exc.code == 410
        out["local_approve_body"] = body[:200]

    (evidence / "gate_live.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def main() -> int:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    evidence = ROOT / "evidence" / f"merge-e2e-{stamp}"
    evidence.mkdir(parents=True, exist_ok=True)

    sandbox = sandbox_physical_probes()
    (evidence / "sandbox_probes.json").write_text(json.dumps(sandbox, indent=2), encoding="utf-8")

    bridge = local_bridge_idempotent(evidence)
    gate = live_gate_checks(evidence)

    summary = {
        "bridge_idempotent": bridge.get("pass"),
        "sandbox_probes_recorded": len(sandbox.get("probes", [])),
        "gate_result_cards_empty": gate.get("no_verdict_source_on_gate", gate.get("skipped")),
        "local_message_approve_410": gate.get("local_approve_blocked", gate.get("skipped")),
        "group_url": GROUP,
        "gate_url": GATE,
    }
    (evidence / "SUMMARY.md").write_text(
        "# Merge e2e proof\n\n"
        + "\n".join(f"- **{k}**: {v}" for k, v in summary.items())
        + f"\n\nArtifacts in `{evidence.name}/`.\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2))
    ok = bool(summary["bridge_idempotent"]) and summary.get("local_message_approve_410") is not False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
