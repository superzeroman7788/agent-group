# Think 工作台 · 接入说明 (v0.4)

## 入口（工作流 + UI）

```bash
cd agent-group && python3 cli.py serve
# → http://127.0.0.1:8766
```

## 两层

| 层 | 仓库 | 职责 |
|----|------|------|
| 工作流 + 老板 UI | **agent-group** | 任务、闸门、结果卡、讨论、文档、角色页 |
| 传输 | **workbench-mcp** | 仅 `connect` / `send` / `inbox` / `report_status` |

任务、痕迹、结果卡、复核 → **HTTP**（见 `API_CONTRACT.md`）。  
不要用 MCP 调 `create_task` / `submit_result`（传输层没有这些工具）。

## MCP 配置（Cursor / Codex）

```json
{
  "command": "python3",
  "args": ["/Users/bryan/agent group/workbench-mcp/server.py"],
  "env": { "AGENT_GROUP_URL": "http://127.0.0.1:8766" }
}
```

## 接线自证（夹具，非真 agent）

```bash
python3 agent-group/scripts/run_full_circle.py
python3 agent-group/tests/mcp_gate_e2e.py
```

## 老板在 UI

1. 讨论区 → 结论 → 写入文档（老板结论标注）
2. 老板页派活（策略闸门）
3. 待批复：通过 / 退回
4. 结果验收：大白话 + pass/fail + 预览（代码 diff 默认折叠）
