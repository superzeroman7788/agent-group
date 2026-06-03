"""Role workbench data: discussions, traces, reads, project docs (workflow layer)."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

DOC_LABELS = ("老板结论", "需复核", "同步中", "只追加", "自动留存")
DOC_EXTS = (".md", ".txt", ".json", ".csv", ".yaml", ".yml")
DOC_SKIP_PARTS = {".git", ".gradle", ".idea", ".venv", "node_modules", "build", ".next", "dist"}


def _room():
    from core import room
    return room


def default_docs_root(config: dict | None = None) -> Path:
    if config and config.get("docs_root"):
        return Path(config["docs_root"]).expanduser().resolve()
    think = Path("/Users/bryan/think")
    if think.exists():
        return think
    return _room().REPO_ROOT.parent


def init_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS workbench_traces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            role TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'note',
            source TEXT NOT NULL DEFAULT 'http',
            links TEXT NOT NULL DEFAULT '[]',
            task_id INTEGER,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS workbench_reads (
            project_id TEXT NOT NULL,
            role TEXT NOT NULL,
            item_type TEXT NOT NULL,
            item_id INTEGER NOT NULL,
            read_at TEXT NOT NULL,
            PRIMARY KEY (project_id, role, item_type, item_id)
        );

        CREATE TABLE IF NOT EXISTS workbench_discussions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            title TEXT NOT NULL,
            owner TEXT NOT NULL DEFAULT 'you',
            status TEXT NOT NULL DEFAULT 'open',
            conclusion TEXT NOT NULL DEFAULT '',
            doc_path TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS workbench_discussion_turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            discussion_id INTEGER NOT NULL,
            speaker TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS workbench_doc_labels (
            path TEXT PRIMARY KEY,
            label TEXT NOT NULL DEFAULT '同步中',
            owner TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_workbench_traces_role
        ON workbench_traces(project_id, role, id DESC);

        CREATE INDEX IF NOT EXISTS idx_workbench_discussions_project
        ON workbench_discussions(project_id, id DESC);

        CREATE TABLE IF NOT EXISTS work_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            agent TEXT NOT NULL,
            trigger TEXT NOT NULL,
            ref_type TEXT NOT NULL DEFAULT '',
            ref_id INTEGER,
            summary TEXT NOT NULL DEFAULT '',
            payload TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            delivered_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_work_queue_agent_pending
        ON work_queue(project_id, agent, delivered_at, id);
        """
    )
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(workbench_traces)")]
    if "task_id" not in cols:
        conn.execute("ALTER TABLE workbench_traces ADD COLUMN task_id INTEGER")
    conn.commit()


def _safe_dir(docs_root: Path, rel: str = "") -> Path:
    root = docs_root.resolve()
    target = (root / rel).resolve() if rel else root
    if target != root and root not in target.parents and target != root:
        raise ValueError("path escapes docs root")
    return target


def _safe_file(docs_root: Path, rel: str, must_exist: bool = True) -> Path:
    path = _safe_dir(docs_root, rel)
    if path.suffix.lower() not in DOC_EXTS:
        raise ValueError("only text documents are allowed")
    if must_exist and not path.is_file():
        raise ValueError(f"file not found: {rel}")
    return path


def list_docs(docs_root: Path, conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    labels = {
        r["path"]: dict(r)
        for r in conn.execute("SELECT path, label, owner, updated_at FROM workbench_doc_labels")
    }
    finalized = {
        r["doc_path"]: r
        for r in conn.execute(
            "SELECT doc_path, title FROM workbench_discussions WHERE status = 'finalized' AND doc_path != ''"
        )
    }
    docs = []
    root = _safe_dir(docs_root)
    candidates = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in DOC_EXTS:
            continue
        if any(p.startswith(".") for p in path.relative_to(root).parts):
            continue
        if any(part in DOC_SKIP_PARTS for part in path.relative_to(root).parts):
            continue
        candidates.append(path)
    candidates.sort(key=lambda p: (0 if "uploads" in p.relative_to(root).parts else 1, str(p.relative_to(root))))
    for path in candidates[:limit]:
        rel = str(path.relative_to(root))
        meta = labels.get(rel, {})
        if meta.get("label") == "__hidden__":
            continue
        label = meta.get("label")
        if not label and rel in finalized:
            label = "老板结论"
        if not label:
            label = "同步中"
        stat = path.stat()
        docs.append({
            "path": rel,
            "name": path.name,
            "size": stat.st_size,
            "updated_at": int(stat.st_mtime),
            "label": label,
            "owner": meta.get("owner") or ("老板" if label == "老板结论" else "Codex PM"),
        })
    return docs


def read_doc(docs_root: Path, rel: str) -> dict:
    path = _safe_file(docs_root, rel)
    return {"path": rel, "content": path.read_text(encoding="utf-8")}


def delete_doc(docs_root: Path, conn: sqlite3.Connection, rel: str) -> dict:
    _safe_file(docs_root, rel)
    conn.execute(
        """
        INSERT INTO workbench_doc_labels(path, label, owner, updated_at)
        VALUES (?, '__hidden__', '', ?)
        ON CONFLICT(path) DO UPDATE SET label='__hidden__', owner='', updated_at=excluded.updated_at
        """,
        (rel, _room().utc_now()),
    )
    conn.commit()
    return {"ok": True, "path": rel, "hidden": True}


def write_doc(docs_root: Path, conn: sqlite3.Connection, rel: str, content: str, mode: str = "overwrite",
              label: str = "", owner: str = "") -> dict:
    path = _safe_file(docs_root, rel, must_exist=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "append":
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(content)
    else:
        path.write_text(content, encoding="utf-8")
    if label:
        conn.execute(
            """
            INSERT INTO workbench_doc_labels(path, label, owner, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET label=excluded.label, owner=excluded.owner, updated_at=excluded.updated_at
            """,
            (rel, label, owner, _room().utc_now()),
        )
        conn.commit()
    return {"ok": True, "path": rel, "mode": mode, "bytes": path.stat().st_size}


def _upload_name(name: str) -> str:
    raw = Path(name or "document.txt").name
    stem = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "-", Path(raw).stem).strip("-._")
    ext = Path(raw).suffix.lower()
    if ext not in DOC_EXTS:
        ext = ".txt"
    return f"{stem or 'document'}{ext}"


def upload_docs(docs_root: Path, conn: sqlite3.Connection, files: list[dict],
                label: str = "同步中", owner: str = "老板") -> dict:
    saved = []
    if not files:
        raise ValueError("请选择要上传的文件")
    for item in files:
        if not isinstance(item, dict):
            continue
        name = _upload_name(str(item.get("name") or "document.txt"))
        content = str(item.get("text") or "")
        rel = f"docs/uploads/{name}"
        candidate = rel
        index = 2
        while _safe_file(docs_root, candidate, must_exist=False).exists():
            p = Path(rel)
            candidate = f"{p.parent}/{p.stem}-{index}{p.suffix}"
            index += 1
        out = write_doc(docs_root, conn, candidate, content, mode="overwrite", label=label, owner=owner)
        saved.append(out)
    return {"ok": True, "saved": saved}


def start_discussion(conn, project_id: str, title: str, owner: str = "you", initial_note: str = "") -> int:
    now = _room().utc_now()
    cur = conn.execute(
        """
        INSERT INTO workbench_discussions(project_id, title, owner, status, created_at, updated_at)
        VALUES (?, ?, ?, 'open', ?, ?)
        """,
        (project_id, title, owner, now, now),
    )
    discussion_id = int(cur.lastrowid)
    if initial_note:
        conn.execute(
            """
            INSERT INTO workbench_discussion_turns(discussion_id, speaker, role, body, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (discussion_id, owner, "boss", initial_note, now),
        )
    conn.commit()
    return discussion_id


def add_discussion_turn(conn, discussion_id: int, speaker: str, body: str, role_name: str = "") -> int:
    now = _room().utc_now()
    if not conn.execute("SELECT 1 FROM workbench_discussions WHERE id = ?", (discussion_id,)).fetchone():
        raise ValueError(f"discussion {discussion_id} does not exist")
    cur = conn.execute(
        """
        INSERT INTO workbench_discussion_turns(discussion_id, speaker, role, body, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (discussion_id, speaker, role_name, body, now),
    )
    conn.execute("UPDATE workbench_discussions SET updated_at = ? WHERE id = ?", (now, discussion_id))
    conn.commit()
    return int(cur.lastrowid)


def finalize_discussion(conn, docs_root: Path, discussion_id: int, conclusion: str,
                        doc_path: str = "", append_to_doc: bool = False) -> dict:
    now = _room().utc_now()
    row = conn.execute(
        "SELECT project_id, title FROM workbench_discussions WHERE id = ?", (discussion_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"discussion {discussion_id} does not exist")
    conn.execute(
        """
        UPDATE workbench_discussions
        SET status = 'finalized', conclusion = ?, doc_path = ?, updated_at = ?
        WHERE id = ?
        """,
        (conclusion, doc_path, now, discussion_id),
    )
    conn.commit()
    if append_to_doc and doc_path:
        heading = f"\n\n## 讨论结论: {row['title']}\n\n{conclusion.strip()}\n"
        write_doc(docs_root, conn, doc_path, heading, mode="append", label="老板结论", owner="老板")
    elif doc_path:
        conn.execute(
            """
            INSERT INTO workbench_doc_labels(path, label, owner, updated_at)
            VALUES (?, '老板结论', '老板', ?)
            ON CONFLICT(path) DO UPDATE SET label='老板结论', owner='老板', updated_at=excluded.updated_at
            """,
            (doc_path, now),
        )
        conn.commit()
    return {"ok": True, "discussion_id": discussion_id, "status": "finalized", "doc_path": doc_path}


def list_discussions(conn, project_id: str, limit: int = 30) -> list[dict]:
    rows = conn.execute(
        """
        SELECT d.*, COUNT(t.id) AS turn_count
        FROM workbench_discussions d
        LEFT JOIN workbench_discussion_turns t ON t.discussion_id = d.id
        WHERE d.project_id = ?
        GROUP BY d.id
        ORDER BY d.id DESC LIMIT ?
        """,
        (project_id, limit),
    )
    return [_room().row_to_dict(r) for r in rows]


def get_discussion(conn, discussion_id: int) -> dict:
    row = conn.execute("SELECT * FROM workbench_discussions WHERE id = ?", (discussion_id,)).fetchone()
    if not row:
        raise ValueError(f"discussion {discussion_id} does not exist")
    turns = conn.execute(
        "SELECT * FROM workbench_discussion_turns WHERE discussion_id = ? ORDER BY id", (discussion_id,)
    )
    room = _room()
    return {"discussion": room.row_to_dict(row), "turns": [room.row_to_dict(t) for t in turns]}


def report_trace(conn, project_id: str, role: str, title: str, body: str = "",
                 status: str = "note", source: str = "http", links: list | None = None,
                 task_id: int | None = None) -> int:
    event_type = {
        "done": "done", "blocked": "blocked", "received": "received", "started": "received",
        "sent": "sent", "awaiting": "awaiting", "review": "awaiting",
    }.get(status, "received")
    _room().ensure_agent(conn, project_id, role)
    cur = conn.execute(
        """
        INSERT INTO workbench_traces(project_id, role, title, body, status, source, links, task_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (project_id, role, title, body, status, source,
         json.dumps(links or [], ensure_ascii=False), task_id, _room().utc_now()),
    )
    _room().record_event(conn, project_id, role, event_type, title, None, commit=False)
    conn.commit()
    return int(cur.lastrowid)


def mark_read(conn, project_id: str, role: str, item_type: str, item_id: int) -> None:
    allowed = {"task", "message", "trace", "discussion", "result"}
    if item_type not in allowed:
        raise ValueError(f"item_type must be one of {sorted(allowed)}")
    conn.execute(
        """
        INSERT INTO workbench_reads(project_id, role, item_type, item_id, read_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(project_id, role, item_type, item_id) DO UPDATE SET read_at = excluded.read_at
        """,
        (project_id, role, item_type, item_id, _room().utc_now()),
    )
    conn.commit()


def _is_unread(conn, project_id: str, role: str, item_type: str, item_id: int) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM workbench_reads
        WHERE project_id = ? AND role = ? AND item_type = ? AND item_id = ?
        """,
        (project_id, role, item_type, item_id),
    ).fetchone()
    return row is None


def list_role_items(conn, project_id: str, role: str, unread_only: bool = True, limit: int = 50) -> dict:
    traces = []
    for row in conn.execute(
        """
        SELECT wt.id AS item_id, wt.*
        FROM workbench_traces wt
        WHERE wt.project_id = ? AND wt.role = ?
        ORDER BY wt.id DESC LIMIT ?
        """,
        (project_id, role, limit),
    ):
        item = dict(row) | {"item_type": "trace"}
        item["links"] = json.loads(item.get("links") or "[]")
        if unread_only and not _is_unread(conn, project_id, role, "trace", item["item_id"]):
            continue
        traces.append(item)

    tasks = []
    assignees = assignees_for_role(role)
    placeholders = ",".join("?" * len(assignees))
    for row in conn.execute(
        f"""
        SELECT t.id AS item_id, t.*
        FROM tasks t
        WHERE t.project_id = ? AND t.assignee IN ({placeholders})
          AND t.status IN ('auto', 'notify', 'awaiting', 'approved')
        ORDER BY t.id DESC LIMIT ?
        """,
        (project_id, *assignees, limit),
    ):
        item = dict(row) | {"item_type": "task"}
        if unread_only and not _is_unread(conn, project_id, role, "task", item["item_id"]):
            continue
        tasks.append(item)

    reviews = []
    if role in {"you", "老板", "boss"}:
        sql = "m.status = 'pending' AND (m.target = ? OR m.target = 'you')"
        params: list[Any] = [project_id, role]
    else:
        sql = "m.status = 'approved' AND (m.target = ? OR m.target = 'all')"
        params = [project_id, role]
    for row in conn.execute(
        f"""
        SELECT m.id AS item_id, m.*
        FROM messages m
        WHERE m.project_id = ? AND {sql}
        ORDER BY m.id DESC LIMIT ?
        """,
        (*params, limit),
    ):
        item = dict(row) | {"item_type": "message"}
        try:
            item["images"] = json.loads(item.get("images") or "[]")
        except (TypeError, ValueError):
            item["images"] = []
        if unread_only and not _is_unread(conn, project_id, role, "message", item["item_id"]):
            continue
        reviews.append(item)

    return {
        "project": project_id,
        "role": role,
        "traces": traces,
        "tasks": tasks,
        "reviews": reviews,
        "counts": {"traces": len(traces), "tasks": len(tasks), "reviews": len(reviews)},
    }


# --------------------------------------------------------------------------- #
# Work queue (runner wake — no LLM in agent-group)
# --------------------------------------------------------------------------- #

# Legacy DB rows may still use short names (codex / cursor) while config uses codex-fe / cursor-be.
ASSIGNEE_ALIASES: dict[str, list[str]] = {
    "codex-fe": ["codex-fe", "codex"],
    "codex-pm": ["codex-pm", "cowork"],
    "cursor-be": ["cursor-be", "cursor"],
}


def assignees_for_role(role: str) -> list[str]:
    return ASSIGNEE_ALIASES.get(role, [role])


def agents_for_wake(conn: sqlite3.Connection, project_id: str, target: str) -> list[str]:
    """Resolve message target to worker agent names (never the human boss)."""
    room = _room()
    if target == "all":
        rows = conn.execute(
            "SELECT name FROM agents WHERE project_id = ? AND is_human = 0 ORDER BY name",
            (project_id,),
        )
        return [r["name"] for r in rows]
    row = conn.execute(
        "SELECT is_human FROM agents WHERE project_id = ? AND name = ?",
        (project_id, target),
    ).fetchone()
    if row and not row["is_human"]:
        return [target]
    return []


def enqueue_wake(
    conn: sqlite3.Connection,
    project_id: str,
    agent: str,
    trigger: str,
    ref_type: str,
    ref_id: int | None,
    summary: str,
    payload: dict | None = None,
    *,
    commit: bool = True,
) -> int:
    room = _room()
    room.ensure_agent(conn, project_id, agent)
    cur = conn.execute(
        """
        INSERT INTO work_queue(project_id, agent, trigger, ref_type, ref_id, summary, payload, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            project_id,
            agent,
            trigger,
            ref_type,
            ref_id,
            (summary or "")[:200],
            json.dumps(payload or {}, ensure_ascii=False),
            room.utc_now(),
        ),
    )
    if commit:
        conn.commit()
    return int(cur.lastrowid)


def pop_wake_job(conn: sqlite3.Connection, project_id: str, agent: str) -> dict | None:
    room = _room()
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        """
        SELECT * FROM work_queue
        WHERE project_id = ? AND agent = ? AND delivered_at IS NULL
        ORDER BY id ASC LIMIT 1
        """,
        (project_id, agent),
    ).fetchone()
    if row is None:
        conn.commit()
        return None
    conn.execute(
        "UPDATE work_queue SET delivered_at = ? WHERE id = ?",
        (room.utc_now(), row["id"]),
    )
    conn.commit()
    item = room.row_to_dict(row)
    try:
        item["payload"] = json.loads(item.get("payload") or "{}")
    except (TypeError, ValueError):
        item["payload"] = {}
    return item


def wait_wake(conn: sqlite3.Connection, project_id: str, agent: str, block_sec: int = 60) -> dict | None:
    import time

    block_sec = max(1, min(int(block_sec), 120))
    deadline = time.time() + block_sec
    while time.time() < deadline:
        job = pop_wake_job(conn, project_id, agent)
        if job:
            return job
        time.sleep(0.4)
    return None


def latest_open_task(conn: sqlite3.Connection, project_id: str, assignee: str) -> dict | None:
    room = _room()
    names = assignees_for_role(assignee)
    placeholders = ",".join("?" * len(names))
    row = conn.execute(
        f"""
        SELECT id, title, status, assignee FROM tasks
        WHERE project_id = ? AND assignee IN ({placeholders})
          AND status IN ('notify', 'approved', 'auto', 'awaiting')
        ORDER BY id DESC LIMIT 1
        """,
        (project_id, *names),
    ).fetchone()
    return room.row_to_dict(row) if row else None
