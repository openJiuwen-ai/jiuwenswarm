---
id: B_20261202_1208_todo-progress-stuck
title: 对话结束后右侧「最近任务」进度条永久旋转：todo 终态无收敛写入点
type: B
author: ZHANgPP_
author_email: zhangpu161@163.com
designs: []
design_note: 依据会话轨迹（history.jsonl）、gateway 日志与前端源码定位；修复范围限定前端 todo 终态收敛与渲染门控。
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/stores/todoStore.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/features/todoTerminalSettle.ts
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/CompactTaskList.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/TaskPlanningPanel.tsx
  - jiuwenswarm/channels/web/frontend/tests/todoSettleRunning.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/todoTerminalSettle.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/todoTerminalSettleGuard.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/fixtures/todoTerminalSettleExports.ts
  - jiuwenswarm/channels/web/frontend/package.json
---

# 对话结束后右侧「最近任务」进度条永久旋转

## 现象

会话 `web_1a234dbaa5a_c9ab6900025e` 对话已经截止（气泡收尾、输入区恢复正常），
但右侧工具面板「最近任务」里的任务行 spinner 一直旋转，不随会话结束而停止。

## 根因

**一句话**：本轮被 `chat.error`（模型上游 `APIConnectionError`）异常终止，
最后一个 todo（`step2_search`）停在 `in_progress`；而 `todoStore` 的全部写入点
只有 `todo.updated` 帧与取消回执快照，**所有「轮次结束」的收尾路径都不收敛
todo 状态**，卡死的执行态任务在右侧面板永久渲染旋转 spinner。

证据链（运行时数据）：

1. 会话轨迹 `~/.jiuwenswarm/agent/sessions/web_1a234dbaa5a_c9ab6900025e/history.jsonl`：
   本轮在 `11:51:16.685` 以 `chat.error` 终止
   （`[181001] model call failed ... APIConnectionError: Connection error`），
   `chat.request_completed status=error`；
2. gateway 日志：最后一帧 `todo.updated` 在 `11:48:08.833`，此后再无 todo 帧；
   落盘文件 `todo.json` 中 `step2_search` 至今为 `in_progress`；
3. 后端状态干净：error 后 `11:51:17.647` 已发 `chat.processing_status`，
   `metadata.json` 为 `status: idle`——问题纯在前端消费侧。

前端缺陷拆解：

- 右侧面板「最近任务」（ToolPanel → TaskPlanningPanel → CompactTaskList）对
  `in_progress/planning/in_review`（折叠到 running 列，`shared.tsx`
  `TASK_STATUS_TO_COLUMN`）渲染 `<LoadingSpinner/>`（`animate-spin`），该图标
  **只看 `task.status`，不看会话是否活跃**；
- `chat.error` 处理器只关 reasoning/streaming/processing；`processing_status(false)`
  的统一清理块只收 thinking/reasoning/streaming/工具执行/压缩行；
  `settleLifecycleStoppedSession` 只结算工具调用——均不触碰 todos；
- 刷新页面同样复现：todo.json 落盘即为 `in_progress`。

## 修复

1. **终态收敛（主修）**：`todoStore` 新增 `settleRunningTodos(sessionId)`，
   把仍为 `in_progress` 的 todo 结算为 `cancelled`（completed/pending 不动，
   诚实反映「未开始」；下一轮 `todo.updated` 快照整体覆盖不留脏状态）。
2. **统一终态守卫（检视意见后收敛）**：新增 `features/todoTerminalSettle.ts`
   的 `settleTodosIfTurnEnded(sessionId, pauseGuard)`，把「本轮确实结束且
   不可续跑」的豁免条件收口为单一事实源：暂停态（isPaused）、暂停窗口标记
   （pauseGuard）、历史加载中、团队模式（任务板由 `progress_frozen` 机制冻结
   展示）、Goal 续跑中任一命中即不结算。接入五处终态路径，全部共用此口径：
   - `chat.processing_status(false)` 统一清理块；
   - `chat.error` 普通错误复位分支；
   - `chat.error` 转发流死亡特例分支（`terminalForwardError`，processing=false 可能永远不来）；
   - 心跳轮收口 `closeHeartbeatSessionState`；
   - `chat.interrupt_result` resume ack 确认无活跃任务（`has_active_task=false`）。
3. **暂停窗口标记**：`pauseSettleGuardRef`（`useWebSocket` 内 `Set<sessionId>`）
   弥补 pause ack 与终态帧之间的时序缺口——用户发起 pause 即落标记（此时
   `isPaused` 尚未由 ack 置位，而 team pause 的流可能先以 `processing_status(false)`
   收尾），防止可续跑任务被提前结算成 `cancelled`。清除时机：pause ack 失败、
   interrupt 请求异常、cancel ack（本轮终局，todo 由服务端快照结算）、resume ack
   成功、新的 `processing_status(true)` 到达。
4. **渲染兜底**：`CompactTaskList` 新增 `sessionActive` 入参（默认 `true` 保持其他
   调用方旧行为），会话不活跃时普通任务（非 workflow 镜像、非 `application:` 前缀）
   的运行列图标降级为静止等待图标，口径对齐 `taskProgress.hasRunningTask` 非 workflow
   分支；`TaskPlanningPanel` 四处调用全部传入真实 `sessionActive`。
5. 不改动 `taskProgress.ts` 对 `application:` 任务的无条件运行判定：插件任务
   （如视频生成）设计上可在会话空闲后续跑，属另一套生命周期，本次不动。

与上游在途/既有修复的关系：

- `ec18cf589`（fix(web): 会话取消后 Progress 子任务仍持续转圈）已为**取消路径**
  接入服务端 todo 快照结算（`chat.interrupt_result` cancel 分支 `setTodos`）；
  本修复覆盖其未涉及的其余终态路径（error / processing_status(false) / 心跳收口 /
  resume 确认），两者互补。中断路径的快照结算语义保持不变。
- `751165ccc`（fix(webui): 收尾 Worker 丢失后的团队运行展示）为团队任务板引入
  `progress_frozen` 冻结展示；本修复的 `sessionActive` 门控覆盖单 Agent 普通
  todo 行，渲染层口径与其对齐（冻结态 Pause 图标优先级最高）。

## 验证

- 新增 `npm run test:todo-terminal-settle`：19 用例全部通过：
  - `todoSettleRunning.test.mjs` 结算行为 4 例；
  - `todoTerminalSettle.test.mjs` 源码不变量锚定 8 例（守卫豁免条件、五处接入、
    禁止绕过守卫直连结算、暂停窗口标记生命周期、渲染门控）；
  - `todoTerminalSettleGuard.test.mjs` 终态守卫行为 7 例（经单一 fixture 打包
    共享 store 实例）：空闲放行 / isPaused 不结算 / 暂停窗口标记不结算与清除后
    放行 / 标记仅作用于目标会话 / 历史加载中不结算 / 团队模式不结算 / Goal
    续跑不结算；
- 回归：`npm run test:team-task-progress` 37 例、
  `npm run test:chat-terminal-reasoning-close` 4 例，全部通过；
- `npx tsc --noEmit -p tsconfig.json`：无错误；
- `tests/interruptTodoSync.test.mjs`：在修复前的本地基线（f0c75e4f9）上
  22 例全部通过；合入上游 f0c75e4f9..379f0f73f 后该套件存在**与本修复无关的
  既有失败**（22 例中 11-12 例失败）：上游 `751165ccc` 给 interrupt 处理器
  新增 `freezeTeamExecutionPresentation` 调用，但该测试的 VM 沙箱未提供此
  标识，handler 抛 `ReferenceError` 中断后续分支（已用提取 callback 比对+
  独立复现脚本证实：callback 字节级一致、纯上游基线同样失败，且其中
  「authoritative empty snapshot」用例在纯基线上时序 flaky）。此回归归属
  上游 `751165ccc`，建议由其作者补沙箱标识修复，本次不动。
- 端到端复跑：未执行（原始会话为模型上游断连的现场样本，已用轨迹数据 +
  终态路径不变量测试覆盖）。

## 遗留风险

- 会话长期停留在暂停态（用户暂停后既不恢复也不取消）时，运行中 todo 保持
  `in_progress`（暂停契约有意不结算）；resume ack 确认无活跃任务 / cancel 快照 /
  下一轮 `todo.updated` 会分别覆盖。
- workflow 镜像任务的行内图标仍由 run/phase 状态驱动，run 本身悬挂时仍会
  旋转（需 run 级终态收敛，属后端 run 生命周期问题，本次未涉及）。
