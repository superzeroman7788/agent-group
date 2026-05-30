#!/usr/bin/env python3
"""
Director(总指挥)· 最小离线规则版

接到一个高层目标 → 拆成若干任务 → 按 agent 的角色/成本分派 → 查委托策略给每个
任务定档(自主 / 事后通知 / 事前批准)。命中"事前批准"的进待批队列等老板批。

这是确定性的规则版,零依赖、不需 API key,本片真正要验的是"策略引擎 gating"。
接口刻意做成可替换:之后把 decompose()/assign() 换成真 LLM 即可,其余不动。
"""

from __future__ import annotations

from core import room


# 任何目标都会先套这三步基础任务
BASE_SUBTASKS = [
    {"title": "出方案与设计", "action": "design",    "roles": ["设计", "产品", "前端"], "complex": "low"},
    {"title": "实现功能",     "action": "implement", "roles": ["后端", "工程", "实现", "前端"], "complex": "high"},
    {"title": "写测试并验证结果", "action": "test",  "roles": ["测试", "质量", "后端"], "complex": "low"},
]

# 目标里出现这些关键词,追加对应的(通常更高风险的)任务。
# 注意:结构性/契约性改动单列,不和"普通写代码"混在一起 —— 普通代码自动,
# 结构性改动才走事前批准(它们是别的成员依赖的约定,坏改动代价远超回滚)。
CONDITIONAL_SUBTASKS = [
    (["架构", "重写", "推倒重来", "换框架", "重新设计系统"],
     {"title": "调整架构", "action": "change_architecture", "roles": ["后端", "工程", "架构"], "complex": "high"}),
    (["schema", "数据库", "表结构", "字段", "建表", "改表", "数据模型"],
     {"title": "改数据库 schema", "action": "change_schema", "roles": ["后端", "工程"], "complex": "high"}),
    (["契约", "接口约定", "锁定", "决策", "协议", "接口规格"],
     {"title": "修改接口 / 契约约定", "action": "change_contract", "roles": ["后端", "工程"], "complex": "high"}),
    (["部署", "上线", "发布"],
     {"title": "部署上线", "action": "deploy", "roles": ["运维", "后端", "工程"], "complex": "high"}),
    (["对外", "公告", "邮件", "客户", "通知用户", "发给用户"],
     {"title": "对外发布消息", "action": "external_message", "roles": ["运营", "设计", "前端"], "complex": "low"}),
    (["删除", "迁移", "清理", "下线数据"],
     {"title": "数据迁移 / 删除", "action": "delete_data", "roles": ["后端", "工程"], "complex": "high"}),
]


def decompose(goal_text: str) -> list[dict]:
    tasks = [dict(t) for t in BASE_SUBTASKS]
    for keywords, subtask in CONDITIONAL_SUBTASKS:
        if any(kw in goal_text for kw in keywords):
            tasks.append(dict(subtask))
    return tasks


def _match_score(agent: dict, role_keywords: list[str]) -> int:
    blob = f"{agent['name']} {agent.get('role', '')}"
    return sum(1 for kw in role_keywords if kw in blob)


def assign(subtask: dict, agents: list[dict], load: dict) -> tuple[str, str]:
    """Pick an agent by role match, then cost vs complexity, then least-loaded.
    Returns (assignee_name, plain-language assignment reason)."""
    if not agents:
        return "未分派", "项目里还没有成员"

    scored = sorted(agents, key=lambda a: _match_score(a, subtask["roles"]), reverse=True)
    top = _match_score(scored[0], subtask["roles"])
    candidates = [a for a in scored if _match_score(a, subtask["roles"]) == top] if top > 0 else list(agents)

    # 简单任务倾向便宜的 agent;复杂任务倾向更强(贵)的 agent。
    want_cheap = subtask["complex"] == "low"
    def cost_key(a):
        is_cheap = a.get("cost", "cheap") == "cheap"
        prefer = 0 if (is_cheap == want_cheap) else 1
        return (prefer, load.get(a["name"], 0), a["name"])
    chosen = sorted(candidates, key=cost_key)[0]
    load[chosen["name"]] = load.get(chosen["name"], 0) + 1

    if top > 0:
        why = f"角色对口"
    else:
        why = "无对口角色,按空闲分派"
    cost_note = "便宜档" if chosen.get("cost", "cheap") == "cheap" else "高配档"
    reason = f"派给「{chosen['name']}」:{why}({cost_note})"
    return chosen["name"], reason


def plan(conn, project_id: str, goal_text: str) -> dict:
    """目标 → 拆解 + 分派 + gating。写入 goals/tasks,返回大白话简表。"""
    goal_text = (goal_text or "").strip()
    if not goal_text:
        raise ValueError("goal is required")

    agents = room.project_agents(conn, project_id)
    goal_id = room.create_goal(conn, project_id, goal_text)
    subtasks = decompose(goal_text)

    load: dict = {}
    results = []
    summary = {"auto": 0, "notify": 0, "approve": 0}
    for sub in subtasks:
        assignee, assign_reason = assign(sub, agents, load)
        level = room.policy_level(conn, project_id, sub["action"])
        status = {"auto": "auto", "notify": "notify", "approve": "awaiting"}[level]
        meta = room.ACTION_META.get(sub["action"], {})
        if level == meta.get("level"):
            gate_reason = meta.get("reason", "")
        else:
            gate_reason = f"本项目把「{meta.get('label', sub['action'])}」设为{room.LEVEL_LABELS[level]}"
        reason = f"{gate_reason} · {assign_reason}"
        task_id = room.add_task(conn, project_id, goal_id, sub["title"], assignee,
                                sub["action"], level, status, reason, commit=False)
        # 自主 / 事后通知 的任务,assignee 立刻开始 —— 泳道上看得见。
        if level in ("auto", "notify"):
            room.record_event(conn, project_id, assignee, "received", sub["title"], None, commit=False)
        summary[level] += 1
        results.append({
            "id": task_id, "title": sub["title"], "assignee": assignee,
            "action_class": sub["action"], "level": level, "status": status, "reason": reason,
        })
    conn.commit()

    return {
        "goal_id": goal_id,
        "goal": goal_text,
        "tasks": results,
        "summary": summary,
    }
