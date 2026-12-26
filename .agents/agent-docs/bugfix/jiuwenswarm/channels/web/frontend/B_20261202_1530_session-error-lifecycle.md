---
id: B_20261202_1530_session-error-lifecycle
title: 会话条目红叹号在任务成功收尾后不消失——会话级错误的四处收尾清理修复
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/scripts/test-session-error-lifecycle.mjs
  - jiuwenswarm/channels/web/frontend/tests/sessionErrorLifecycle.test.mjs
designs: []
design_note: 前端展示层缺陷修复，复用现有 setSessionError / sidebar indicator 数据链；无独立设计文档。
---

# 会话条目红叹号在任务成功收尾后不消失——会话级错误的四处收尾清理修复

## 现象与影响

会话在某一轮报错（如模型调用失败）后，侧栏会话条目出现红色感叹号；即使该会话随后
正常完成一轮对话（chat.final + processing_status=false 完整收尾），红叹号仍然挂在
条目上：

- 用户看到成功完成的会话仍带错误标记，误以为上一轮的失败还没有恢复，或当前回答
  不可信。
- 对「报错后不再发起下一轮」的会话（看完回答就关掉），红叹号永久残留——runtime.error
  唯一的清理时机是下一轮 processing_status(true)，没有下一轮就没有清理。
- 时间线上的误导是双重的：收尾成功时看起来像失败，下一轮开始时红叹号又突然消失，
  中间的错误无处归因。

## 关联设计与当前契约

会话级错误的数据链：

- `chat.error` 事件 → `setSessionError(sessionId, message)` 写入 chatStore 的
  `runtime.error`；写点唯一（useWebSocket 的 chat.error 处理器），清理点只有
  chatStore `setProcessing` 的 `...(status ? { error: null } : {})`——即下一轮
  processing_status(true) 时顺带清空。
- 侧栏会话条目（ConversationSidebar）按 `runtime?.error || runtime?.executionError`
  渲染 error indicator（CircleAlert 红叹号）；presentation 层按同样条件把会话标为
  failed。
- `executionError` 已有独立的收尾清理（chat.final 主收尾、crossSession 分支、
  harness.session_finished 终态兜底）；`error` 没有对应的收尾清理，两者生命周期
  不对齐是本次缺陷的直接来源。

无独立设计文档；行为契约是「红叹号表示当前会话的最新一轮是否出错」，本次修复使
实现与该语义一致。

## 根因与修复决策

根因：`runtime.error` 只写不收——四个「一轮真正结束」的事件点都缺会话级错误清理：

1. chat.final 主收尾（非回放、非历史加载态）；
2. chat.final crossSession 分支（executionError 在此清理，error 没有）；
3. chat.processing_status(false) 实时帧（一轮真正结束的信号）；
4. harness.session_finished 终态（此后不再有 processing_status(true) 来救）。

修复决策（写入成对、清理也成对——四个收尾点全部补齐，与 executionError 既有清理对齐）：

1. chat.final 主收尾补 `setSessionError(sessionId, null)`（既有 `!isLoadingHistory`
   守卫内与 `setExecutionError` 并列；晚于 final 的 chat.error 仍会重新写入）。
2. chat.final crossSession 分支补 `setSessionError(sessionId, null)`。
3. chat.processing_status(false) 实时帧带 `!replayed` 守卫，**成对**清
   `setExecutionError` + `setSessionError`：两个字段由同一渲染判据
   （`error || executionError`）消费，写点（chat.error / execution.error）成对写入，
   清理也必须成对——错误轮可能没有 chat.final（team 抑制 final、错误即终态），
   此处是无 final 路径唯一的收尾清理点，只清 error 会让 executionError 继续顶着
   红叹号（检视 P2 修正项）。回放的 idle 事件可能属于更早的轮次，不参与实时清理。
4. harness.session_finished 终态兜底补 `setSessionError(sessionId, null)`（既有
   `setExecutionError` 旁并列；此后不再有 processing_status(true) 来救）。
5. 不改 chat.error / execution.error 写入逻辑，不改侧栏渲染条件——红叹号在错误
   发生时仍即时出现，语义不变。

## 回归证据与适用范围

- 新增 `tests/sessionErrorLifecycle.test.mjs`（4 用例，每用例独立挂载 hook，不依赖
  跨用例残留的 handler），经 `scripts/test-session-error-lifecycle.mjs` 以 esbuild
  splitting bundle 挂载 useWebSocket 真实事件处理链（webClient stub 捕获 on() 回调，
  手动 fire 事件）。断言对齐侧栏真实判据 `error || executionError`，两字段成对断言：
  1. chat.error 成对写入两字段 → chat.final 成对清除 → 晚到错误仍保留；
  2. processing_status(false) 的 replayed 帧不清、实时帧成对清（覆盖无 chat.final
     的错误轮收尾路径）；
  3. harness.session_finished 终态兜底成对清除；
  4. chat.final 的 crossSession 分支收尾清除目标会话错误（sessionId ≠
     activeSessionId）。
  `npm run test:session-error-lifecycle`：基线 0 pass / 3 fail，修复后 3 pass / 0 fail
  （红绿双向）。另有定向红证：临时撤掉 processing_status(false) 分支的
  `setExecutionError(null)`（单边清理形态），用例 2 立即转红——复合断言可抓到
  收尾点只清一个字段的回归；临时撤掉 chat.final crossSession 分支的成对清理，
  用例 4 立即转红（其余 3 用例不受影响，证明清理点各自有测试钉住）。
- `npm run build` 通过（TypeScript 编译 + Vite 构建）；`npx tsc --noEmit` EXIT=0。
- 浏览器端到端复现（mock Gateway，`MOCK_ERROR_LIFECYCLE=1` 推
  processing(true)→chat.error→chat.final→processing(false) 完整序列，CDP 驱动
  landing 发送）：基线收尾后侧栏条目红叹号残留（截图标注），修复后同一序列下
  错误气泡正常渲染、条目无红叹号。
- 未验证：真实 Gateway 下的完整联调（依赖服务端环境）；团队/harness 模式的
  crossSession 分支仅单测覆盖。

## 防错模式与资料同步

- 成对状态必须成对收尾：`executionError` 有收尾清理而 `error` 没有，说明新增
  runtime 字段时要在全部终态点对齐生命周期，不能只对齐写点。
- 「下一轮才清」的惰性清理对会话类 UI 不足够：终态（session_finished）之后没有
  下一轮，清理必须挂在收尾事件本身。
- 回放/历史路径与实时路径要区分：同一事件在回放语义下不代表当前轮次，清理动作
  需要 replay 守卫。

## 遗留与后续

- 错误是否区分 is_fatal / 是否折叠展示历史错误，属产品语义取舍，未并入本修复。
- processing_status(false) 回放帧若紧跟实时 final 到达（时序交错），清理依赖
  final 分支先行；未发现实际交错场景，保持现状观察。
