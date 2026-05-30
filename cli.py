#!/usr/bin/env python3
"""
Orchestrator CLI — the agent-facing + operator-facing entry point.

  python3 cli.py serve
  python3 cli.py send --from agent-a --to agent-b --kind question --body "..."
  python3 cli.py status agent-a --task "实现 X" --blocked ""
  python3 cli.py approve 1
  python3 cli.py reject 1
  python3 cli.py inbox --agent agent-b
  python3 cli.py pending
  python3 cli.py register agent-c --role "..." --color "#4f6f68"

Agents (names/roles/colors) are defined in config/room.json — this CLI and the
board are decoupled from any specific project.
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


def cmd_serve(args: argparse.Namespace) -> None:
    config = room.load_config(Path(args.config))
    room.serve(Path(args.db), config)


def cmd_send(args: argparse.Namespace) -> None:
    body = sys.stdin.read() if args.body == "-" else args.body
    conn, _ = _conn(args)
    message_id = room.add_message(
        conn, sender=args.sender, target=args.target, kind=args.kind,
        subject=args.subject, body=body, context=args.context, status="pending",
    )
    print(f"Queued message #{message_id} for human approval")


def cmd_status(args: argparse.Namespace) -> None:
    conn, _ = _conn(args)
    room.update_status(conn, args.name, current_task=args.task)
    print(f"Updated current task for {args.name}")


def cmd_event(args: argparse.Namespace) -> None:
    conn, _ = _conn(args)
    room.record_event(conn, args.name, args.type, summary=args.summary)
    print(f"Recorded '{args.type}' event for {args.name}")


def cmd_decide(args: argparse.Namespace) -> None:
    conn, _ = _conn(args)
    room.decide_message(conn, args.id, args.status, decision_note=args.note)
    print(f"{args.status.title()} message #{args.id}")


def cmd_inbox(args: argparse.Namespace) -> None:
    conn, _ = _conn(args)
    state = room.list_state(conn, agent=args.agent)
    print(json.dumps(state["approved"], ensure_ascii=False, indent=2))


def cmd_pending(args: argparse.Namespace) -> None:
    conn, _ = _conn(args)
    state = room.list_state(conn)
    print(json.dumps(state["pending"], ensure_ascii=False, indent=2))


def cmd_register(args: argparse.Namespace) -> None:
    conn, _ = _conn(args)
    room.register_agent(conn, args.name, args.role, args.color)
    print(f"Registered {args.name}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Orchestrator: human-approved multi-agent relay + board")
    parser.add_argument("--db", default=str(room.DEFAULT_DB), help="SQLite database path")
    parser.add_argument("--config", default=str(room.CONFIG_PATH), help="room config path")
    sub = parser.add_subparsers(required=True)

    serve = sub.add_parser("serve", help="Run the board (web console)")
    serve.set_defaults(func=cmd_serve)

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

    register = sub.add_parser("register", help="Register or update an agent at runtime")
    register.add_argument("name")
    register.add_argument("--role", default="")
    register.add_argument("--color", default="#6d7167")
    register.set_defaults(func=cmd_register)

    return parser


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
