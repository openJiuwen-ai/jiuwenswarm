---
id: B_20261130_2154_goal-stream-terminal-busy
title: Web 单 Agent Goal 已完成但输入区仍显示执行中
type: B
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/features/interruptSettleGuard.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/services/webClient.ts
  - jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts
  - jiuwenswarm/channels/web/frontend/src/utils/wsEventDedup.ts
  - jiuwenswarm/channels/web/frontend/tests/interruptSettleGuard.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/sessionInput.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/teamSidebarSpinIdleSync.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/wsEventDedup.test.mjs
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_execution.py
  - tests/unit_tests/agentserver/test_goal_runtime_adapter.py
designs: []
design_note: 本次为既有 Web Goal 流状态机的竞态修复，沿用 goal.updated、chat.processing_status、request_id 与 metadata settle barrier 的现有契约，无独立设计文档。
---

# Web 单 Agent Goal 已完成但输入区仍显示执行中

## 现象与影响

Web 单 Agent Goal 模式中，Goal 卡片和最终回答已经显示完成，输入区仍停留在蓝色停止按钮，
侧栏也可能持续显示会话执行中。日志会话 `web_1a22b08f42c_f1ac43f8723c` 与
`web_1a22b087acd_c49b06f6adc1` 均出现过该偶发问题。

两条故障轨迹中，同一 Goal request 都在不足 1.5 秒内收到两帧 `chat.final`：一帧用于
收尾可见回答分段，后一帧用于流尾边界。示例时间差分别约为 582ms 和 684ms。旧前端按
request_id 对所有 `chat.final` 做 1.5 秒去重，会把后一帧当成重复投递；与此同时，前一帧
又可能触发 metadata 查询，Gateway 在流登记尚未退役时仍如实返回
`is_processing=true`，从而把刚收口的前端状态重新点亮。

## 关联设计与当前契约

本修复不把任意 `chat.final` 解释成 Goal 整轮结束。`chat.final` 继续只负责消息气泡边界；
Web `command.goal set/resume` 在明确观察到 Goal 进入 `paused`、`completed`、`blocked`
或被清除，并在流尾复核当前 Goal 的 `goal_id/revision` 仍与本流最后观察值一致后，才发送
带 `goal_stream_terminal=true` 的 `goal.updated` 权威收口标记，同时保留现有
`chat.processing_status(false)` 作为 Gateway busy 状态的正常清理帧。

普通 `chat.send`、TUI、Goal get/pause/clear 以及 Team 模式保持原有生命周期，不使用该
Goal 专用终态标记。

## 根因与修复决策

根因是三段状态机没有同一个权威收口点：

1. `chat.final` 去重只看 request_id，合法的同请求多帧 final 被合并；
2. `command.goal` 没有 Gateway 自动生成的 processing=false，前端只能猜测 final 是否代表
   整轮结束；
3. final 触发的 metadata 快照可能落后于 Goal 终态，并在两个 session store 中重新写入 busy。

修复采用以下组合：

- final 去重在存在运行时标记时加入 `worker_instance + sequence`，同一帧重放仍可去重；旧服务
  未带运行时标记时维持原键；
- AgentServer 仅为 Web 单 Agent `command.goal set/resume` 发送 Goal 专用终态。专用
  `goal.updated` 标记不会被 Gateway 的兄弟流 processing=false 抑制，随后仍发送普通 false
  以清理正常路径的 Gateway busy；发送前同时校验本流终态、当前 GoalRecord 以及
  `goal_id/revision`，另一请求已恢复/替换 Goal 时不发送；长流即使 child adapter 被 TTL 淘汰，
  也保留本流 adapter 引用完成安全复核；
- 前端把“物理输出流 request_id”和“最新逻辑 Goal 命令 request_id”分开登记。后续 set/resume
  可以复用旧流 A 输出新 Goal B；终态同时核对物理 owner、`goal_id/revision` 和当前 Goal 状态。
  新 Goal、新普通轮、Goal 内 steer 分别处理，迟到旧 final/terminal 不能关闭新轮；
- 历史加载或模式切换期间只写入权威 idle 和 settle barrier，不停止消息流、不改历史工具状态、
  不排空任务队列；
- Goal 终态先建立 metadata settle barrier，再更新 chat/session/workspace 状态。滞后的 busy
  快照在写入两个 session store 前被改为 idle；断线重连的首次非 recovery-pending 快照仍可
  恢复真实执行态；
- Goal 内 steer 在附件上传前同步登记，上传等待期间到达的权威终态不会被误当成新普通轮而丢弃；
  `goal:null` 终态也使用顶层 `goal_id/revision` 推进身份，只拒绝同 Goal 的更旧 revision；
- metadata settle barrier 只压制同一轮、非恢复态的陈旧 busy 快照；新轮、cursor recovery 和立即
  执行 cron 均保留真实 busy，其中 cron 启动会先清除上一轮 barrier；
- 后端 Goal 终态适用范围的 7 项组合条件按 channel、team、action、terminal/identity 等价拆为
  四段早返回，保持判断顺序和行为不变，并满足控制语句布尔表达式数量规范；
- 普通对话的 whole-turn、`patch_segment` final 兜底逻辑保持原样，不依赖 Goal 新协议。

未采用“看到任意 goal.updated completed 就立即 idle”或固定延时收口：前者可能早于最后正文和
history receipt，后者仍会引入时序猜测。终态复用 Gateway 已完整透传的 `goal.updated`，通过
显式标记与普通 Goal 状态帧区分，没有扩大其他通道的生命周期语义。

## 回归证据与适用范围

2026-11-30 在 Windows、目标工作区 `D:\lzy\extension\jiuwenswarm` 验证：

- `uv run pytest tests/unit_tests/agentserver/test_goal_runtime_adapter.py -q --no-cov`：
  74 passed；覆盖 terminal/active/unknown、set/resume、Web/TUI、Team 隔离、逻辑 Goal 身份、
  当前 Goal 复核、child cache 淘汰和拆分后 StreamExecutionService 端口接线；
- `npm run test:ws-event-dedup`：20 passed；覆盖同 request 双 final、同帧重放、Goal terminal
  marker 与普通 goal.updated/processing=false 不互相去重；
- `npm run test:interrupt-settle`：7 passed；覆盖陈旧 metadata 在两个 store 写入前被过滤；
- `npm run test:team-sidebar-spin-idle-sync` 的 Windows 等价命令：10 passed；覆盖 recovery、
  recovery-pending、新 turn、cron 乐观执行与旧 settle barrier 的隔离；
- `npm run build`：通过 TypeScript 编译和 Vite 生产构建；仅输出仓库既有的动态导入与 chunk
  体积告警；
- `npm run test:session-input`：本次新增的 Goal 完成、resume、steer、历史加载、连续 Goal、
  A 物理流承载 B 逻辑 Goal、旧 revision、新普通轮、普通 whole-turn/patch_segment 兼容用例
  全部通过；本次新增的三条竞态与恢复用例单独执行为 3 passed。整文件 122 项中 117 passed；
  其余 5 项为本次前置验证已存在的 forwarding-error、MoA disconnect 与历史 reconciliation
  测试失败，本补丁未修改对应分支。

未执行格式化或静态检查工具，符合仓库本地协作约束。

## 防错模式与资料同步

可复用约束：消息边界和会话生命周期必须分开；异步终态必须同时具备事件序号、request 归属和
陈旧快照屏障。该约束已通过本记录及对应回归测试固化，未改动现有 spec。

## 遗留与后续

本仓固定的独立 `agent-gateway` 在同 session 存在多个真正并行 owner stream 时，可能暂缓
单个 owner 的 processing=false；本修复的 Goal 专用 marker 可保证 Web UI 收口，但 Gateway
内部 busy 快照在该极端窗口仍可能暂存旧值，随后会被前端 settle barrier 屏蔽。该并发合并策略
不在本仓源码中，本次没有修改依赖版本。后续仍建议在 agent-gateway 中保存被暂缓的 false，
并在最后一个阻挡流退出后补发，再做跨仓竞态验证。
