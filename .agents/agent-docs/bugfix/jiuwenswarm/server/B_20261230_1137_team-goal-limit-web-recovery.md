---
id: B_20261230_1137_team-goal-limit-web-recovery
title: 调度团队 Goal 到限提示与重启后显式续跑
type: B
author: zhanglongmin
author_email: zhanglongmin@huawei.com
designs: []
design_note: 依据现有 Team Goal 配置规约和会话执行状态契约修复。
modules:
  - team-agent
  - agent-runtime
  - agent-server
  - web-ui
files:
  - jiuwenswarm/agents/harness/team/round_completion.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/worker/execution_host.py
  - jiuwenswarm/server/runtime/agent_adapter/history_committer.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_projection.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - jiuwenswarm/server/wire_truncate.py
  - jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts
  - jiuwenswarm/channels/web/frontend/src/services/webClient.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - tests/unit_tests/agentserver/test_goal_runtime_adapter.py
  - tests/unit_tests/agentserver/test_history_record_ack.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/runtime/team_recovery.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/channels/web/frontend/src/components/GoalBar/index.tsx
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - tests/unit_tests/agentserver/test_team_automatic_recovery.py
  - tests/unit_tests/agentserver/test_team_completion_runtime_snapshot.py
---

# 调度团队 Goal 到限提示与重启后显式续跑

关联 [JiuwenSwarm #9103](https://gitcode.com/openJiuwen/jiuwenswarm/issues/9103) 和 [agent-core #3062](https://gitcode.com/openJiuwen/agent-core/issues/3062)。配套实现见 [agent-core !4972](https://gitcode.com/openJiuwen/agent-core/pull/4972)。Core 的权威状态与计数记录见 `B_20261230_1137_leader-goal-attempt-limit`。当前接口见 [Team Goal 配置规约](../../../specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md)。

## 现象与根因

- Leader 的自动 Goal 尚未完成时，页面对轮数耗尽、待办与续跑缺少清晰说明。到限通知进入聊天流后，长文影响查看，重复投递还可能重复写历史。
- Worker 重启后，`command.goal get` 只查驻留 Leader。历史会话打开时没有驻留实例，接口返回空，目标栏随之隐藏。
- 显式追加轮数冷恢复后，恢复流由独立的 Runtime 后台执行持有。旧的结束逻辑只停放持久响应执行。现场在 21:51:25 到限、21:52:04 再次空闲时，Worker 都发出了结束信号，Web 没收到带 `runtime_state_revision` 的空闲状态，输入框仍显示「执行中」。
- Team 完成卡片只在 Web 观察到 Goal 状态跳转时合成，Team 服务端没有写入会话历史。关闭页面后完成，或在无本地缓存的浏览器打开原会话时，历史里缺少这张卡片。

## 修复

- 目标栏显示到限轮数、简短下一步和追加入口。完整目标正文、待办、建议和时长可展开查看。到限通知按 Goal 和额度归档一次，实际执行错误继续走原来的错误路径。
- 查询优先读运行态，没有驻留 Leader 时读取 Core 的已提交快照。仅打开历史会话不启动 Team。提交追加请求后校验保存的 Goal ID 和版本，冷恢复原 Team，再由 Core 在锁内执行追加。
- 恢复流按自己的执行标识提交状态。Goal 到限后停放该执行，后续普通轮开始时恢复运行状态，真正空闲时再次停放。普通轮的旧活动版本不能清掉新请求的执行状态。
- 上游 Team `/compact` 的静默恢复继续使用自己的就绪信号，复用原轮次且不登记自动恢复意图。显式 Goal 冷恢复继续使用带执行归属的状态上报，并保留原 Team 恢复记录的私信隐藏设置。
- Team 常驻流收到 Leader Goal 的完成事件后直接写入服务端历史，无需前台订阅。以会话和 Goal 为范围，持久化追加键 `goal-completed-<goal_id>` 保留首次完成证据。Web 恢复时用相同 ID 与浏览器缓存和延迟插入的实时卡片去重，优先保留服务端记录。
- Goal 查询按会话当前模式选择运行时，过往 Team 绑定只在缺少模式时用于兼容旧会话。外部 Leader 没有 GoalManager 时读取已保存快照。Worker 自动恢复和显式追加恢复均将活动状态回报给各自的执行记录。
- 发布依赖包含 Team Goal 接口的 Core 提交。Core !4972 合入后更新生产依赖及锁文件，再验证 Team Goal 查询与追加。旧 Core 环境会返回明确的 `team_runtime_unavailable` 错误。

## 回归与边界

- 自动回归覆盖 Team `/compact` 静默恢复、Goal 冷恢复、重复追加、状态版本与执行归属，以及 Web 的补充消息、普通发送和过期空闲事件。
- 用历史会话 checkpoint 只读验证过原 Goal、到限轮数和待办。归并上游后，本地回归通过后端 236 项和前端 2 项。前端覆盖目标栏以及恢复流的消息路由与旧版本隔离。
- 完成卡片回归模拟无前台订阅的 Team 运行流，并用真实历史写入队列和分页读取验证重复事件及收据缓存重建后只保留一条。Web 回归在空浏览器缓存下解析历史，并验证服务端记录、本地缓存和实时完成事件只渲染一张卡片。后端定向回归 87 项通过，Web 历史解析 61 项和目标栏 1 项通过。完整会话输入套件的两个队列断言在修改前后均失败。
- PR !13717 检视修复后，联调 Core 的定向回归 175 项通过，按当前锁定依赖验证降级与单 Agent 路由 3 项通过。IPC resident 回归复跑通过，并核对与卡顿请求匹配的诊断快照。
- 两轮上限只限制 Core 的自动 Goal 尝试。普通 Team 轮仍可处理成员通知和任务，阶段数量与 Goal 计数没有固定换算关系。普通轮中的报告刷新、等待业务任务全部收尾再启动 Goal 属于后续调度问题。
