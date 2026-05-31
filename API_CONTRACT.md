# Agent Group API Contract (v1.1 — v0.4)

## 原本 / 本次

- **原本**: 单页泳道看板 + 消息/任务/结果卡 HTTP；无讨论区、角色痕迹、文档标注。
- **本次**: 工作流层全部在 agent-group；MCP（workbench-mcp）仅传输，不含业务工具。

## 工作流 HTTP (`cli.py serve` → :8766)

| 区域 | 端点 |
|------|------|
| 状态 | `GET /api/state?project=&agent=` |
| 任务 | `POST /api/tasks` · `POST /api/tasks/{id}/approve\|reject\|result` |
| 消息 | `POST /api/messages` · `POST /api/messages/{id}/approve\|reject` |
| 痕迹 | `POST /api/traces` · `POST /api/reads` |
| 讨论 | `GET\|POST /api/discussions` · `POST .../turns` · `POST .../finalize` |
| 文档 | `GET /api/docs` · `GET /api/docs/read` · `POST /api/docs` |
| 角色队列 | `GET /api/role-items?project=&role=&unread_only=` |
| Agent | `POST /api/agents/{name}/status` · `POST /api/agents/{name}/event` |

闸门: `decide_message` / `decide_task` 仅 `is_human=1`。

## MCP 传输层（workbench-mcp，代理上述 HTTP）

工具集固定为四件:**`connect` · `send` · `inbox` · `report_status`**（无 `list_projects`、无任务/复核/文档）。

环境变量: `AGENT_GROUP_URL=http://127.0.0.1:8766`

## 接线夹具

`scripts/run_full_circle.py` — HTTP 工作流 + MCP `report_status`；证据写入 `evidence/`（gitignore）。
