---
id: B_20261215_1544_symphony-subagent-todo
title: Symphony 子智能体提交产物后待办仍显示进行中
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules:
  - jiuwenswarm/agents/harness/common/rails/symphony
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/agents/harness/common/rails/symphony/task_tool.py
  - jiuwenswarm/server/runtime/agent_adapter/task_tool_events.py
  - tests/unit_tests/agentserver/test_symphony_expert_task_dispatch.py
  - tests/unit_tests/test_task_tool_event_forwarding.py
designs: []
design_note: 复用子智能体已有的待办存储和活动事件，沿用节点产物提交契约。
---

# Symphony 子智能体提交产物后待办仍显示进行中

[问题单 #8285](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8285) 中，下游已拿到复核报告，上游任务清单仍停在 4/5。成功调用 `symphony_submit_outputs` 后，`request_force_finish` 直接结束模型循环。同步委派只向父会话转发活动和执行状态，面板在没有最终回复文本时沿用上一次 `todo_write` 快照。

## 修复

节点记住成功提交的子会话。子智能体执行结束且产物通过校验后，使用该子智能体的待办工具完成唯一的进行中项，保留待处理项、已取消项和原顺序。版本冲突时，只有原项内容和进行中状态都未改变才在最新清单上重试一次。写入失败保留节点产物，不发送虚假的成功快照。

同步委派在发送完成状态之前，将实际写入结果作为 `todo_write` 结果活动按原有序号机制转发。实时显示和历史回放使用同一份快照。普通文本答复、未成功提交的节点和已有历史不做补写。

## 回归证据

使用测试模型并行派发两个节点，分别通过工具提交和文本答复。核对各子会话的 `todo.json`、活动顺序及持久化历史。工具提交节点从 4/5 变为 5/5，文本答复节点仍保留原清单。另覆盖写入失败、重复冲突、任务替换、取消以及没有唯一进行中项的情况。
