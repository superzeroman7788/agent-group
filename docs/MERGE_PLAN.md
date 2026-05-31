# 三件套合并方案（agent-room + agent-group + workbench-mcp）

**性质：合并 / 退役，不是重建。** 不新增产品功能，不 gold-plate。
**原则：一块代码一个主人；共管区为零。**

---

## 0. 合并后谁拥有什么

| 能力 | 唯一主人 | 退役 / 只读 |
|------|----------|-------------|
| 硬闸门语义 `pending→approved→delivery→command→codex exec` | **agent-room**（`think/tools/agent-room/`，DB `.agents/agent-room.sqlite`） | agent-group **不得**再实现第二套 `decide_message` 驱动投递 |
| 老板验收 UI、结果卡裁决、项目维度（goal/task/trace/讨论/文档） | **agent-group**（`:8766`，DB `.data/agent-group.sqlite`） | **8765 HTML 控制台**整页退役 |
| Agent 传输 | **HTTP + agent-room gate** | **workbench-mcp 默认退役**；legacy adapter 只许显式测试 |
| 进程级 wake → `codex exec` 一回合 | **agent-room watcher + command 配置**（Codex 侧） | agent-group `work_queue` 仅保留到闸门对接完成前；对接后 **wake 改由 agent-room 批准事件触发**（见 §4） |

**唯一老板入口：** `http://127.0.0.1:8766`（`python3 cli.py serve`）。
**唯一事实源（验收侧）：** agent-group 的 `results` + `tasks` + `projects`。
**唯一事实源（闸门侧）：** agent-room 的 `messages` + `deliveries`；agent-group **只读 + 代理写批准**，不复制闸门状态机。

**workbench-mcp：** 默认退出主链路。没有合并后非用 MCP 不可的消费者；旧 adapter 仅在
`WORKBENCH_MCP_ENABLE_LEGACY=1` 下跑遗留测试。

---

## ① 合并后老板 UI 长什么样

**一个导航、一条流水线**（8765 不再单独开页）。

### 导航（保留现有 8766 壳，收敛入口）

| 入口 | 用途 | 合并后 |
|------|------|--------|
| **老板** | 主战场 | **唯一**闸门 + 结果裁决 |
| 讨论区 / 项目文档 | 不变 | agent-group |
| Codex PM / 前端 / Cursor 后端 | 只读角色队列 | agent-group `role-items`（痕迹/任务/复核），不替代闸门 |

### 老板页：三个 Tab = 一条链

```text
[ 闸门·待批 ] → [ 执行·跟踪 ] → [ 结果·验收 ]
```

#### Tab 1 — 闸门·待批

**数据来源（只读 agent-room + 少量 agent-group 策略闸门）：**

| 卡片类型 | 来源 | 老板操作 |
|----------|------|----------|
| Agent 互发消息（硬闸门） | agent-room `messages.status=pending` | **通过 / 退回** → 代理 `POST {GATE}/api/messages/{id}/approve\|reject`（**不**调 agent-group `decide_message`） |
| 策略闸门任务（schema/contract 等） | agent-group `tasks.status=awaiting` | **批准开工 / 拒绝** → 现有 `POST /api/tasks/{id}/approve\|reject` |

UI 上每条硬闸门卡片展示：`sender → target`、subject、body 摘要、**无投递状态**（尚未批准）。
批准后卡片从本 Tab 消失，出现在 Tab 2。

**硬闸门语义不变（Codex 侧执行）：**

```text
pending → approved → queued delivery → (watch) → command/codex exec
```

未批准前：**worker 不动**（无 delivery、无 command）。

#### Tab 2 — 执行·跟踪（只读）

**数据来源：** agent-room `deliveries` + 关联 `messages`（已批准）。

| 投递状态 | 含义 | 老板操作 |
|----------|------|----------|
| `queued` | 已批准，待 watcher 投递 | 无（自动） |
| `delivered` | 已投递（print/notify/command 已触发） | 无 |
| `seen` | worker 已读 inbox | 无 |
| `failed` | command 失败 | 仅展示 `last_error`，重试归 Codex watcher |

可选一行：**当前 command 配置**（只读，来自 `agent-room.config.json`），例如 `codex → command → codex exec`。

**本 Tab 无批准按钮**——避免与 Tab 1 重复。

#### Tab 3 — 结果·验收（agent-group 事实源）

**数据来源：** agent-group `results` 表（由 §② 契约 **同步写入**，不双写裁决）。

卡片字段（保持现有 UI 语义）：

| 展示 | 字段 |
|------|------|
| 目标 | `task_title` 或同步来的 `gate_target` |
| 大白话 | `verdict` ← agent-room `plain_language` |
| pass/fail | `review_status` pending 时显示 **待老板裁决**；`claimed_test_status` 仅展示 worker 声称 |
| 预览 | `preview` |

老板 **通过 / 退回** → 仅 `POST /api/results/{id}/approve|reject`（agent-group，已有闸门）。

**与 8765 旧控制台差异：** 8765 上的「待审批 / 已批准消息流 / 人工发言」三块 → 收敛为 **Tab1 + Tab2**；「结果卡裁决」只在 **Tab3**。

### 派活区（老板页顶部，保留）

- `POST /api/tasks` 仍在 agent-group（项目维度、策略级别 notify/approve）。
- 派活 **不**替代 agent-room `send`；互发协调消息走 agent-room CLI/MCP→room。

### 端到端（老板零中继）

```mermaid
flowchart LR
  A[Tab1 点通过] --> B[agent-room approved + queued]
  B --> C[watcher command/codex exec]
  C --> D[agent-room result_card pending]
  D --> E[同步到 agent-group results]
  E --> F[Tab3 老板 pass/fail]
```

---

## ② agent-group 消费的闸门层接口契约

agent-group **不实现**闸门状态机，只实现 **Gate Bridge**（薄 HTTP 客户端 + 同步器）。
以下 `{GATE}` = `http://127.0.0.1:8765`（agent-room `serve`，进程可内嵌或 sidecar，**UI 不暴露 8765**）。

### 2.1 身份映射（固定表，配置一次）

| agent-group `name` | agent-room `name` |
|--------------------|-------------------|
| `codex-fe` | `codex` |
| `cursor-be` | `cursor` |
| `codex-pm` | *(仅发件，无 delivery 时可不映射)* |

Bridge 负责双向转换；**禁止**两库各用各的名写同一条逻辑。

### 2.2 老板 UI 只读 / 代理写

| 用途 | 方法 | agent-room 端点 | agent-group 行为 |
|------|------|-----------------|------------------|
| Tab1 列表 | `GET` | `{GATE}/api/state` | 取 `pending[]`；**不**读 agent-group `messages.pending` 做硬闸门 |
| 批准消息 | `POST` | `{GATE}/api/messages/{id}/approve` body `{}` | 代理；**禁止**本地 `decide_message` |
| 拒绝消息 | `POST` | `{GATE}/api/messages/{id}/reject` | 同上 |
| Tab2 列表 | `GET` | `{GATE}/api/state` | 用 `approved[]` 每条内嵌 `deliveries[]`（已有 `delivery_summary`） |
| 投递明细 | — | `state.approved[].deliveries` | 只读展示 `status/last_error/delivered_at` |

**agent-room 现有响应形状（消费方依赖，不改语义）：**

```json
{
  "pending": [{ "id", "sender", "target", "subject", "body", "status": "pending", ... }],
  "approved": [{ "id", "...", "deliveries": [{ "agent", "status", "delivery_id", ... }] }],
  "result_cards": [{ "id", "message_id", "delivery_id", "target", "plain_language",
    "worker_reported_status", "review_status", "test_status", "preview", ... }],
  "delivery_counts": { "queued", "delivered", "seen", "total" },
  "result_counts": { "pending", "decided", "pass", "fail", "total" }
}
```

### 2.3 Worker 结果 → agent-group 结果卡（同步契约）

**触发点（agent-room 侧实现，agent-group 只消费）：**
`create_result_card()` 之后，agent-room **必须**通知 agent-group（二选一，合并时择一即可）：

**A. Webhook（推荐，薄）**

```http
POST http://127.0.0.1:8766/api/bridge/gate-result
Content-Type: application/json
```

```json
{
  "project_id": "think-act",
  "gate_message_id": 12,
  "gate_delivery_id": 34,
  "gate_result_id": 5,
  "worker_agent": "codex",
  "assignee": "codex-fe",
  "target": "routine 前端验收口径",
  "plain_language": "已在 docs 写入 …",
  "worker_reported_status": "pass",
  "preview": "file:///…",
  "raw_output": "…",
  "task_id": 3
}
```

**agent-group 写入规则（验收事实源）：**

| 字段 | 值 |
|------|-----|
| `verdict` | `plain_language` |
| `claimed_test_status` | 规范化 `worker_reported_status` → `pass\|fail\|none` |
| `test_status` | **`none`**（生效 pass 仅老板 Tab3） |
| `review_status` | **`pending`** |
| `preview` / `diff` | 同步 preview；diff 可空 |
| `verifier` | 映射后 `assignee` |
| `task_id` | 有则绑；无则绑 `latest_open_task(project, assignee)` |

幂等键：`(project_id, gate_result_id)` 或 `gate_delivery_id` UNIQUE。

**B. 轮询（备选）**
agent-group 每 N 秒 `GET {GATE}/api/state`，对 `result_cards[review_status=pending]` 未同步项 upsert。**不首选**（有延迟），仅当 webhook 暂不能改 room 时用。

### 2.4 裁决回流（可选，默认可不做）

老板在 Tab3 `POST /api/results/{id}/approve` 后，agent-group **可**回调：

```http
POST {GATE}/api/results/{gate_result_id}/pass|fail
{ "decided_by": "you", "is_human": true }
```

用于 agent-room CLI `verdict --human` 与审计一致；**agent-group 仍以自身 `results` 为验收真源**，回流仅为镜像。

### 2.5 Agent 发消息（HTTP，workbench-mcp 默认退役）

| 操作 | 合并后路由 | 说明 |
|----------|------------|------|
| `send` | `{GATE}/api/messages` `status=pending` | 硬闸门入口 |
| `inbox` | agent-room `inbox` CLI 或 future `{GATE}/api/inbox?agent=` | 仅 **approved+投递后** 可见 |
| `report_status` | agent-group `/api/agents/{name}/status` | 项目泳道，非闸门 |
| `connect` | 元数据；`projects` 仍来自 agent-group | |

agent-group **HTTP** 仍负责：`/api/traces`、`/api/tasks/{id}/result`（pending 卡）、讨论、文档。
**禁止** MCP 直调 `create_task` / 自批（不变）；默认主链路不启动 MCP。

### 2.6 agent-group 退役的重复能力（避免共管）

| 退役 | 原因 |
|------|------|
| agent-group `messages` 上的 **硬闸门** 批准路径 | 改代理 GATE |
| 8765 `agent_room.py serve` HTML | UI 并到 8766 Tab1–3 |
| agent-group `enqueue_wake` 挂在 `decide_message(approve)` | 改挂 GATE approve 回调或 webhook（Codex watcher 已会 exec） |
| 两套 result 裁决 | 老板只在 8766 Tab3 |

**保留：** agent-group `messages` 仅用于 **非闸门** 场景（若 PM 留言不需投递 command，可标 `source=internal` 继续用；合并时默认 **协调类也走 room**，internal 逐步删）。

---

## ③ 实施顺序（最小 diff，供排期）

1. **Gate Bridge 客户端** + Tab1/Tab2 只读代理（8766 UI 可先假数据对接 GATE API）。
2. **Tab3 同步** `POST /api/bridge/gate-result` + 幂等。
3. **退役 8765 页面**（`serve` 保留无 UI 或 `serve --api-only`）。
4. **workbench-mcp** 默认退役；保留 legacy adapter 开关只为显式测试。
5. 删 agent-group 硬闸门重复代码路径（`decide_message` 仅 internal 或删除）。

**不做：** 合并库表、在 agent-group 重写 delivery/watch/command、Cursor SDK runner、新策略引擎。

---

## ④ 验收标准（合并完成）

1. 老板只打开 **8766**，能在 Tab1 批准一条 agent-room pending → Tab2 见 `queued→delivered` → Tab3 见 pending 结果卡 → 点通过生效 pass。
2. agent-group DB 中 **无**与 agent-room 冲突的双份 pending 消息。
3. `worker_reported_status=pass` **不能**让 Tab3 直接显示「测试通过」（仍须老板点）。
4. 8765 书签打开不再出现第二套控制台（404 或 redirect 8766）。
5. 代码审查：**无共管文件**（闸门逻辑 diff 只在 `think/tools/agent-room/`）。

---

## 附：与当前 8766 已实现能力的关系

| 已有 | 合并后 |
|------|--------|
| 结果卡 `review_status=pending` + 老板 approve | **保留**，Tab3 唯一裁决 |
| `work_queue` + `codex_fe_runner` | **退役或改接** GATE approve webhook（避免双唤醒） |
| 角色页 `reviews` | 可继续展示 agent-group 复核消息；硬闸门 **改 Tab1 来自 GATE** |

本文档即 **一份** 合并方案；接口细节以 §② 为准，实现时另开 `GATE_BRIDGE_CONTRACT.md` 亦可，但不得与本文冲突。
