# Agent Group

一个**多智能体协作系统**(对外产品、界面优先)。核心模型当总指挥(Director)、人当老板;
一块看板让人一眼看清所有 agent,并在一处批准。

> 这是独立仓库,与任何具体工作负载解耦。产品规格见上层 `协作系统_启动包/`。

## 当前进度

**第一片 = 看板**(把现有 Agent Room 的"消息 + 批准"机制变可见)。

- agent 可插拔:名字 / 角色 / 颜色都在 `config/room.json` 配置,代码不写死。
- 看板跑在**真实机制**之上(不是假数据):
  - 每个 agent 一条泳道,显示当前任务 + **最后一条有意义的事件**(5 种:
    发出 / 收到并开始 / 完成 / 阻塞 / 等你批准)
  - 一个待批队列,挂着等批准的跨 agent 消息
  - 你能在看板上直接批准 / 拒绝

事件 5 种里,`发出 / 收到并开始 / 等你批准` 由系统从真实消息流**自动派生**;
`完成 / 阻塞` 由 agent 自报(见下方 `event` 命令)。状态全部 agent 自报,看板不提供手填入口。

**这一片不做**:Director 拆解、委托策略引擎、成本仪表盘、接入 Think & Act(都是后面的切片)。

## 技术

Python 标准库(零依赖)+ 单页 HTML/CSS/JS。无需 API key,本地 SQLite 持久化。

## 结构

```
config/room.json   # 通用化配置:agent 名字/角色/颜色、端口
core/room.py       # 后端:config 驱动 + SQLite + HTTP API
cli.py             # 命令行:send / inbox / status / event / approve / reject / serve
web/index.html     # 看板前端
```

## 启动看板

```bash
python3 cli.py serve
# 打开 http://127.0.0.1:8766(端口在 config/room.json 里配)
```

## agent 发消息(先进待批,不会立刻送达)

```bash
python3 cli.py send --from 前端 --to 后端 \
  --kind question --subject "提醒怎么分类" --body "我想分成 提示/警告/严重 三档,你那边给得了数据吗?"
```

## agent 上报当前任务(泳道显示)

```bash
python3 cli.py status 前端 --task "做提醒分类的界面"
```

## agent 自报事件(完成 / 阻塞)

```bash
python3 cli.py event 前端 done    --summary "三档提醒的界面做好了,自测通过"
python3 cli.py event 后端 blocked --summary "等前端确认数据约定"
```

(`发出 / 收到并开始 / 等你批准` 这三种会随消息收发与批准自动出现,无需手动上报。)

## 你审批

在看板上点「批准 / 拒绝」,或:

```bash
python3 cli.py approve 1
python3 cli.py reject 1
```

## agent 读自己的 inbox(只看已批准、发给它或 all 的消息)

```bash
python3 cli.py inbox --agent 后端
```
