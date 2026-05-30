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
    message_id = room.add_message(
        conn, project, sender=args.sender, target=args.target, kind=args.kind,
        subject=args.subject, body=body, context=args.context, status="pending",
    )
    print(f"[{project}] 已排入待批 #{message_id}")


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
