---
id: B_20261201_1439_swarmflow-human-reply-replay
title: swarmflow 人工确认卡回答后被重放、失效应答报 not_active
type: B
author: hwxiajing
author_email: xiajing22@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/stores/pendingQuestionQueue.ts
  - tests/unit_tests/runtime/test_swarmflow_human_reply.py
  - tests/unit_tests/agentserver/test_swarmflow_reply_rpc.py
designs: []
design_note: 复用 control delivery 的 _answered 收敛语义与 ask_user 答案历史的既有格式，属于小范围缺陷修复。
---

# swarmflow 人工确认卡回答后被重放、失效应答报 not_active

## 现象与根因

swarmflow 工作流的 human() 人工确认节点在被回答、run 已 completed 之后，刷新或重新绑定会话仍会重新弹出同一张确认卡；再提交只收到 `chat.error not_active`，答案被丢弃；历史里该问题只有提问记录、没有配对答案。

根因：`chat.swarmflow_reply` 把回答直投 Team，不经过 Runtime 的 control delivery，执行记账（`waiting_control_ids` 与 admission 挂起标记）不随答案退掉，客户端重新绑定会话时未答集合仍包含该问题并重放；该路径同时不落答案历史。团队运行态已不在时 `TeamManager.interact` 返回 `not_active`，前端把内部状态码当错误渲染。现场记录见 [Issue #7482](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7482)。

## 修复决策

- 回复成功回执携带所答问题的 `interaction_id`；Runtime 收到成功回执后调用 `RuntimeSessionCoordinator.answered_interaction` 退掉该挂起项并清 admission 标记，复用 `_answered` 的收敛语义：父执行无其它等待项时收敛为 `SUCCEEDED`，dispatch 不再停在等待态。
- 按常规 ask_user 的格式落一条配对 `chat.ask_user_answer`（`source=swarmflow_human`，答案在 `answers[0].custom_input`，skip 时带 `skipped`）。问题文本从历史中该问题的 `chat.ask_user_question` 记录取回，答案先过 `redact_sensitive_answers`，凭据类输入按同一口径掩码；取不到问题记录时答案原样保留。
- web 前端在 `chat.error` 中识别 `not_active`（TeamManager 对该会话的判词），消费该会话的 `swarmflow_human` 待答卡并直接返回，不把内部状态码渲染成用户错误；其余错误的展示路径不变。

## 回归证据

- `python -m pytest -o addopts= --asyncio-mode=auto -q tests/unit_tests/runtime/test_swarmflow_human_reply.py tests/unit_tests/agentserver/test_swarmflow_reply_rpc.py`：14 项通过，覆盖回答成功后挂起项退场、等待态父执行收敛、仅退命中项、失败回执保持挂起、答案历史配对、敏感问题答案掩码、取不到问题记录时答案保留、问题文本取最新一条。
- web 前端 `npm run test:pending-question-queue`：27 项通过，覆盖 `not_active` 判定只命中原始 reason、只消费 `swarmflow_human` 卡。
