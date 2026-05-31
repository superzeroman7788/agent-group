#!/usr/bin/env python3
"""
指挥看板 CLI — the agent-facing + operator-facing entry point (project-aware).

  python3 cli.py serve
  python3 cli.py projects
  python3 cli.py --project think-act send --from 前端 --to 后端 --kind question --body "..."
  python3 cli.py --project think-act status 前端 --task "做界面"
  python3 cli.py --project think-act event 前端 done --summary "做完了,自测通过"
  python3 cli.py approve 1
  python3 cli.py reject 1
  python3 cli.py --project think-act inbox --agent 后端
  python3 cli.py --project think-act pending

Projects / agents (names/roles/colors) are defined in config/room.json.
If --project is omitted, the first project in the config is used.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import room  # noqa: E402
from core import director  # noqa: E402


def _conn(args: argparse.Namespace):
    config = room.load_config(Path(args.config))
    conn = room.connect(Path(args.db))
    room.init_db(conn, config)
    return conn, config


def _resolve_project(config: dict, given: str | None) -> str:
    ids = room.project_ids(config)
    if given is None:
        return room.default_project_id(config)
    if given not in ids:
        raise SystemExit(f"未知项目 '{given}'。可用项目:{', '.join(ids)}")
    return given


def cmd_serve(args: argparse.Namespace) -> None:
    config = room.load_config(Path(args.config))
    room.serve(Path(args.db), config)


def cmd_projects(args: argparse.Namespace) -> None:
    conn, _ = _conn(args)
    for project in room.list_projects(conn):
        print(f"{project['id']}\t{project['name']}")


def cmd_send(args: argparse.Namespace) -> None:
    body = sys.stdin.read() if args.body == "-" else args.body
    conn, config = _conn(args)
    project = _resolve_project(config, args.project)
    images = [room.save_artifact_path(args.db, p) for p in (args.image or [])]
    message_id = room.add_message(
        conn, project, sender=args.sender, target=args.target, kind=args.kind,
        subject=args.subject, body=body, context=args.context, status="pending",
        images=images,
    )
    extra = f"(附 {len(images)} 张图)" if images else ""
    print(f"[{project}] 已排入待批 #{message_id} {extra}")


def cmd_status(args: argparse.Namespace) -> None:
    conn, config = _conn(args)
    project = _resolve_project(config, args.project)
    room.update_status(conn, project, args.name, current_task=args.task)
    print(f"[{project}] 已更新 {args.name} 的当前任务")


def cmd_event(args: argparse.Namespace) -> None:
    conn, config = _conn(args)
    project = _resolve_project(config, args.project)
    room.record_event(conn, project, args.name, args.type, summary=args.summary)
    print(f"[{project}] 已为 {args.name} 记录事件 '{args.type}'")


def cmd_decide(args: argparse.Namespace) -> None:
    conn, _ = _conn(args)
    room.decide_message(conn, args.id, args.status, decision_note=args.note)
    label = "批准" if args.status == "approved" else "拒绝"
    print(f"已{label}消息 #{args.id}")


def cmd_inbox(args: argparse.Namespace) -> None:
    conn, config = _conn(args)
    project = _resolve_project(config, args.project)
    state = room.list_state(conn, project, agent=args.agent)
    print(json.dumps(state["approved"], ensure_ascii=False, indent=2))


def cmd_pending(args: argparse.Namespace) -> None:
    conn, config = _conn(args)
    project = _resolve_project(config, args.project)
    state = room.list_state(conn, project)
    print(json.dumps(state["pending"], ensure_ascii=False, indent=2))


def cmd_director_plan(args: argparse.Namespace) -> None:
    conn, config = _conn(args)
    project = _resolve_project(config, args.project)
    result = director.plan(conn, project, args.goal)
    print(f"[{project}] 目标:{result['goal']}")
    print(f"拆出 {len(result['tasks'])} 个任务:")
    for t in result["tasks"]:
        print(f"  #{t['id']} 「{t['title']}」→ {t['assignee']}  "
              f"[{room.LEVEL_LABELS[t['level']]}]  {t['reason']}")
    s = result["summary"]
    print(f"简表:自主 {s['auto']} · 事后通知 {s['notify']} · 等你批准 {s['approve']}")


def cmd_policy_list(args: argparse.Namespace) -> None:
    conn, config = _conn(args)
    project = _resolve_project(config, args.project)
    print(f"[{project}] 委托策略表:")
    for p in room.list_policies(conn, project):
        print(f"  {p['label']:<14} → {room.LEVEL_LABELS[p['level']]:<6} ({p['reason']})")


def cmd_result(args: argparse.Namespace) -> None:
    body_diff = sys.stdin.read() if args.diff == "-" else args.diff
    conn, _ = _conn(args)
    images = [room.save_artifact_path(args.db, p) for p in (args.image or [])]
    result_id = room.add_result(
        conn, args.id, verdict=args.verdict, test_status=args.test_status,
        test_detail=args.test_detail, preview=args.preview, diff=body_diff,
        verifier=args.verifier, images=images)
    extra = f"(附 {len(images)} 张图)" if images else ""
    print(f"已提交任务 #{args.id} 的结果验证卡(#{result_id}){extra},待老板在结果验收 Tab 裁决")


def cmd_task(args: argparse.Namespace) -> None:
    conn, config = _conn(args)
    project = _resolve_project(config, args.project)
    if args.task_action == "list":
        print(json.dumps(room.list_tasks(conn, project), ensure_ascii=False, indent=2))
    elif args.task_action == "add":
        if not (args.title and args.to and args.action):
            raise SystemExit("task add 需要 --title、--to、--action")
        t = room.assign_task(conn, project, args.title, args.to, args.action, by=args.by)
        print(f"[{project}] 已派活 #{t['id']}「{t['title']}」→ {t['assignee']} "
              f"[{room.LEVEL_LABELS[t['level']]}]")
    else:
        room.decide_task(conn, args.id, "approved" if args.task_action == "approve" else "rejected")
        label = "批准" if args.task_action == "approve" else "拒绝"
        print(f"已{label}任务 #{args.id}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="指挥看板:人工把关的多智能体中转 + 看板(项目感知)")
    parser.add_argument("--db", default=str(room.DEFAULT_DB), help="SQLite database path")
    parser.add_argument("--config", default=str(room.CONFIG_PATH), help="room config path")
    parser.add_argument("--project", default=None, help="项目 id(省略则用配置里的第一个项目)")
    sub = parser.add_subparsers(required=True)

    serve = sub.add_parser("serve", help="Run the board (web console)")
    serve.set_defaults(func=cmd_serve)

    projects = sub.add_parser("projects", help="List configured projects")
    projects.set_defaults(func=cmd_projects)

    send = sub.add_parser("send", help="Queue a message for human approval")
    send.add_argument("--from", dest="sender", required=True)
    send.add_argument("--to", dest="target", default="all")
    send.add_argument("--kind", default="note", choices=["note", "question", "action", "urgent"])
    send.add_argument("--subject", default="")
    send.add_argument("--context", default="")
    send.add_argument("--body", required=True, help="Use '-' to read from stdin")
    send.add_argument("--image", action="append", default=[], help="附图路径,可多次(截图等)")
    send.set_defaults(func=cmd_send)

    status = sub.add_parser("status", help="Report an agent's current task (self-reported)")
    status.add_argument("name")
    status.add_argument("--task", dest="task", default=None, help="current task")
    status.set_defaults(func=cmd_status)

    event = sub.add_parser(
        "event",
        help="Record a meaningful event on an agent's swimlane. Agents self-report "
             "'done' / 'blocked'; 'sent' / 'received' / 'awaiting' are usually automatic.",
    )
    event.add_argument("name")
    event.add_argument("type", choices=list(room.EVENT_TYPES))
    event.add_argument("--summary", default="", help="short description shown on the lane")
    event.set_defaults(func=cmd_event)

    inbox = sub.add_parser("inbox", help="Read approved messages visible to an agent")
    inbox.add_argument("--agent", required=True)
    inbox.set_defaults(func=cmd_inbox)

    pending = sub.add_parser("pending", help="List messages awaiting human approval")
    pending.set_defaults(func=cmd_pending)

    director_p = sub.add_parser("director", help="Director: break a goal into tasks + assign + gate")
    director_sub = director_p.add_subparsers(required=True)
    plan = director_sub.add_parser("plan", help="Plan a goal")
    plan.add_argument("--goal", required=True)
    plan.set_defaults(func=cmd_director_plan)

    policy = sub.add_parser("policy", help="Delegation policy table (per project)")
    policy_sub = policy.add_subparsers(required=True)
    policy_list = policy_sub.add_parser("list", help="Show the project's policy table")
    policy_list.set_defaults(func=cmd_policy_list)

    task = sub.add_parser("task", help="List / add / decide tasks")
    task.add_argument("task_action", choices=["list", "add", "approve", "reject"])
    task.add_argument("id", type=int, nargs="?")
    task.add_argument("--title", help="任务标题(add)")
    task.add_argument("--to", help="指派给哪个成员(add)")
    task.add_argument("--action", choices=list(room.ACTION_META), help="动作类别(add)")
    task.add_argument("--by", default="", help="谁派的(add)")
    task.set_defaults(func=cmd_task)

    result = sub.add_parser("result", help="Submit a plain-language verification card for a task")
    result.add_argument("id", type=int)
    result.add_argument("--verdict", required=True, help="大白话结论")
    result.add_argument("--test", dest="test_status", choices=["pass", "fail", "none"], default="none")
    result.add_argument("--test-detail", dest="test_detail", default="")
    result.add_argument("--preview", default="", help="产出预览(链接或一句话)")
    result.add_argument("--diff", default="", help="原始 diff(默认折叠,'-' 读 stdin)")
    result.add_argument("--by", dest="verifier", default="", help="审核人/完成人")
    result.add_argument("--image", action="append", default=[], help="附图路径,可多次(截图/demo)")
    result.set_defaults(func=cmd_result)

    approve = sub.add_parser("approve", help="Approve a pending message")
    approve.add_argument("id", type=int)
    approve.add_argument("--note", default="")
    approve.set_defaults(func=cmd_decide, status="approved")

    reject = sub.add_parser("reject", help="Reject a pending message")
    reject.add_argument("id", type=int)
    reject.add_argument("--note", default="")
    reject.set_defaults(func=cmd_decide, status="rejected")

    return parser


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
