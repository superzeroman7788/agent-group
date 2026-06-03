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

import base64
import json
import mimetypes
import os
import sqlite3
import subprocess
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error as urlerror
from urllib.parse import parse_qs, unquote, urlparse
from urllib import request as urlrequest

from core import gate_bridge as gb
from core import workbench as wb


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
IMAGE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
}
MAX_TASK_FILE_BYTES = 200_000
MAX_TASK_FILES = 5
DEFAULT_DECISION_TIMEOUT_SECONDS = 300


def artifacts_dir(db_path) -> Path:
    d = Path(db_path).parent / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_ext(name: str) -> str:
    ext = Path(name).suffix.lower()
    return ext if ext in IMAGE_EXTS else ".png"


def save_artifact_bytes(db_path, data: bytes, name: str = "img.png") -> str:
    """Store image bytes under <db>/artifacts and return the stored filename."""
    fn = f"{uuid.uuid4().hex[:12]}{_safe_ext(name)}"
    (artifacts_dir(db_path) / fn).write_bytes(data)
    return fn


def save_artifact_path(db_path, path: str) -> str:
    p = Path(path).expanduser()
    return save_artifact_bytes(db_path, p.read_bytes(), p.name)


def save_uploaded(db_path, items) -> list[str]:
    """items: [{name, data}] where data is base64 (optionally a data: URL)."""
    out = []
    for it in items or []:
        data = (it or {}).get("data", "")
        if isinstance(data, str) and data.strip().startswith("data:") and "," in data:
            data = data.split(",", 1)[1]
        try:
            raw = base64.b64decode(data)
        except (ValueError, TypeError):
            continue
        out.append(save_artifact_bytes(db_path, raw, (it or {}).get("name", "img.png")))
    return out


def read_task_file(path_text: str) -> tuple[str, str]:
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    else:
        path = path.resolve()
    if not path.is_file():
        raise ValueError(f"本地文件不存在: {path}")
    size = path.stat().st_size
    if size > MAX_TASK_FILE_BYTES:
        raise ValueError(f"本地文件太大: {path} ({size} bytes, limit {MAX_TASK_FILE_BYTES})")
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="replace")
    return str(path), text


def append_local_files_to_body(body: str, file_paths: list[str]) -> str:
    paths = [str(p).strip() for p in file_paths if str(p).strip()]
    if not paths:
        return body
    if len(paths) > MAX_TASK_FILES:
        raise ValueError(f"一次最多读取 {MAX_TASK_FILES} 个本地文件")
    sections = ["", "", "## 老板附加的本地文件", ""]
    for path_text in paths:
        path, text = read_task_file(path_text)
        sections.append(f"### {path}")
        sections.append("```text")
        sections.append(text)
        sections.append("```")
        sections.append("")
    return body.rstrip() + "\n".join(sections)


def append_uploaded_files_to_body(body: str, files: list[dict]) -> str:
    files = [item for item in files if isinstance(item, dict)]
    if not files:
        return body
    if len(files) > MAX_TASK_FILES:
        raise ValueError(f"一次最多选择 {MAX_TASK_FILES} 个本地文件")
    sections = ["", "", "## 老板选择的本地文件", ""]
    for item in files:
        name = str(item.get("name") or "未命名文件").strip()
        text = str(item.get("text") or "")
        if len(text.encode("utf-8")) > MAX_TASK_FILE_BYTES:
            raise ValueError(f"本地文件太大: {name} (limit {MAX_TASK_FILE_BYTES} bytes)")
        sections.append(f"### {name}")
        sections.append("```text")
        sections.append(text)
        sections.append("```")
        sections.append("")
    return body.rstrip() + "\n".join(sections)


def _compact_text(value: str, limit: int = 12000) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _extract_json_object(text: str) -> dict:
    text = str(text or "").strip()
    if not text:
        raise ValueError("LLM 没有返回内容")
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        value = json.loads(text[start : end + 1])
        if isinstance(value, dict):
            return value
    raise ValueError("LLM 返回不是可解析的 JSON")


def _safe_llm_env() -> dict[str, str]:
    env = {}
    for key in ("HOME", "PATH", "USER", "LOGNAME", "SHELL", "TERM", "TMPDIR", "LANG", "LC_ALL"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _openai_chat(config: dict, prompt: str, timeout: int) -> str:
    api_key_env = str(config.get("api_key_env") or "OPENAI_API_KEY").strip()
    api_key = os.environ.get(api_key_env, "").strip()
    if not api_key:
        raise ValueError(f"OpenAI 挑战者缺少环境变量 {api_key_env}")
    base_url = str(config.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    model = str(config.get("model") or "gpt-4.1-mini").strip()
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a strict structured reviewer. Return only the requested JSON."},
            {"role": "user", "content": prompt},
        ],
        "temperature": float(config.get("temperature", 0.2)),
    }
    req = urlrequest.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urlrequest.urlopen(req, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except urlerror.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ValueError(f"OpenAI 挑战者请求失败: HTTP {exc.code} {detail[:800]}") from exc
    except urlerror.URLError as exc:
        raise ValueError(f"OpenAI 挑战者网络失败: {exc}") from exc
    choices = data.get("choices") or []
    if not choices:
        raise ValueError("OpenAI 挑战者没有返回 choice")
    message = choices[0].get("message") or {}
    return _compact_text(str(message.get("content") or ""))


def _decision_runner(config: dict, prompt: str) -> str:
    runner = str(config.get("runner") or "disabled")
    if not config.get("enabled", runner != "disabled") or runner == "disabled":
        raise ValueError("这个决策角色还没有启用")
    timeout = int(config.get("timeout_seconds") or DEFAULT_DECISION_TIMEOUT_SECONDS)
    model = str(config.get("model") or "").strip()
    if runner == "openai_chat":
        return _openai_chat(config, prompt, timeout)
    executable = str(config.get("executable") or "").strip()
    if not executable:
        raise ValueError("决策角色缺少 executable")
    exe = Path(executable)
    if not exe.is_absolute() or not exe.exists():
        raise ValueError("决策角色 executable 必须是存在的绝对路径")
    if runner == "claude_code":
        argv = [str(exe), "-p", "--output-format", "stream-json", "--verbose"]
        if model:
            argv.extend(["--model", model])
        tools = str(config.get("tools") or "").strip()
        if tools:
            argv.extend(["--tools", tools])
        allowed_tools = config.get("allowed_tools") or []
        if isinstance(allowed_tools, list):
            allowed_tools = ",".join(str(item).strip() for item in allowed_tools if str(item).strip())
        else:
            allowed_tools = str(allowed_tools).strip()
        if allowed_tools:
            argv.extend(["--allowedTools", allowed_tools])
        completed = subprocess.run(
            argv,
            input=prompt,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
            env=_safe_llm_env(),
        )
        if completed.returncode != 0:
            raise ValueError(_compact_text(completed.stderr or completed.stdout or "主大脑执行失败", 1200))
        texts = []
        for line in completed.stdout.splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if item.get("type") == "result" and isinstance(item.get("result"), str):
                texts.append(item["result"])
            msg = item.get("message")
            if isinstance(msg, dict):
                for part in msg.get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "text":
                        texts.append(str(part.get("text") or ""))
        return _compact_text(texts[-1] if texts else completed.stdout)
    if runner == "kimi_cli":
        argv = [str(exe), "--quiet", "-p", prompt]
        if model:
            argv[1:1] = ["--model", model]
        completed = subprocess.run(
            argv,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
            cwd=str(THINK_SITE_ROOT),
            env=_safe_llm_env(),
        )
        if completed.returncode != 0:
            raise ValueError(_compact_text(completed.stderr or completed.stdout or "挑战者执行失败", 1200))
        return _compact_text(completed.stdout)
    raise ValueError(f"不支持的决策 runner: {runner}")


def _decision_meeting_config(config: dict) -> dict:
    return config.get("decision_meeting") or {}


def _conversation_text(messages: list[dict]) -> str:
    lines = []
    for item in messages[-20:]:
        role = "老板" if item.get("role") == "boss" else "主大脑"
        body = str(item.get("content") or "").strip()
        if body:
            lines.append(f"{role}: {body}")
    return "\n\n".join(lines)


def build_decision_plan(config: dict, messages: list[dict]) -> dict:
    meeting = _decision_meeting_config(config)
    brain = meeting.get("main_brain") or {}
    convo = _conversation_text(messages)
    if not convo:
        raise ValueError("请先输入讨论内容")
    system = str(brain.get("system_prompt") or "").strip() or (
        "你是老板的前置主大脑。请把多轮讨论浓缩成结构化 v1 方案。"
    )
    prompt = f"""{system}

请只返回 JSON, 不要 Markdown, 字段固定:
{{
  "title": "方案标题",
  "objective": "目标",
  "context": "上下文和前提",
  "approach": "v1 方案",
  "output_criteria": "产出标准",
  "constraints": "约束",
  "checkpoints": "回报节点"
}}

老板和主大脑讨论如下:
{convo}
"""
    data = _extract_json_object(_decision_runner(brain, prompt))
    return {
        "title": str(data.get("title") or "v1 方案").strip(),
        "objective": str(data.get("objective") or "").strip(),
        "context": str(data.get("context") or "").strip(),
        "approach": str(data.get("approach") or "").strip(),
        "output_criteria": str(data.get("output_criteria") or "").strip(),
        "constraints": str(data.get("constraints") or "").strip(),
        "checkpoints": str(data.get("checkpoints") or "").strip(),
    }


def reply_decision_meeting(config: dict, messages: list[dict]) -> str:
    meeting = _decision_meeting_config(config)
    brain = meeting.get("main_brain") or {}
    convo = _conversation_text(messages)
    if not convo:
        raise ValueError("请先输入讨论内容")
    system = str(brain.get("system_prompt") or "").strip() or "你是老板的前置主大脑。"
    prompt = f"""{system}

请继续和老板 1v1 讨论。目标是把大方向澄清到足够形成 v1 方案。
要求:
- 用大白话, 不要技术黑话。
- 一次最多给 3 个要点。
- 如果信息足够, 明确说“我认为可以形成 v1 方案了”。
- 不要派活, 不要改文件。

当前讨论:
{convo}
"""
    return _decision_runner(brain, prompt)


def challenge_decision_plan(config: dict, plan: dict) -> dict:
    meeting = _decision_meeting_config(config)
    challengers = meeting.get("challengers") or []
    challenger = next((c for c in challengers if c.get("enabled")), None)
    if not challenger:
        return {
            "enabled": False,
            "name": "魔鬼代言人",
            "stance": "未启用",
            "risks": ["挑战者插槽已预留，但当前配置是 disabled。"],
            "omissions": [],
            "suggestions": ["在 config/room.json 的 decision_meeting.challengers 中启用后再运行结构化审查。"],
            "raw": "",
        }
    system = str(challenger.get("system_prompt") or "").strip() or (
        "你是魔鬼代言人，只负责审查风险、漏洞和隐含假设。"
    )
    prompt = f"""{system}

请审查下面 v1 方案。只返回 JSON, 不要 Markdown, 字段固定:
{{
  "stance": "同意 / 部分同意 / 反对",
  "risks": ["风险, 每条一行"],
  "omissions": ["遗漏, 每条一行"],
  "suggestions": ["具体修改建议, 每条一行"]
}}

v1 方案:
{json.dumps(plan, ensure_ascii=False, indent=2)}
"""
    raw = _decision_runner(challenger, prompt)
    data = _extract_json_object(raw)
    return {
        "enabled": True,
        "name": str(challenger.get("name") or "魔鬼代言人"),
        "stance": str(data.get("stance") or "部分同意"),
        "risks": [str(x) for x in (data.get("risks") or [])],
        "omissions": [str(x) for x in (data.get("omissions") or [])],
        "suggestions": [str(x) for x in (data.get("suggestions") or [])],
        "raw": raw,
    }


REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "room.json"
WEB_DIR = REPO_ROOT / "web"
DEFAULT_DB = REPO_ROOT / ".data" / "agent-group.sqlite"
THINK_SITE_ROOT = Path("/Users/bryan/think")

EVENT_TYPES = ("awaiting", "sent", "received", "done", "blocked")

# 三档委托级别
LEVELS = ("auto", "notify", "approve")

# 动作类别 → 默认级别 + 大白话标签 + 闸门理由(按「可逆性×影响面×把握度」三轴拍的,默认保守)。
# 每个项目可在 config 里覆盖个别动作的级别 —— 策略表按项目作用域。
ACTION_META = {
    "ask":               {"label": "提问 / 讨论",     "level": "auto",    "reason": "可逆、影响小 → 放手"},
    "design":            {"label": "出方案 / 设计",   "level": "auto",    "reason": "可逆、随时能改 → 放手"},
    "implement":         {"label": "普通写代码 / 实现", "level": "notify",  "reason": "普通代码可回滚,靠结果和测试把关 → 自主做,事后知会你"},
    "test":              {"label": "跑测试 / 验证",   "level": "auto",    "reason": "只读验证 → 放手"},
    "refactor":          {"label": "重构整理",        "level": "notify",  "reason": "不动契约的重构可回滚 → 自主做,事后知会你"},
    # 结构性 / 契约性 / 决策性改动:即使技术可回滚也属高影响,别的成员都依赖它们。
    "change_architecture": {"label": "改架构",            "level": "approve", "reason": "牵一发动全身、高影响 → 要你拍板"},
    "change_schema":       {"label": "改数据库 schema",   "level": "approve", "reason": "表结构是契约,改坏波及所有成员 → 要你拍板"},
    "change_contract":     {"label": "改接口契约 / 锁定决策", "level": "approve", "reason": "别的成员都依赖这些约定,坏改动代价远超回滚 → 要你拍板"},
    "deploy":            {"label": "部署 / 上线",     "level": "approve", "reason": "不可逆 × 高影响 → 必须你批"},
    "delete_data":       {"label": "删除 / 迁移数据", "level": "approve", "reason": "不可逆 → 必须你批"},
    "external_message":  {"label": "对外发消息",      "level": "approve", "reason": "对外收不回 → 必须你批"},
    "spend":             {"label": "花钱",           "level": "approve", "reason": "有真实代价 → 必须你批"},
}

LEVEL_LABELS = {"auto": "自主", "notify": "事后通知", "approve": "事前批准"}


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
        project.setdefault("director", "active")   # active | dormant
        project.setdefault("coordinator", "")
    return config


def project_ids(config: dict) -> list[str]:
    return [p["id"] for p in config["projects"]]


def default_project_id(config: dict) -> str:
    return config["projects"][0]["id"] if config["projects"] else "default"


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #

class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        try:
            super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30, factory=ClosingConnection)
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
            director TEXT NOT NULL DEFAULT 'active',
            coordinator TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS agents (
            project_id TEXT NOT NULL,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT '',
            color TEXT NOT NULL DEFAULT '#6d7480',
            cost TEXT NOT NULL DEFAULT 'cheap',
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
            decision_note TEXT NOT NULL DEFAULT '',
            images TEXT NOT NULL DEFAULT '[]'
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

        -- 委托策略表:每个项目各一份(策略表按项目作用域)
        CREATE TABLE IF NOT EXISTS policies (
            project_id TEXT NOT NULL,
            action_class TEXT NOT NULL,
            level TEXT NOT NULL DEFAULT 'approve',
            PRIMARY KEY (project_id, action_class)
        );

        -- Director 接到的高层目标
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        -- Director 拆出的任务
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            goal_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            assignee TEXT NOT NULL,
            action_class TEXT NOT NULL,
            level TEXT NOT NULL,
            status TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            decided_at TEXT
        );

        -- 结果验证卡:任务完成后,把产出翻译成老板能懂的东西(不是代码)
        CREATE TABLE IF NOT EXISTS results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            task_id INTEGER NOT NULL,
            verdict TEXT NOT NULL DEFAULT '',
            test_status TEXT NOT NULL DEFAULT 'none',
            test_detail TEXT NOT NULL DEFAULT '',
            preview TEXT NOT NULL DEFAULT '',
            diff TEXT NOT NULL DEFAULT '',
            verifier TEXT NOT NULL DEFAULT '',
            images TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_messages_project_status
        ON messages(project_id, status, id DESC);

        CREATE INDEX IF NOT EXISTS idx_events_project_agent
        ON events(project_id, agent, id DESC);

        CREATE INDEX IF NOT EXISTS idx_tasks_project
        ON tasks(project_id, id DESC);

        CREATE INDEX IF NOT EXISTS idx_results_project
        ON results(project_id, id DESC);
        """
    )
    _ensure_column(conn, "messages", "images", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "results", "images", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(conn, "results", "review_status", "TEXT NOT NULL DEFAULT 'pending'")
    _ensure_column(conn, "results", "claimed_test_status", "TEXT NOT NULL DEFAULT 'none'")
    _ensure_column(conn, "results", "decided_by", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "results", "decided_at", "TEXT")
    _ensure_column(conn, "results", "gate_message_id", "INTEGER")
    _ensure_column(conn, "results", "gate_delivery_id", "INTEGER")
    _ensure_column(conn, "results", "gate_result_id", "INTEGER")
    _ensure_column(conn, "results", "gate_target", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "results", "is_human_decision", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "results", "decision_note", "TEXT NOT NULL DEFAULT ''")
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_results_gate_result
        ON results(project_id, gate_result_id)
        WHERE gate_result_id IS NOT NULL
        """
    )
    # One-time backfill: legacy rows had effective test_status but no claimed_* / review_*.
    conn.execute(
        """
        UPDATE results SET review_status = 'approved',
               claimed_test_status = test_status
        WHERE review_status = 'pending' AND decided_at IS NULL
          AND claimed_test_status = 'none' AND test_status IN ('pass', 'fail')
          AND created_at < '2026-06-01'
        """
    )
    if config is not None:
        sync_config(conn, config)
    wb.init_tables(conn)
    conn.commit()


def _ensure_column(conn, table, col, decl) -> None:
    """Add a column to an existing table if missing (migration for live DBs)."""
    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def sync_config(conn: sqlite3.Connection, config: dict) -> None:
    """Config is the source of truth for projects + agent name/role/color.
    Per-agent status (current task) is preserved across syncs."""
    human = config.get("human") or {}
    now = utc_now()
    for project in config["projects"]:
        conn.execute(
            "INSERT INTO projects(id, name, director, coordinator, created_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
            "director = excluded.director, coordinator = excluded.coordinator",
            (project["id"], project["name"], project.get("director", "active"),
             project.get("coordinator", ""), now),
        )
        # The boss (human) is present in every project as the approval gate.
        _upsert_agent(conn, project["id"], human.get("name", "you"),
                      human.get("role", "老板"), human.get("color", "#2f3b4a"),
                      cost="cheap", is_human=1)
        for agent in project["agents"]:
            _upsert_agent(conn, project["id"], agent["name"],
                          agent.get("role", ""), agent.get("color", "#6d7480"),
                          cost=agent.get("cost", "cheap"), is_human=0)
        _seed_policies(conn, project["id"], project.get("policies", {}))
    conn.commit()


def _upsert_agent(conn, project_id, name, role, color, cost="cheap", is_human=0) -> None:
    conn.execute(
        """
        INSERT INTO agents(project_id, name, role, color, cost, is_human, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(project_id, name) DO UPDATE SET
            role = excluded.role, color = excluded.color,
            cost = excluded.cost, is_human = excluded.is_human
        """,
        (project_id, name, role, color, cost, is_human, utc_now()),
    )


def _seed_policies(conn, project_id, overrides: dict) -> None:
    """Seed the project's policy table from the conservative defaults, then apply
    any per-project overrides from config (config is the source of truth here)."""
    for action_class, meta in ACTION_META.items():
        level = overrides.get(action_class, meta["level"])
        if level not in LEVELS:
            level = meta["level"]
        conn.execute(
            "INSERT INTO policies(project_id, action_class, level) VALUES (?, ?, ?) "
            "ON CONFLICT(project_id, action_class) DO UPDATE SET level = excluded.level",
            (project_id, action_class, level),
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
        "SELECT id, name, director, coordinator FROM projects ORDER BY rowid")]


def project_meta(conn: sqlite3.Connection, project_id: str) -> dict:
    row = conn.execute(
        "SELECT id, name, director, coordinator FROM projects WHERE id = ?",
        (project_id,)).fetchone()
    return row_to_dict(row) if row else {"id": project_id, "name": project_id,
                                         "director": "active", "coordinator": ""}


def project_agents(conn: sqlite3.Connection, project_id: str) -> list[dict]:
    """Worker agents (with cost tier) for Director routing."""
    return [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM agents WHERE project_id = ? AND is_human = 0 ORDER BY name",
        (project_id,))]


# --------------------------------------------------------------------------- #
# Delegation policy (per-project scope)
# --------------------------------------------------------------------------- #

def list_policies(conn: sqlite3.Connection, project_id: str) -> list[dict]:
    stored = {r["action_class"]: r["level"]
              for r in conn.execute(
                  "SELECT action_class, level FROM policies WHERE project_id = ?", (project_id,))}
    out = []
    for action_class, meta in ACTION_META.items():
        out.append({
            "action_class": action_class,
            "label": meta["label"],
            "reason": meta["reason"],
            "level": stored.get(action_class, meta["level"]),
        })
    return out


def policy_level(conn: sqlite3.Connection, project_id: str, action_class: str) -> str:
    row = conn.execute(
        "SELECT level FROM policies WHERE project_id = ? AND action_class = ?",
        (project_id, action_class)).fetchone()
    if row:
        return row["level"]
    return ACTION_META.get(action_class, {}).get("level", "approve")


# --------------------------------------------------------------------------- #
# Goals & tasks (Director output)
# --------------------------------------------------------------------------- #

def create_goal(conn: sqlite3.Connection, project_id: str, text: str) -> int:
    cur = conn.execute(
        "INSERT INTO goals(project_id, text, created_at) VALUES (?, ?, ?)",
        (project_id, text, utc_now()))
    conn.commit()
    return int(cur.lastrowid)


def add_task(conn, project_id, goal_id, title, assignee, action_class,
             level, status, reason, commit=True) -> int:
    cur = conn.execute(
        """
        INSERT INTO tasks(project_id, goal_id, title, assignee, action_class,
                          level, status, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (project_id, goal_id, title, assignee, action_class, level, status, reason, utc_now()))
    if commit:
        conn.commit()
    return int(cur.lastrowid)


def coordinator_goal(conn, project_id: str) -> int:
    """A standing goal that holds tasks a human/coordinator assigns directly
    (used when the Director is dormant for the project)."""
    row = conn.execute(
        "SELECT id FROM goals WHERE project_id = ? AND text = ? ORDER BY id LIMIT 1",
        (project_id, "协调者指派")).fetchone()
    if row:
        return row["id"]
    return create_goal(conn, project_id, "协调者指派")


def assign_task(conn, project_id, title, assignee, action_class, by="") -> dict:
    """Coordinator assigns a single task. Runs through the SAME policy gating."""
    if action_class not in ACTION_META:
        raise ValueError(f"unknown action class '{action_class}'")
    ensure_agent(conn, project_id, assignee)
    goal_id = coordinator_goal(conn, project_id)
    level = policy_level(conn, project_id, action_class)
    status = {"auto": "auto", "notify": "notify", "approve": "awaiting"}[level]
    meta = ACTION_META[action_class]
    gate = meta["reason"] if level == meta["level"] else \
        f"本项目把「{meta['label']}」设为{LEVEL_LABELS[level]}"
    reason = f"{gate} · 由{by or '协调者'}指派"
    task_id = add_task(conn, project_id, goal_id, title, assignee, action_class,
                       level, status, reason, commit=False)
    if level in ("auto", "notify"):
        record_event(conn, project_id, assignee, "received", title, None, commit=False)
    if status in ("auto", "notify"):
        wb.enqueue_wake(
            conn, project_id, assignee, "task_assigned", "task", task_id, title,
            {"title": title, "action_class": action_class, "level": level, "by": by},
            commit=False,
        )
    conn.commit()
    return {"id": task_id, "title": title, "assignee": assignee,
            "action_class": action_class, "level": level, "status": status, "reason": reason}


def latest_goal(conn: sqlite3.Connection, project_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM goals WHERE project_id = ? ORDER BY id DESC LIMIT 1",
        (project_id,)).fetchone()
    return row_to_dict(row) if row else None


def list_tasks(conn, project_id, goal_id=None) -> list[dict]:
    query = "SELECT * FROM tasks WHERE project_id = ?"
    params: list = [project_id]
    if goal_id is not None:
        query += " AND goal_id = ?"
        params.append(goal_id)
    query += " ORDER BY id"
    return [row_to_dict(r) for r in conn.execute(query, params)]


def require_boss_decider(conn: sqlite3.Connection, project_id: str, decided_by: str) -> None:
    """Only the configured human (is_human=1) may approve or reject gates."""
    row = conn.execute(
        "SELECT is_human FROM agents WHERE project_id = ? AND name = ?",
        (project_id, decided_by),
    ).fetchone()
    if not row or not row["is_human"]:
        raise PermissionError(
            f"only the human boss may approve or reject (got '{decided_by}')"
        )


def decide_task(conn, task_id, status, decided_by="you") -> None:
    if status not in {"approved", "rejected"}:
        raise ValueError("status must be approved or rejected")
    row = conn.execute(
        "SELECT project_id, assignee, title FROM tasks WHERE id = ? AND status = 'awaiting'",
        (task_id,)).fetchone()
    if row is not None:
        require_boss_decider(conn, row["project_id"], decided_by)
    cur = conn.execute(
        "UPDATE tasks SET status = ?, decided_at = ? WHERE id = ? AND status = 'awaiting'",
        (status, utc_now(), task_id))
    if cur.rowcount == 0:
        conn.commit()
        raise ValueError(f"task {task_id} is not awaiting approval or does not exist")
    # Approving a gated task lets the assignee start on it -> visible on its lane.
    if row is not None and status == "approved":
        record_event(conn, row["project_id"], row["assignee"], "received",
                     row["title"], None, commit=False)
        wb.enqueue_wake(
            conn, row["project_id"], row["assignee"], "task_approved", "task", task_id,
            row["title"],
            {"title": row["title"]},
            commit=False,
        )
    conn.commit()


# --------------------------------------------------------------------------- #
# Results (结果验证卡:靠结果验收,不读代码)
# --------------------------------------------------------------------------- #

TEST_STATUSES = ("pass", "fail", "none")
RESULT_REVIEW_STATUSES = ("pending", "approved", "rejected")


def add_result(conn, task_id, verdict, test_status="none", test_detail="",
               preview="", diff="", verifier="", images=None,
               *, boss_decided: bool = False) -> int:
    """Agent submit → pending claim; effective pass/fail only after boss_decide_result."""
    if test_status not in TEST_STATUSES:
        raise ValueError(f"test status must be one of {TEST_STATUSES}")
    task = conn.execute(
        "SELECT project_id, assignee, title, status FROM tasks WHERE id = ?", (task_id,)
    ).fetchone()
    if task is None:
        raise ValueError(f"task {task_id} does not exist")
    claimed = test_status
    if boss_decided:
        review_status = "approved"
        effective = test_status
        decided_by = verifier or "you"
        decided_at = utc_now()
    else:
        review_status = "pending"
        effective = "none"
        decided_by = ""
        decided_at = None
    cur = conn.execute(
        """
        INSERT INTO results(project_id, task_id, verdict, test_status, test_detail,
                            preview, diff, verifier, images, created_at,
                            review_status, claimed_test_status, decided_by, decided_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (task["project_id"], task_id, verdict, effective, test_detail,
         preview, diff, verifier, json.dumps(images or []), utc_now(),
         review_status, claimed, decided_by, decided_at))
    result_id = int(cur.lastrowid)
    if boss_decided:
        _finish_task_after_result(conn, task, commit=False)
    conn.commit()
    return result_id


def _finish_task_after_result(conn, task, commit: bool = True) -> None:
    conn.execute(
        "UPDATE tasks SET status = 'done', decided_at = ? WHERE id = ?",
        (utc_now(), task["id"]),
    )
    record_event(
        conn, task["project_id"], task["assignee"], "done", task["title"],
        None, commit=False,
    )
    if commit:
        conn.commit()


def _resolve_bridge_task_id(
    conn: sqlite3.Connection, project_id: str, assignee: str, task_id: int | None
) -> int:
    if task_id is not None:
        row = conn.execute(
            "SELECT id FROM tasks WHERE id = ? AND project_id = ?", (task_id, project_id)
        ).fetchone()
        if row:
            return int(row["id"])
    open_task = wb.latest_open_task(conn, project_id, assignee)
    if open_task:
        return int(open_task["id"])
    return int(
        assign_task(
            conn, project_id, "闸门投递验收", assignee, "test", by="gate-bridge"
        )["id"]
    )


def ingest_agent_room_raw_output(conn: sqlite3.Connection, event: dict, project_id: str) -> dict:
    """Legacy agent-room webhook shape → gate-result ingest (idempotent on delivery_id)."""
    raw = str(event.get("raw_output", ""))
    delivery_id = int(event["delivery_id"])
    message_id = int(event["message_id"])
    worker = str(event.get("worker", "")).strip()
    summary = gb.summarize_raw_output(raw, {"id": message_id, "subject": event.get("subject", "")})
    namespaced_result_id = 9_000_000_000_000 + message_id * 100_000 + delivery_id
    payload = {
        "project_id": project_id,
        "gate_message_id": message_id,
        "gate_delivery_id": delivery_id,
        "gate_result_id": namespaced_result_id,
        "worker_agent": worker,
        "target": summary["target"],
        "plain_language": summary["plain_language"],
        "worker_reported_status": summary["worker_reported_status"],
        "preview": summary["preview"],
        "raw_output": raw[:20000],
    }
    return ingest_bridge_gate_result(conn, payload)


def ingest_bridge_gate_result(conn: sqlite3.Connection, payload: dict) -> dict:
    """Idempotent ingest from agent-room raw-output / bridge webhook (MERGE_PLAN §2.3)."""
    project_id = str(payload.get("project_id") or default_project_id(load_config())).strip()
    if not project_id:
        raise ValueError("project_id is required")
    gate_result_id = int(payload["gate_result_id"])
    gate_message_id = int(payload.get("gate_message_id") or 0)
    gate_delivery_id = int(payload.get("gate_delivery_id") or 0)
    assignee = gb.group_assignee(
        str(payload.get("worker_agent", "")).strip(),
        str(payload.get("assignee", "")).strip() or None,
    )
    existing = conn.execute(
        """
        SELECT id FROM results
        WHERE project_id = ?
          AND gate_message_id = ?
          AND gate_delivery_id = ?
          AND gate_result_id = ?
          AND verifier = ?
        """,
        (project_id, gate_message_id, gate_delivery_id, gate_result_id, assignee),
    ).fetchone()
    if existing:
        conn.commit()
        return {"id": int(existing["id"]), "created": False, "project_id": project_id}

    ensure_agent(conn, project_id, assignee)
    task_id = _resolve_bridge_task_id(
        conn, project_id, assignee, payload.get("task_id")
    )
    claimed = gb.normalize_claimed_status(str(payload.get("worker_reported_status", "")))
    verdict = str(payload.get("plain_language", "")).strip()
    preview = str(payload.get("preview", "")).strip()
    diff = str(payload.get("raw_output", ""))[:8000]
    gate_target = str(payload.get("target", "")).strip()
    now = utc_now()
    cur = conn.execute(
        """
        INSERT INTO results(
            project_id, task_id, verdict, test_status, test_detail,
            preview, diff, verifier, images, created_at,
            review_status, claimed_test_status, decided_by, decided_at,
            gate_message_id, gate_delivery_id, gate_result_id, gate_target,
            is_human_decision
        ) VALUES (?, ?, ?, 'none', '', ?, ?, ?, '[]', ?,
                  'pending', ?, '', NULL, ?, ?, ?, ?, 0)
        """,
        (
            project_id,
            task_id,
            verdict,
            preview,
            diff,
            assignee,
            now,
            claimed,
            payload.get("gate_message_id"),
            payload.get("gate_delivery_id"),
            gate_result_id,
            gate_target,
        ),
    )
    conn.commit()
    return {"id": int(cur.lastrowid), "created": True, "project_id": project_id}


def list_boss_state(conn: sqlite3.Connection, project_id: str) -> dict:
    """Boss UI: agent-room gate + local strategy tasks + local results (no local hard-gate messages)."""
    gate_error = None
    gate_pending: list[dict] = []
    gate_approved: list[dict] = []
    gate_rejected: list[dict] = []
    gate_delivery_counts: dict = {}
    try:
        raw = gb.fetch_state()
        gate_pending = raw.get("pending") or []
        gate_approved = raw.get("approved") or []
        gate_rejected = raw.get("rejected") or []
        gate_delivery_counts = raw.get("delivery_counts") or {}
    except RuntimeError as exc:
        gate_error = str(exc)

    all_tasks = list_tasks(conn, project_id)
    awaiting_tasks = [t for t in all_tasks if t["status"] == "awaiting"]
    results = list_results(conn, project_id)
    return {
        "project_id": project_id,
        "gate_pending": gate_pending,
        "gate_approved": gate_approved,
        "gate_rejected": gate_rejected,
        "gate_delivery_counts": gate_delivery_counts,
        "gate_error": gate_error,
        "gate_url": gb.GATE_URL,
        "awaiting_tasks": awaiting_tasks,
        "results": results,
    }


def decide_result(conn, result_id, status, decided_by="you",
                  effective_test_status: str | None = None,
                  decision_note: str = "") -> dict:
    if status not in {"approved", "rejected"}:
        raise ValueError("status must be approved or rejected")
    row = conn.execute(
        """
        SELECT r.*, t.assignee, t.title AS task_title, t.status AS task_status
        FROM results r JOIN tasks t ON t.id = r.task_id
        WHERE r.id = ?
        """,
        (result_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"result {result_id} does not exist")
    if row["review_status"] != "pending":
        raise ValueError(f"result {result_id} is not pending (got {row['review_status']})")
    require_boss_decider(conn, row["project_id"], decided_by)
    now = utc_now()
    decision_note = str(decision_note or "").strip()
    if status == "approved":
        eff = effective_test_status or row["claimed_test_status"] or "none"
        if eff not in TEST_STATUSES:
            raise ValueError(f"effective test status must be one of {TEST_STATUSES}")
        conn.execute(
            """
            UPDATE results SET review_status = 'approved', test_status = ?,
                   decided_by = ?, decided_at = ?, is_human_decision = 1,
                   decision_note = ?
            WHERE id = ?
            """,
            (eff, decided_by, now, decision_note, result_id),
        )
        task = {
            "id": row["task_id"],
            "project_id": row["project_id"],
            "assignee": row["assignee"],
            "title": row["task_title"],
        }
        _finish_task_after_result(conn, task, commit=False)
        if row["gate_result_id"]:
            try:
                gb.mirror_result_verdict(int(row["gate_result_id"]), eff, decided_by)
            except RuntimeError:
                pass
    else:
        conn.execute(
            """
            UPDATE results SET review_status = 'rejected', test_status = 'fail',
                   decided_by = ?, decided_at = ?, is_human_decision = 1,
                   decision_note = ?
            WHERE id = ?
            """,
            (decided_by, now, decision_note, result_id),
        )
        if row["gate_result_id"]:
            try:
                gb.mirror_result_verdict(int(row["gate_result_id"]), "fail", decided_by)
            except RuntimeError:
                pass
        wb.enqueue_wake(
            conn, row["project_id"], row["assignee"], "result_rejected", "result", result_id,
            row["task_title"] or f"task #{row['task_id']}",
            {"task_id": row["task_id"], "verdict": row["verdict"], "comment": decision_note},
            commit=False,
        )
        pm_body = "\n".join(
            [
                f"老板退回了结果卡 #{result_id}，请你组织修改并重新提交最终结果。",
                "",
                f"原任务: {row['task_title']}",
                f"原执行角色: {row['assignee']}",
                f"结果摘要: {row['verdict']}",
                f"预览/成品: {row['preview']}",
                "",
                "老板评论:",
                decision_note or "未填写具体评论，请根据结果卡内容重新检查并修正。",
            ]
        )
        pm_message_id = None
        try:
            out = gb.send_pending_message(
                "you",
                "claude-pm",
                pm_body,
                subject=f"返工: {row['task_title']}",
                kind="task",
            )
            pm_message_id = int(out.get("id") or out.get("message_id") or 0) or None
            if pm_message_id:
                gb.approve_message(pm_message_id)
        except RuntimeError:
            pm_message_id = None
    conn.commit()
    return {"pm_message_id": pm_message_id if status == "rejected" else None}


def list_results(conn, project_id, limit=50) -> list[dict]:
    """Latest result per task, with the task's title/assignee/level for the card."""
    rows = conn.execute(
        """
        SELECT r.*,
               COALESCE(NULLIF(r.gate_target, ''), t.title) AS task_title,
               t.assignee AS assignee,
               t.action_class AS action_class, t.level AS level, t.goal_id AS goal_id
        FROM results r
        JOIN tasks t ON t.id = r.task_id
        WHERE r.project_id = ?
          AND r.id IN (SELECT MAX(id) FROM results GROUP BY task_id)
        ORDER BY r.id DESC LIMIT ?
        """, (project_id, limit))
    return [row_to_dict(r) for r in rows]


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

    meta = project_meta(conn, project_id)
    all_tasks = list_tasks(conn, project_id)
    goal = latest_goal(conn, project_id)
    if meta["director"] == "dormant":
        # Coordinator-driven: show all open tasks, not just the latest goal's.
        plan = [t for t in all_tasks if t["status"] != "done"]
    else:
        plan = [t for t in all_tasks if goal and t["goal_id"] == goal["id"]]
    awaiting_tasks = [t for t in all_tasks if t["status"] == "awaiting"]
    results = list_results(conn, project_id)

    for row in pending + approved + rejected + results:
        try:
            row["images"] = json.loads(row.get("images") or "[]")
        except (ValueError, TypeError):
            row["images"] = []

    return {
        "project_id": project_id,
        "project": meta,
        "agents": agents,
        "pending": pending,
        "approved": approved,
        "rejected": rejected,
        "counts": {key: counts.get(key) or 0 for key in counts},
        "agent": agent,
        "goal": goal,
        "plan": plan,
        "awaiting_tasks": awaiting_tasks,
        "policies": list_policies(conn, project_id),
        "results": results,
    }


def add_message(conn, project_id, sender, target, body,
                kind="note", subject="", context="", status="pending", images=None) -> int:
    created = utc_now()
    thread_id = f"{sender}-{target}-{created[:10]}"
    ensure_agent(conn, project_id, sender)
    if target != "all":
        ensure_agent(conn, project_id, target)
    cursor = conn.execute(
        """
        INSERT INTO messages(
            project_id, thread_id, sender, target, kind, status, subject, body, context, created_at, images
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (project_id, thread_id, sender, target, kind, status, subject, body, context,
         created, json.dumps(images or [])),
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
    if row is not None:
        require_boss_decider(conn, row["project_id"], decided_by)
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
    docs_root: Path = wb.default_docs_root()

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
            self.send_file(WEB_DIR / "index.html", "text/html; charset=utf-8")
            return
        if parsed.path == "/styles.css":
            self.send_file(WEB_DIR / "styles.css", "text/css; charset=utf-8")
            return
        if parsed.path == "/app.js":
            self.send_file(WEB_DIR / "app.js", "application/javascript; charset=utf-8")
            return
        if parsed.path.startswith("/artifacts/"):
            base = artifacts_dir(self.db_path)
            fname = Path(parsed.path[len("/artifacts/"):]).name  # basename only
            fpath = base / fname
            if fname and fpath.is_file() and fpath.parent == base:
                data = fpath.read_bytes()
                ctype = IMAGE_MIME.get(fpath.suffix.lower(), "application/octet-stream")
                self.send_response(200)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_json({"error": "not found"}, status=404)
            return
        if parsed.path.startswith("/sites/think/"):
            rel = unquote(parsed.path[len("/sites/think/"):])
            try:
                fpath = (THINK_SITE_ROOT / rel).resolve()
                fpath.relative_to(THINK_SITE_ROOT.resolve())
            except ValueError:
                self.send_json({"error": "not found"}, status=404)
                return
            if fpath.is_file():
                ctype = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
                self.send_file(fpath, ctype)
            else:
                self.send_json({"error": "not found"}, status=404)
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
        if parsed.path == "/api/boss/state":
            query = parse_qs(parsed.query)
            project = self._resolve_project(query.get("project", [None])[0])
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                self.send_json(list_boss_state(conn, project))
            return
        if parsed.path == "/api/gate/state":
            try:
                query = parse_qs(parsed.query)
                agent = query.get("agent", [None])[0]
                self.send_json(gb.fetch_state(agent=agent))
            except RuntimeError as exc:
                self.send_json({"error": str(exc)}, status=503)
            return
        if parsed.path == "/api/docs":
            query = parse_qs(parsed.query)
            limit = int(query.get("limit", ["100"])[0])
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                docs = wb.list_docs(self.docs_root, conn, limit=limit)
            self.send_json({"docs_root": str(self.docs_root), "docs": docs})
            return
        if parsed.path == "/api/docs/read":
            query = parse_qs(parsed.query)
            rel = unquote(query.get("path", [""])[0])
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                self.send_json(wb.read_doc(self.docs_root, rel))
            return
        if parsed.path == "/api/discussions":
            query = parse_qs(parsed.query)
            project = self._resolve_project(query.get("project", [None])[0])
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                self.send_json({
                    "project": project,
                    "discussions": wb.list_discussions(conn, project),
                })
            return
        if parsed.path == "/api/role-items":
            query = parse_qs(parsed.query)
            project = self._resolve_project(query.get("project", [None])[0])
            role = query.get("role", [""])[0]
            unread = query.get("unread_only", ["true"])[0].lower() in {"1", "true", "yes"}
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                self.send_json(wb.list_role_items(conn, project, role, unread_only=unread))
            return
        parts = parsed.path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "agents"] and parts[3] == "wake":
            query = parse_qs(parsed.query)
            project = self._resolve_project(query.get("project", [None])[0])
            agent = parts[2]
            block = int(query.get("block", ["60"])[0])
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                job = wb.wait_wake(conn, project, agent, block)
            self.send_json({"ok": True, "job": job})
            return
        if len(parts) == 3 and parts[:2] == ["api", "discussions"]:
            discussion_id = int(parts[2])
            with connect(self.db_path) as conn:
                init_db(conn, self.config)
                self.send_json(wb.get_discussion(conn, discussion_id))
            return
        self.send_json({"error": "not found"}, status=404)

    def send_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self.send_json({"error": "not found"}, status=404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
                    images = save_uploaded(self.db_path, payload.get("images"))
                    message_id = add_message(
                        conn, project,
                        sender=str(payload.get("sender", "unknown")).strip() or "unknown",
                        target=str(payload.get("target", "all")).strip() or "all",
                        kind=str(payload.get("kind", "note")).strip() or "note",
                        subject=str(payload.get("subject", "")).strip(),
                        body=body,
                        context=str(payload.get("context", "")).strip(),
                        status=status,
                        images=images,
                    )
                    self.send_json({"id": message_id, "project_id": project})
                    return

                if parsed.path == "/api/director/plan":
                    from core import director
                    payload = self.read_json()
                    project = self._resolve_project(payload.get("project"))
                    result = director.plan(conn, project, str(payload.get("goal", "")))
                    self.send_json(result)
                    return

                if parsed.path == "/api/tasks":
                    payload = self.read_json()
                    project = self._resolve_project(payload.get("project"))
                    task = assign_task(
                        conn, project,
                        title=str(payload.get("title", "")).strip(),
                        assignee=str(payload.get("assignee", "")).strip(),
                        action_class=str(payload.get("action_class", "")).strip(),
                        by=str(payload.get("by", "")).strip(),
                    )
                    self.send_json(task)
                    return

                if parsed.path == "/api/traces":
                    payload = self.read_json()
                    project = self._resolve_project(payload.get("project"))
                    trace_id = wb.report_trace(
                        conn, project,
                        role=str(payload.get("role", "")).strip(),
                        title=str(payload.get("title", "")).strip(),
                        body=str(payload.get("body", "")),
                        status=str(payload.get("status", "note")),
                        source=str(payload.get("source", "http")),
                        links=payload.get("links") or [],
                        task_id=payload.get("task_id"),
                    )
                    self.send_json({"ok": True, "trace_id": trace_id})
                    return

                if parsed.path == "/api/reads":
                    payload = self.read_json()
                    project = self._resolve_project(payload.get("project"))
                    wb.mark_read(
                        conn, project,
                        role=str(payload.get("role", "")).strip(),
                        item_type=str(payload.get("item_type", "")).strip(),
                        item_id=int(payload["item_id"]),
                    )
                    self.send_json({"ok": True})
                    return

                if parsed.path == "/api/docs":
                    payload = self.read_json()
                    out = wb.write_doc(
                        self.docs_root, conn,
                        rel=str(payload.get("path", "")).strip(),
                        content=str(payload.get("content", "")),
                        mode=str(payload.get("mode", "overwrite")),
                        label=str(payload.get("label", "")),
                        owner=str(payload.get("owner", "")),
                    )
                    self.send_json(out)
                    return
                if parsed.path == "/api/docs/upload":
                    payload = self.read_json()
                    out = wb.upload_docs(
                        self.docs_root,
                        conn,
                        files=payload.get("files") or [],
                        label=str(payload.get("label", "同步中")).strip() or "同步中",
                        owner=str(payload.get("owner", "老板")).strip() or "老板",
                    )
                    self.send_json(out)
                    return

                if parsed.path == "/api/discussions":
                    payload = self.read_json()
                    project = self._resolve_project(payload.get("project"))
                    did = wb.start_discussion(
                        conn, project,
                        title=str(payload.get("title", "")).strip(),
                        owner=str(payload.get("owner", "you")),
                        initial_note=str(payload.get("initial_note", "")),
                    )
                    self.send_json({"ok": True, "discussion_id": did, "project": project})
                    return

                if parsed.path == "/api/decision/plan":
                    payload = self.read_json()
                    messages = payload.get("messages") or []
                    if not isinstance(messages, list):
                        self.send_json({"error": "messages must be a list"}, status=400)
                        return
                    out = build_decision_plan(self.config, messages)
                    self.send_json({"ok": True, "plan": out})
                    return

                if parsed.path == "/api/decision/reply":
                    payload = self.read_json()
                    messages = payload.get("messages") or []
                    if not isinstance(messages, list):
                        self.send_json({"error": "messages must be a list"}, status=400)
                        return
                    reply = reply_decision_meeting(self.config, messages)
                    self.send_json({"ok": True, "reply": reply})
                    return

                if parsed.path == "/api/decision/challenge":
                    payload = self.read_json()
                    plan = payload.get("plan") or {}
                    if not isinstance(plan, dict):
                        self.send_json({"error": "plan must be an object"}, status=400)
                        return
                    out = challenge_decision_plan(self.config, plan)
                    self.send_json({"ok": True, "challenge": out})
                    return

                parts = parsed.path.strip("/").split("/")
                if len(parts) == 3 and parts[:2] == ["api", "docs"] and parts[2] == "delete":
                    payload = self.read_json()
                    out = wb.delete_doc(self.docs_root, conn, str(payload.get("path", "")).strip())
                    self.send_json(out)
                    return

                parts = parsed.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "discussions"]:
                    discussion_id = int(parts[2])
                    action = parts[3]
                    payload = self.read_json()
                    if action == "turns":
                        turn_id = wb.add_discussion_turn(
                            conn, discussion_id,
                            speaker=str(payload.get("speaker", "")).strip(),
                            body=str(payload.get("body", "")).strip(),
                            role_name=str(payload.get("role", "")),
                        )
                        self.send_json({"ok": True, "turn_id": turn_id})
                        return
                    if action == "finalize":
                        out = wb.finalize_discussion(
                            conn, self.docs_root, discussion_id,
                            conclusion=str(payload.get("conclusion", "")).strip(),
                            doc_path=str(payload.get("doc_path", "")).strip(),
                            append_to_doc=bool(payload.get("append_to_doc")),
                        )
                        self.send_json(out)
                        return

                parts = parsed.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "results"]:
                    result_id = int(parts[2])
                    action = parts[3]
                    if action in {"approve", "reject"}:
                        payload = self.read_json()
                        out = decide_result(
                            conn, result_id,
                            "approved" if action == "approve" else "rejected",
                            decided_by=str(payload.get("decided_by", "you")),
                            effective_test_status=payload.get("effective_test_status"),
                            decision_note=str(payload.get("comment", "")).strip(),
                        )
                        self.send_json({"ok": True, **out})
                        return
                if len(parts) == 4 and parts[:2] == ["api", "tasks"]:
                    task_id = int(parts[2])
                    action = parts[3]
                    if action in {"approve", "reject"}:
                        decide_task(conn, task_id,
                                    "approved" if action == "approve" else "rejected",
                                    decided_by="you")
                        self.send_json({"ok": True})
                        return
                    if action == "result":
                        payload = self.read_json()
                        images = save_uploaded(self.db_path, payload.get("images"))
                        result_id = add_result(
                            conn, task_id,
                            verdict=str(payload.get("verdict", "")).strip(),
                            test_status=str(payload.get("test_status", "none")),
                            test_detail=str(payload.get("test_detail", "")),
                            preview=str(payload.get("preview", "")),
                            diff=str(payload.get("diff", "")),
                            verifier=str(payload.get("verifier", "")),
                            images=images,
                        )
                        self.send_json({"id": result_id})
                        return
                if parsed.path == "/api/gate/messages":
                    payload = self.read_json()
                    target = str(payload.get("target", "")).strip()
                    body = str(payload.get("body", "")).strip()
                    raw_paths = payload.get("file_paths") or []
                    if isinstance(raw_paths, str):
                        raw_paths = raw_paths.splitlines()
                    file_paths = [str(path).strip() for path in raw_paths if str(path).strip()]
                    uploaded_files = payload.get("uploaded_files") or []
                    if not target:
                        self.send_json({"error": "target is required"}, status=400)
                        return
                    if not body:
                        self.send_json({"error": "body is required"}, status=400)
                        return
                    try:
                        body = append_local_files_to_body(body, file_paths)
                        body = append_uploaded_files_to_body(body, uploaded_files)
                    except ValueError as exc:
                        self.send_json({"error": str(exc)}, status=400)
                        return
                    try:
                        out = gb.send_pending_message(
                            str(payload.get("sender", "you")),
                            target,
                            body,
                            subject=str(payload.get("subject", "")),
                            kind=str(payload.get("kind", "task")),
                        )
                    except RuntimeError as exc:
                        self.send_json({"error": str(exc)}, status=503)
                        return
                    self.send_json({"ok": True, **out})
                    return
                if parsed.path == "/api/bridge/gate-result":
                    payload = self.read_json()
                    if (
                        "raw_output" in payload
                        and "delivery_id" in payload
                        and "gate_result_id" not in payload
                    ):
                        project = self._resolve_project(payload.get("project_id"))
                        out = ingest_agent_room_raw_output(conn, payload, project)
                    else:
                        out = ingest_bridge_gate_result(conn, payload)
                    self.send_json({"ok": True, **out})
                    return
                if parsed.path == "/api/agent-room/raw-output":
                    payload = self.read_json()
                    project = self._resolve_project(payload.get("project_id"))
                    out = ingest_agent_room_raw_output(conn, payload, project)
                    self.send_json({"ok": True, **out})
                    return
                if len(parts) == 5 and parts[:3] == ["api", "gate", "messages"]:
                    message_id = int(parts[3])
                    action = parts[4]
                    if action in {"approve", "reject"}:
                        if action == "approve":
                            gb.approve_message(message_id)
                        else:
                            gb.reject_message(message_id)
                        self.send_json({"ok": True, "proxied": True, "gate_message_id": message_id})
                        return
                if len(parts) == 4 and parts[:2] == ["api", "messages"]:
                    message_id = int(parts[2])
                    action = parts[3]
                    if action in {"approve", "reject"}:
                        self.send_json(
                            {
                                "error": (
                                    "hard gate messages live in agent-room; "
                                    "use POST /api/gate/messages/{id}/approve|reject"
                                ),
                            },
                            status=410,
                        )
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
    BoardHandler.docs_root = wb.default_docs_root(config)
    host = config["room"]["host"]
    port = int(config["room"]["port"])
    server = ThreadingHTTPServer((host, port), BoardHandler)
    print(f"Think 工作台 · {config['room']['name']} at http://{host}:{port}")
    print(f"Database: {db_path}")
    print(f"Projects: {', '.join(project_ids(config))}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down")
    finally:
        server.server_close()
