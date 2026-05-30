#!/usr/bin/env python3
"""
Agent Group core: a local, human-approved relay + board for multiple agents.

Generalized from the v0 Agent Room:
  - agents (name / role / color) come from config/room.json, not hardcoded
  - agents carry a self-reported current task (no manual entry on the board)
  - each swimlane shows the agent's last MEANINGFUL EVENT, one of 5 types:
        awaiting  等你批准   (a message it sent is waiting at the human gate)
        sent      发出       (its message was approved and delivered)
        received  收到并开始  (an approved message landed in its inbox)
        done      完成       (self-reported)
        blocked   阻塞       (self-reported)
    The first three are derived automatically from the real message flow;
    `done` / `blocked` are self-reported by the agent. No fake data.

This module holds config loading, the SQLite schema, queries, and the HTTP API.
The agent-facing CLI lives in cli.py.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "room.json"
WEB_DIR = REPO_ROOT / "web"
DEFAULT_DB = REPO_ROOT / ".data" / "agent-group.sqlite"

# The five meaningful event types shown on swimlanes.
EVENT_TYPES = ("awaiting", "sent", "received", "done", "blocked")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def load_config(path: Path = CONFIG_PATH) -> dict:
    """Load room config. Agents are fully driven by this file (pluggable)."""
    with open(path, "r", encoding="utf-8") as handle:
        config = json.load(handle)
    config.setdefault("room", {})
    config["room"].setdefault("name", "Agent Group")
    config["room"].setdefault("tagline", "")
    config["room"].setdefault("host", "127.0.0.1")
    config["room"].setdefault("port", 8766)
    config.setdefault("human", {"name": "you", "role": "Human operator", "color": "#2f2a24"})
    config.setdefault("agents", [])
    return config


def configured_agents(config: dict) -> list[dict]:
    """Human + configured agents, normalized to {name, role, color, is_human}."""
    out: list[dict] = []
    human = config.get("human") or {}
    out.append({
        "name": human.get("name", "you"),
        "role": human.get("role", "Human operator"),
        "color": human.get("color", "#2f2a24"),
        "is_human": True,
    })
    for agent in config.get("agents", []):
        out.append({
            "name": agent["name"],
            "role": agent.get("role", ""),
            "color": agent.get("color", "#6d7167"),
            "is_human": False,
        })
    return out


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #

def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection, config: dict | None = None) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS agents (
            name TEXT PRIMARY KEY,
            role TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT '#6d7167',
            is_human INTEGER NOT NULL DEFAULT 0,
            current_task TEXT NOT NULL DEFAULT '',
            status_updated_at TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id TEXT NOT NULL,
            sender TEXT NOT NULL,
            target TEXT NOT NULL DEFAULT 'all',
            kind TEXT NOT NULL DEFAULT 'note',
            status TEXT NOT NULL DEFAULT 'pending',
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL,
            context TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            decided_at TEXT,
            decided_by TEXT,
            decision_note TEXT NOT NULL DEFAULT ''
        );

        -- Append-only activity timeline. Each agent's latest row drives its swimlane.
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent TEXT NOT NULL,
            type TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            ref_message_id INTEGER,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_messages_status_created
        ON messages(status, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_messages_target_status
        ON messages(target, status, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_events_agent
        ON events(agent, id DESC);
        """
    )
    if config is not None:
        sync_agents_from_config(conn, config)
    conn.commit()


def sync_agents_from_config(conn: sqlite3.Connection, config: dict) -> None:
    """Config is the source of truth for name/role/color. Status is preserved."""
    for agent in configured_agents(config):
        conn.execute(
            """
            INSERT INTO agents(name, role, color, is_human, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                role = excluded.role,
                color = excluded.color,
                is_human = excluded.is_human
            """,
            (agent["name"], agent["role"], agent["color"],
             1 if agent["is_human"] else 0, utc_now()),
        )
    conn.commit()


def row_to_dict(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in row.keys()}


def ensure_agent(conn: sqlite3.Connection, name: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO agents(name, role, color, created_at) VALUES (?, '', '#6d7167', ?)",
        (name, utc_now()),
    )


def worker_agents(conn: sqlite3.Connection) -> list[str]:
    return [r["name"] for r in conn.execute("SELECT name FROM agents WHERE is_human = 0")]


# --------------------------------------------------------------------------- #
# Events (the meaningful-activity timeline)
# --------------------------------------------------------------------------- #

def record_event(
    conn: sqlite3.Connection,
    agent: str,
    type_: str,
    summary: str = "",
    ref_message_id: int | None = None,
    commit: bool = True,
) -> None:
    if type_ not in EVENT_TYPES:
        raise ValueError(f"event type must be one of {EVENT_TYPES}")
    ensure_agent(conn, agent)
    conn.execute(
        "INSERT INTO events(agent, type, summary, ref_message_id, created_at) VALUES (?, ?, ?, ?, ?)",
        (agent, type_, summary[:160], ref_message_id, utc_now()),
    )
    if commit:
        conn.commit()


def _latest_event_for(conn: sqlite3.Connection, name: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM events WHERE agent = ? ORDER BY id DESC LIMIT 1",
        (name,),
    ).fetchone()
    return row_to_dict(row) if row else None


# --------------------------------------------------------------------------- #
# Queries
# --------------------------------------------------------------------------- #

def list_state(conn: sqlite3.Connection, agent: str | None = None) -> dict:
    agents = []
    for row in conn.execute("SELECT * FROM agents ORDER BY is_human DESC, name"):
        item = row_to_dict(row)
        item["last_event"] = _latest_event_for(conn, item["name"])
        agents.append(item)

    pending = [
        row_to_dict(row)
        for row in conn.execute(
            "SELECT * FROM messages WHERE status = 'pending' ORDER BY id DESC"
        )
    ]

    approved_query = "SELECT * FROM messages WHERE status = 'approved'"
    params: tuple = ()
    if agent:
        approved_query += " AND (target = ? OR target = 'all' OR sender = ?)"
        params = (agent, agent)
    approved_query += " ORDER BY id DESC LIMIT 200"
    approved = [row_to_dict(row) for row in conn.execute(approved_query, params)]

    rejected = [
        row_to_dict(row)
        for row in conn.execute(
            "SELECT * FROM messages WHERE status = 'rejected' ORDER BY id DESC LIMIT 60"
        )
    ]

    counts = dict(
        conn.execute(
            """
            SELECT
              SUM(status = 'pending') AS pending,
              SUM(status = 'approved') AS approved,
              SUM(status = 'rejected') AS rejected,
              COUNT(*) AS total
            FROM messages
            """
        ).fetchone()
    )
    return {
        "agents": agents,
        "pending": pending,
        "approved": approved,
        "rejected": rejected,
        "counts": {key: counts.get(key) or 0 for key in counts},
        "agent": agent,
    }


def add_message(
    conn: sqlite3.Connection,
    sender: str,
    target: str,
    body: str,
    kind: str = "note",
    subject: str = "",
    context: str = "",
    status: str = "pending",
) -> int:
    created = utc_now()
    thread_id = f"{sender}-{target}-{created[:10]}"
    ensure_agent(conn, sender)
    if target != "all":
        ensure_agent(conn, target)
    cursor = conn.execute(
        """
        INSERT INTO messages(
            thread_id, sender, target, kind, status, subject, body, context, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (thread_id, sender, target, kind, status, subject, body, context, created),
    )
    message_id = int(cursor.lastrowid)
    summary = (subject or body)[:160]
    # A pending message = the sender is now waiting at the human gate.
    # A message created already-approved (operator speaking) = delivered outbound.
    if status == "pending":
        record_event(conn, sender, "awaiting", summary, message_id, commit=False)
    elif status == "approved":
        record_event(conn, sender, "sent", summary, message_id, commit=False)
        _record_received(conn, target, summary, message_id)
    conn.commit()
    return message_id


def _record_received(conn: sqlite3.Connection, target: str, summary: str, message_id: int) -> None:
    """An approved message lands in the target's inbox -> 'received & started'."""
    targets = worker_agents(conn) if target == "all" else [target]
    for name in targets:
        agent_row = conn.execute("SELECT is_human FROM agents WHERE name = ?", (name,)).fetchone()
        if agent_row and agent_row["is_human"]:
            continue
        record_event(conn, name, "received", summary, message_id, commit=False)


def decide_message(
    conn: sqlite3.Connection,
    message_id: int,
    status: str,
    decided_by: str = "you",
    decision_note: str = "",
) -> None:
    if status not in {"approved", "rejected"}:
        raise ValueError("status must be approved or rejected")
    row = conn.execute(
        "SELECT sender, target, subject, body FROM messages WHERE id = ? AND status = 'pending'",
        (message_id,),
    ).fetchone()
    cur = conn.execute(
        """
        UPDATE messages
        SET status = ?, decided_at = ?, decided_by = ?, decision_note = ?
        WHERE id = ? AND status = 'pending'
        """,
        (status, utc_now(), decided_by, decision_note, message_id),
    )
    if cur.rowcount == 0:
        conn.commit()
        raise ValueError(f"message {message_id} is not pending or does not exist")
    if row is not None and status == "approved":
        summary = (row["subject"] or row["body"])[:160]
        record_event(conn, row["sender"], "sent", summary, message_id, commit=False)
        _record_received(conn, row["target"], summary, message_id)
    conn.commit()


def update_status(conn: sqlite3.Connection, name: str, current_task: str | None = None) -> None:
    """Self-reported current task only. (No manual board entry by design.)"""
    ensure_agent(conn, name)
    if current_task is not None:
        conn.execute(
            "UPDATE agents SET current_task = ?, status_updated_at = ? WHERE name = ?",
            (current_task, utc_now(), name),
        )
    conn.commit()


def register_agent(conn: sqlite3.Connection, name: str, role: str, color: str) -> None:
    conn.execute(
        """
        INSERT INTO agents(name, role, color, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET role = excluded.role, color = excluded.color
        """,
        (name, role, color, utc_now()),
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #

class BoardHandler(BaseHTTPRequestHandler):
    db_path: Path = DEFAULT_DB
    config: dict = {}

    def log_message(self, fmt: str, *args: object) -> None:
        import sys
        sys.stderr.write("[agent-group] " + fmt % args + "\n")

    def send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text: str, status: int = 200, content_type: str = "text/plain") -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", f"{content_type}; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("content-length", "0"))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            self.send_text(html, content_type="text/html")
            return
        if parsed.path == "/api/config":
            self.send_json({"room": self.config.get("room", {})})
            return
        if parsed.path == "/api/state":
            query = parse_qs(parsed.query)
            agent = query.get("agent", [None])[0]
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                self.send_json(list_state(conn, agent=agent))
            return
        self.send_json({"error": "not found"}, status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                if parsed.path == "/api/messages":
                    payload = self.read_json()
                    body = str(payload.get("body", "")).strip()
                    if not body:
                        self.send_json({"error": "body is required"}, status=400)
                        return
                    status = payload.get("status", "pending")
                    if status not in {"pending", "approved"}:
                        self.send_json({"error": "status must be pending or approved"}, status=400)
                        return
                    message_id = add_message(
                        conn,
                        sender=str(payload.get("sender", "unknown")).strip() or "unknown",
                        target=str(payload.get("target", "all")).strip() or "all",
                        kind=str(payload.get("kind", "note")).strip() or "note",
                        subject=str(payload.get("subject", "")).strip(),
                        body=body,
                        context=str(payload.get("context", "")).strip(),
                        status=status,
                    )
                    self.send_json({"id": message_id})
                    return

                parts = parsed.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "messages"]:
                    message_id = int(parts[2])
                    action = parts[3]
                    if action in {"approve", "reject"}:
                        decide_message(
                            conn, message_id,
                            "approved" if action == "approve" else "rejected",
                        )
                        self.send_json({"ok": True})
                        return
                if len(parts) == 4 and parts[:2] == ["api", "agents"]:
                    name = parts[2]
                    if parts[3] == "status":
                        payload = self.read_json()
                        update_status(conn, name, current_task=payload.get("current_task"))
                        self.send_json({"ok": True})
                        return
                    if parts[3] == "event":
                        payload = self.read_json()
                        record_event(
                            conn, name,
                            str(payload.get("type", "")),
                            summary=str(payload.get("summary", "")),
                        )
                        self.send_json({"ok": True})
                        return
        except Exception as exc:  # noqa: BLE001 — surface errors to the client
            self.send_json({"error": str(exc)}, status=400)
            return
        self.send_json({"error": "not found"}, status=404)


def serve(db_path: Path, config: dict) -> None:
    with connect(db_path) as conn:
        init_db(conn, config)
    BoardHandler.db_path = db_path
    BoardHandler.config = config
    host = config["room"]["host"]
    port = int(config["room"]["port"])
    server = ThreadingHTTPServer((host, port), BoardHandler)
    print(f"{config['room']['name']} running at http://{host}:{port}")
    print(f"Database: {db_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down")
    finally:
        server.server_close()
