# Agent Group API Contract (v1.1 — v0.4)

## 原本 / 本次

- **原本**: 单页泳道看板 + 消息/任务/结果卡 HTTP；无讨论区、角色痕迹、文档标注。
- **本次**: 工作流层全部在 agent-group；workbench-mcp 默认退役，不在主链路。

## 工作流 HTTP (`cli.py serve` → :8766)

| 区域 | 端点 |
|------|------|
| 状态 | `GET /api/state?project=&agent=`（泳道/旧视图） |
| 老板三 Tab | `GET /api/boss/state?project=` — gate_pending + awaiting_tasks + results |
| 硬闸门代理 | `GET /api/gate/state` · `POST /api/gate/messages`（建 pending）· `POST /api/gate/messages/{id}/approve\|reject` → agent-room :8765 |
| Bridge | `POST /api/bridge/gate-result` · `POST /api/agent-room/raw-output`（幂等 `gate_result_id` / `delivery_id`） |
| 任务 | `POST /api/tasks` · `POST /api/tasks/{id}/approve\|reject\|result` (result 仅提交 **pending 声称**,不生效 pass) |
| 结果裁决 | `POST /api/results/{id}/approve\|reject` (仅老板;`is_human_decision=1`;生效 pass/fail) |
| 消息 | `POST /api/messages` · `POST /api/messages/{id}/approve\|reject` → **410**（硬闸门已迁至 agent-room） |
| 痕迹 | `POST /api/traces` · `POST /api/reads` |
| 讨论 | `GET\|POST /api/discussions` · `POST .../turns` · `POST .../finalize` |
| 文档 | `GET /api/docs` · `GET /api/docs/read` · `POST /api/docs` |
| 角色队列 | `GET /api/role-items?project=&role=&unread_only=` |
| Agent | `POST /api/agents/{name}/status` · `POST /api/agents/{name}/event` |
| Runner 唤醒 | `GET /api/agents/{name}/wake?project=&block=60` — 仅 **策略任务** `assign_task`/`decide_task(approve)`；**不**挂 `decide_message` |

闸门: 硬闸门在 agent-room；agent-group 只代理批准与验收。`decide_result` 仅老板 (`is_human=1`)。Bridge 写入 `review_status=pending`、`test_status=none`、`claimed_test_status` 仅 worker 声称。

## MCP 传输层（默认退役）

`workbench-mcp/server.py` 默认退出。仅遗留 adapter 测试可显式设置
`WORKBENCH_MCP_ENABLE_LEGACY=1` 启动旧四工具:
**`connect` · `send` · `inbox` · `report_status`**（无 `list_projects`、无任务/复核/文档）。

环境变量: `AGENT_GROUP_URL=http://127.0.0.1:8766`

## 接线夹具

`scripts/run_full_circle.py` — HTTP 工作流；证据写入 `evidence/`（gitignore）。
