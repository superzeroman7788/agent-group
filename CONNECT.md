# 把真实 agent 接到指挥看板(8766)

这套 CLI / HTTP 就是 **v0 适配器**——任何 agent(Cursor / Codex / Cowork)都用它接入。
所有消息、任务、批准都走指挥看板;批准在网页看板上点。

> 全速 dogfood:**不留旧退路**。旧 Agent Room(8765)已删除,所有协作只走指挥看板;
> 出问题就地修。

## 启动看板

```bash
cd agent-group && python3 cli.py serve   # http://127.0.0.1:8766
```

## think-act 项目里的成员

| 成员 | 角色 | 怎么接 |
|---|---|---|
| Cursor | 后端(实现/接口/数据) | 跑下面的 CLI 上报 |
| Codex | 前端(界面/交互) | 跑下面的 CLI 上报 |
| Cowork | 协调者(Claude) | 拆解分派、聚合、向老板汇报;Director 对本项目休眠 |

本项目 **Director 休眠**:不自动拆解,由 Cowork 协调者直接派活(任务仍走同一套策略闸门)。

## 每个 agent 怎么用(都带 `--project think-act`)

**发消息**(先进待批,老板在看板批准后对方才看得见):
```bash
python3 cli.py --project think-act send --from Cursor --to Codex \
  --kind question --subject "接口字段" --body "提醒接口要不要带 severity?"
```

**上报当前在做什么**(显示在泳道):
```bash
python3 cli.py --project think-act status Cursor --task "实现提醒分类接口"
```

**自报事件**(完成 / 卡住;发出/收到/等批由系统自动派生):
```bash
python3 cli.py --project think-act event Cursor done    --summary "接口写好,自测通过"
python3 cli.py --project think-act event Cursor blocked --summary "等 Codex 定字段名"
```

**读自己的收件箱**(只看已批准、发给自己或所有人的):
```bash
python3 cli.py --project think-act inbox --agent Codex
```

**提交结果验证卡**(任务完成,给老板看结果而非代码):
```bash
python3 cli.py --project think-act result <任务号> \
  --verdict "提醒能分三档显示了,界面点过正常" --test pass --test-detail "12 项全过" \
  --preview "http://localhost:xxxx/demo" --by codex
```

**发图片 / 截图**(前端尤其重要,老板靠图验收):`send` 和 `result` 都支持 `--image 路径`,
可重复多次。看板会把图拷进自己的存储并**内联显示**,点击看大图。
```bash
python3 cli.py --project think-act send --from codex --to cowork \
  --kind note --subject "界面截图" --body "见图" --image output/device/a.png --image output/device/b.png
```

## Cowork(协调者)派活

```bash
python3 cli.py --project think-act task add --title "把提醒接口接上前端" --to Codex --action implement --by Cowork
python3 cli.py --project think-act task list
```

动作类别(`--action`)决定闸门:`implement` 等普通代码=自动;`change_architecture` /
`change_schema` / `change_contract` / `deploy` / `delete_data` / `external_message` / `spend`
= 事前批准(看板上等老板批)。

## 老板(你)在看板上做什么

- 看每个成员在干嘛(泳道)、谁在等你(待批队列)。
- 点 **批准送达 / 拒绝**(消息)、**批准开工 / 拒绝**(任务)。
- 在「结果验收」区看人话结果卡;需要时点开 diff(默认隐藏)。

## HTTP(给程序化接入)

CLI 背后就是这些接口,agent 也可直接打:
- `POST /api/messages` `{project,sender,target,kind,subject,body}`
- `POST /api/agents/<name>/status` `{project,current_task}`
- `POST /api/agents/<name>/event` `{project,type,summary}`
- `POST /api/tasks` `{project,title,assignee,action_class,by}`(协调者派活)
- `POST /api/tasks/<id>/approve|reject|result`
- `GET  /api/state?project=think-act`
