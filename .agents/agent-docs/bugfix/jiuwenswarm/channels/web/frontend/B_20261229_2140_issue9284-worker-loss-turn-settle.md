---
id: B_20261229_2140_issue9284-worker-loss-turn-settle
title: Worker 丢失后长程团队轮次永久停在处理中
type: B
author: 蒋先生
author_email: 1240991948@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/tests/webSocketStreamBoundary.test.mjs
designs: []
design_note: 无独立 D 设计；本次只在前端补齐 Worker 丢失这一终态的本地结算，依据现有运行时契约 docs/zh/runtime-worker-lifecycle.md 与 docs/zh/runtime-worker-team-recovery.md。
---

# Worker 丢失后长程团队轮次永久停在处理中修复记录

## 现象与影响

#9284（镜像 GitHub #17771，环境 `20261229exe`，严重）：长程团队任务执行中报
`错误: runtime worker closed`，会话既未停止也未正常拉起。截图证据：

- 输入框仍显示「集群模式处理中，输入新消息会并行执行...」，右侧仍是停止按钮，
  说明前端仍认为该轮 in-flight；
- 团队看板成员停在 `bash` / `view_task` 调用处，无恢复迹象，也没有
  「恢复中 / 恢复失败」终态；
- 会话由 `heartbeat-tick` 驱动已连续运行 6 小时以上。

影响面是所有在 Worker 异常退出时正处于处理中、且前端没有本轮 `request_id`
归属的会话：刷新后由快照恢复处理中态的会话、心跳/定时轮、以及自身查询超时
触发 `runtime worker closed` 的请求。用户无法判断任务是否还活着，只能整页刷新。

## 关联设计与当前契约

无独立 D 方案，依据现有运行时契约：

- `docs/zh/runtime-worker-lifecycle.md`：Worker 失败后由 supervisor 结算未完成
  请求，前端只保证失败提示保留，「被中断的请求会自动续跑」不是承诺。
- `docs/zh/runtime-worker-team-recovery.md`：团队会话收到
  `WORKER_CLOSED`/`WORKER_UNSTABLE` 应「收尾聊天及 Leader 流、冻结运行任务」，
  运行任务记 `progress_frozen_reason=runtime_unavailable`；自动续跑由持久恢复
  意图 + `TeamRecoveryService` 冷恢复负责。
- `jiuwenswarm/server/supervisor/runtime_supervisor.py`：`_emit_error` 只下发
  `chat.error(ok=false, code=WORKER_CLOSED|WORKER_UNSTABLE)`，不附带
  `processing_status`。

缺口在于契约把「收尾」写成了前端职责，但没定义 Worker 已死、committed 状态帧
永远不会再来时由谁终结处理中态。本次修复只补这一条，不改契约文字。

## 根因与修复决策

根因：前端处理中态只有一种权威来源——committed 状态帧
（`chat.processing_status` 带 `runtime_state_revision`）或 `runtime.snapshot`；
`chat.error` 处理器只封口渲染（`flushPendingStreamDelta` + `stopStreaming`），
不清 `isProcessing`。拥有该轮的 Worker 已经不存在，这两类帧都不再产生，处理中态
永久残留，表现为「任务未停止」。

第二个根因：`freezeTeamExecutionPresentation` 只在
`currentRequestId === errorRequestId` 时执行。刷新后由快照恢复的处理中态、心跳轮
在内存里没有 `request_id` 归属，于是连团队呈现也不冻结，任务看着仍在跑。

修复决策：

- 新增 `settleWorkerLostTurn(sessionId)`，按中断确认（cancel/pause ack）同一口径
  本地结算：停流、关思考、`setProcessing(false)`、`markInterruptSettled` 立屏障
  （防死亡代滞后快照重新点亮）、`clearOrganizationRequests` 清组织/专家活跃请求
  （否则「集群模式处理中」仍挂着）、回写 `is_processing=false` 与会话列表、
  结算 todo。
- `chat.error` 的冻结条件改为 `workerLossOwnsTurn`：`code ∈ {WORKER_CLOSED,
  WORKER_UNSTABLE}`、非回放帧、且 `currentRequestId` 为空或等于本次错误的
  `request_id`。为空即无归属，Worker 丢失对同一会话的这一轮同样是终态。
- 保留原保护：`currentRequestId` 存在且与错误 `request_id` 不同时仍早退
  （既有用例 `Team ordinary round errors and older Worker errors do not stop a
  newer live request`），迟到错误不能收尾更新的轮次。
- 考虑过让 supervisor 补发合成 `processing_status(false)`：被否，前端只接受带
  `runtime_state_revision` 的 committed 帧，Front 侧无法安全伪造 Worker 拥有的
  版本号，强行放行会破坏「只有 committed 帧结算」的现有不变量。
- 不改 supervisor/gateway 的错误码与推送时机，不改团队任务状态机（任务仍按原
  口径冻结为 `runtime_unavailable`）。

## 回归证据与适用范围

新增用例 `Worker loss settles a restored team turn that carries no request id`
（`tests/webSocketStreamBoundary.test.mjs`）：模拟刷新后仅有快照处理中态、无
`request_id` 归属，收到 `WORKER_CLOSED` 后断言 `isProcessing`/`isThinking` 归零、
无流式残留、团队呈现冻结、错误提示照常保留。

既有用例覆盖有归属时的结算与跨会话隔离：`Team WORKER_CLOSED/WORKER_UNSTABLE
settles all presentation while preserving unfinished history`。

**未验证事实**：本机 6 次 `npm ci` 均被系统以
`EPERM mkdir node_modules/...` 拒绝（repo、`%TEMP%`、`.cache` 三处路径与
`--ignore-scripts` 都试过），用例**尚未实际执行**。重验条件：在可正常安装依赖的
环境或 CI 上执行

```bash
cd jiuwenswarm/channels/web/frontend
npm ci && node --test tests/webSocketStreamBoundary.test.mjs
```

适用范围：个人版与企业版 Web 前端，team 与 agent 两种模式（结算逻辑不分模式，
冻结仍是 team 专属）。不覆盖：后端「无可用 Worker 时发布终态」与
`TeamRecoveryService` 3 次失败转 `recovery_failed` 的呈现细节。

## 防错模式与资料同步

可复用模式：**凡是「唯一权威状态帧由已销毁进程产生」的终态，必须有等价的本地
终结路径，并用 interruptSettled 屏障阻止滞后快照回光**。本次未新增 AGENTS/spec
条目——`docs/zh/runtime-worker-team-recovery.md` 已定义冻结语义，缺的是实现而非
新约束；风险点由新增用例锁定。若后续再出现同类「终态依赖存活进程」缺陷，再考虑
在前端 AGENTS 中提炼为显式规则。

## 遗留与后续

- 后端兜底未做：supervisor 进入 FATAL（重启预算耗尽）时浏览器只收到
  `chat.error`，没有「恢复失败」终态事件。入口：
  `jiuwenswarm/server/supervisor/runtime_supervisor.py` 的失败结算路径。
- `TeamRecoveryService` 3 次重试后转 `recovery_failed` 的提示是否在所有入口
  （`runtime.snapshot`、`team.recovery`）都能到达前端，未做端到端验证。
- 上述两条需在拿到现场环境日志后确认，再决定是否另开缺陷记录。
