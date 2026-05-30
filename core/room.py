#!/usr/bin/env python3
"""
指挥看板 core: a local, human-approved relay + board for multiple agents,
now PROJECT-AWARE.

Slice ① adds a "project" dimension so the later Director / policy engine are
project-aware from day one:
  - config defines multiple projects, each with its own agents/roles/colors
  - messages / agents / status / events all carry a project_id
  - the board views one project at a time; data is isolated across projects

Carried over from earlier slices:
  - agents (name / role / color) come from config/room.json, not hardcoded
  - agents carry a self-reported current task (no manual entry on the board)
  - each swimlane shows the agent's last MEANINGFUL EVENT, one of 5 types:
        awaiting 等你确认 / sent 已发出 / received 收到并开始 / done 完成 / blocked 卡住了
    The first three are derived automatically from the real message flow;
    `done` / `blocked` are self-reported. No fake data.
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

EVENT_TYPES = ("awaiting", "sent", "received", "done", "blocked")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def load_config(path: Path = CONFIG_PATH) -> dict:
    """Load room config and normalize to the multi-project shape.

    Back-compat: if a top-level `agents` list is present and `projects` is not,
    wrap it into a single default project.
    """
    with open(path, "r", encoding="utf-8") as handle:
        config = json.load(handle)
    config.setdefault("room", {})
    config["room"].setdefault("name", "指挥看板")
    config["room"].setdefault("tagline", "")
    config["room"].setdefault("host", "127.0.0.1")
    config["room"].setdefault("port", 8766)
    config.setdefault("human", {"name": "you", "role": "老板", "color": "#2f3b4a"})

    if "projects" not in config:
        config["projects"] = [{
            "id": "default",
            "name": config["room"].get("name", "项目"),
            "agents": config.get("agents", []),
        }]
    for index, project in enumerate(config["projects"]):
        project.setdefault("id", f"project-{index + 1}")
        project.setdefault("name", project["id"])
        project.setdefault("agents", [])
    return config


def project_ids(config: dict) -> list[str]:
    return [p["id"] for p in config["projects"]]


def default_project_id(config: dict) -> str:
    return config["projects"][0]["id"] if config["projects"] else "default"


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
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS agents (
            project_id TEXT NOT NULL,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT '#6d7480',
            is_human INTEGER NOT NULL DEFAULT 0,
            current_task TEXT NOT NULL DEFAULT '',
            status_updated_at TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (project_id, name)
        );

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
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
            project_id TEXT NOT NULL,
            agent TEXT NOT NULL,
            type TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            ref_message_id INTEGER,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_messages_project_status
        ON messages(project_id, status, id DESC);

        CREATE INDEX IF NOT EXISTS idx_events_project_agent
        ON events(project_id, agent, id DESC);
        """
    )
    if config is not None:
        sync_config(conn, config)
    conn.commit()


def sync_config(conn: sqlite3.Connection, config: dict) -> None:
    """Config is the source of truth for projects + agent name/role/color.
    Per-agent status (current task) is preserved across syncs."""
    human = config.get("human") or {}
    now = utc_now()
    for project in config["projects"]:
        conn.execute(
            "INSERT INTO projects(id, name, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name",
            (project["id"], project["name"], now),
        )
        # The boss (human) is present in every project as the approval gate.
        _upsert_agent(conn, project["id"], human.get("name", "you"),
                      human.get("role", "老板"), human.get("color", "#2f3b4a"), is_human=1)
        for agent in project["agents"]:
            _upsert_agent(conn, project["id"], agent["name"],
                          agent.get("role", ""), agent.get("color", "#6d7480"), is_human=0)
    conn.commit()


def _upsert_agent(conn, project_id, name, role, color, is_human=0) -> None:
    conn.execute(
        """
        INSERT INTO agents(project_id, name, role, color, is_human, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(project_id, name) DO UPDATE SET
            role = excluded.role, color = excluded.color, is_human = excluded.is_human
        """,
        (project_id, name, role, color, is_human, utc_now()),
    )


def row_to_dict(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in row.keys()}


def ensure_agent(conn: sqlite3.Connection, project_id: str, name: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO agents(project_id, name, role, color, created_at) "
        "VALUES (?, ?, '', '#6d7480', ?)",
        (project_id, name, utc_now()),
    )


def worker_agents(conn: sqlite3.Connection, project_id: str) -> list[str]:
    return [r["name"] for r in conn.execute(
        "SELECT name FROM agents WHERE project_id = ? AND is_human = 0", (project_id,))]


def list_projects(conn: sqlite3.Connection) -> list[dict]:
    return [row_to_dict(r) for r in conn.execute(
        "SELECT id, name FROM projects ORDER BY rowid")]


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #

def record_event(conn, project_id, agent, type_, summary="", ref_message_id=None, commit=True) -> None:
    if type_ not in EVENT_TYPES:
        raise ValueError(f"event type must be one of {EVENT_TYPES}")
    ensure_agent(conn, project_id, agent)
    conn.execute(
        "INSERT INTO events(project_id, agent, type, summary, ref_message_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (project_id, agent, type_, summary[:160], ref_message_id, utc_now()),
    )
    if commit:
        conn.commit()


def _latest_event_for(conn, project_id, name) -> dict | None:
    row = conn.execute(
        "SELECT * FROM events WHERE project_id = ? AND agent = ? ORDER BY id DESC LIMIT 1",
        (project_id, name),
    ).fetchone()
    return row_to_dict(row) if row else None


# --------------------------------------------------------------------------- #
# Queries (all scoped to a project)
# --------------------------------------------------------------------------- #

def list_state(conn: sqlite3.Connection, project_id: str, agent: str | None = None) -> dict:
    agents = []
    for row in conn.execute(
        "SELECT * FROM agents WHERE project_id = ? ORDER BY is_human DESC, name", (project_id,)
    ):
        item = row_to_dict(row)
        item["last_event"] = _latest_event_for(conn, project_id, item["name"])
        agents.append(item)

    pending = [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM messages WHERE project_id = ? AND status = 'pending' ORDER BY id DESC",
        (project_id,))]

    approved_query = "SELECT * FROM messages WHERE project_id = ? AND status = 'approved'"
    params: tuple = (project_id,)
    if agent:
        approved_query += " AND (target = ? OR target = 'all' OR sender = ?)"
        params = (project_id, agent, agent)
    approved_query += " ORDER BY id DESC LIMIT 200"
    approved = [row_to_dict(r) for r in conn.execute(approved_query, params)]

    rejected = [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM messages WHERE project_id = ? AND status = 'rejected' ORDER BY id DESC LIMIT 60",
        (project_id,))]

    counts = dict(conn.execute(
        """
        SELECT SUM(status = 'pending') AS pending,
               SUM(status = 'approved') AS approved,
               SUM(status = 'rejected') AS rejected,
               COUNT(*) AS total
        FROM messages WHERE project_id = ?
        """, (project_id,)).fetchone())

    return {
        "project_id": project_id,
        "agents": agents,
        "pending": pending,
        "approved": approved,
        "rejected": rejected,
        "counts": {key: counts.get(key) or 0 for key in counts},
        "agent": agent,
    }


def add_message(conn, project_id, sender, target, body,
                kind="note", subject="", context="", status="pending") -> int:
    created = utc_now()
    thread_id = f"{sender}-{target}-{created[:10]}"
    ensure_agent(conn, project_id, sender)
    if target != "all":
        ensure_agent(conn, project_id, target)
    cursor = conn.execute(
        """
        INSERT INTO messages(
            project_id, thread_id, sender, target, kind, status, subject, body, context, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (project_id, thread_id, sender, target, kind, status, subject, body, context, created),
    )
    message_id = int(cursor.lastrowid)
    summary = (subject or body)[:160]
    if status == "pending":
        record_event(conn, project_id, sender, "awaiting", summary, message_id, commit=False)
    elif status == "approved":
        record_event(conn, project_id, sender, "sent", summary, message_id, commit=False)
        _record_received(conn, project_id, target, summary, message_id)
    conn.commit()
    return message_id


def _record_received(conn, project_id, target, summary, message_id) -> None:
    targets = worker_agents(conn, project_id) if target == "all" else [target]
    for name in targets:
        row = conn.execute(
            "SELECT is_human FROM agents WHERE project_id = ? AND name = ?", (project_id, name)
        ).fetchone()
        if row and row["is_human"]:
            continue
        record_event(conn, project_id, name, "received", summary, message_id, commit=False)


def decide_message(conn, message_id, status, decided_by="you", decision_note="") -> None:
    if status not in {"approved", "rejected"}:
        raise ValueError("status must be approved or rejected")
    row = conn.execute(
        "SELECT project_id, sender, target, subject, body FROM messages "
        "WHERE id = ? AND status = 'pending'", (message_id,)
    ).fetchone()
    cur = conn.execute(
        """
        UPDATE messages SET status = ?, decided_at = ?, decided_by = ?, decision_note = ?
        WHERE id = ? AND status = 'pending'
        """,
        (status, utc_now(), decided_by, decision_note, message_id),
    )
    if cur.rowcount == 0:
        conn.commit()
        raise ValueError(f"message {message_id} is not pending or does not exist")
    if row is not None and status == "approved":
        summary = (row["subject"] or row["body"])[:160]
        record_event(conn, row["project_id"], row["sender"], "sent", summary, message_id, commit=False)
        _record_received(conn, row["project_id"], row["target"], summary, message_id)
    conn.commit()


def update_status(conn, project_id, name, current_task=None) -> None:
    ensure_agent(conn, project_id, name)
    if current_task is not None:
        conn.execute(
            "UPDATE agents SET current_task = ?, status_updated_at = ? "
            "WHERE project_id = ? AND name = ?",
            (current_task, utc_now(), project_id, name),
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

    def _resolve_project(self, given: str | None) -> str:
        ids = project_ids(self.config)
        if given and given in ids:
            return given
        return default_project_id(self.config)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            self.send_text(html, content_type="text/html")
            return
        if parsed.path == "/api/config":
            self.send_json({"room": self.config.get("room", {})})
            return
        if parsed.path == "/api/projects":
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                self.send_json({"projects": list_projects(conn),
                                "default": default_project_id(self.config)})
            return
        if parsed.path == "/api/state":
            query = parse_qs(parsed.query)
            project = self._resolve_project(query.get("project", [None])[0])
            agent = query.get("agent", [None])[0]
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                self.send_json(list_state(conn, project, agent=agent))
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
                    project = self._resolve_project(payload.get("project"))
                    message_id = add_message(
                        conn, project,
                        sender=str(payload.get("sender", "unknown")).strip() or "unknown",
                        target=str(payload.get("target", "all")).strip() or "all",
                        kind=str(payload.get("kind", "note")).strip() or "note",
                        subject=str(payload.get("subject", "")).strip(),
                        body=body,
                        context=str(payload.get("context", "")).strip(),
                        status=status,
                    )
                    self.send_json({"id": message_id, "project_id": project})
                    return

                parts = parsed.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "messages"]:
                    message_id = int(parts[2])
                    action = parts[3]
                    if action in {"approve", "reject"}:
                        decide_message(conn, message_id,
                                       "approved" if action == "approve" else "rejected")
                        self.send_json({"ok": True})
                        return
                if len(parts) == 4 and parts[:2] == ["api", "agents"]:
                    name = parts[2]
                    payload = self.read_json()
                    project = self._resolve_project(payload.get("project"))
                    if parts[3] == "status":
                        update_status(conn, project, name, current_task=payload.get("current_task"))
                        self.send_json({"ok": True})
                        return
                    if parts[3] == "event":
                        record_event(conn, project, name,
                                     str(payload.get("type", "")),
                                     summary=str(payload.get("summary", "")))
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
    print(f"Projects: {', '.join(project_ids(config))}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down")
    finally:
        server.server_close()
