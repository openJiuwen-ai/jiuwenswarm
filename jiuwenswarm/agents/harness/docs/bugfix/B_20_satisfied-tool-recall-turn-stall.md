# 已满足工具重复调用烧尽迭代导致回合无终态

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 日期 | 2026-12-12 |
| 关联 | [[S_08]] N12；配套 facade `turn_stall`（`jiuwenswarm/server/runtime/agent_adapter/interface.py`） |

## 现象

文件类交付回合在产物已成功投递后，模型仍反复调用同一个 `send_file_to_user`（同路径、同参数）：

- 第 1 次成功投递（`chat.file delivered`）；
- 第 2、3 次被会话级去重命中（`[SendFileToolkit] skip duplicate send`），返回"文件已发送过"的良性文本；
- 模型没有产出正文与结束信号，前端长时间停留在"任务执行中"；
- 进程在模型调用中途被关闭/挂住时，日志无 `run_stream_task finished`，也没有 `chat.final` / 终态帧。

## 根因

四层叠加，缺一层都不至于"永久执行中"：

1. **去重结果是良性成功文本**：`send_file_to_user` 的跳过分支既不带 `[ERROR]:`，也不带不可重试契约，`ToolResultErrorDetector` 判不出失败，`unknown_tool_repeat` 不生效。
2. **两条快停链都看不到它**：`tool_failure_loop` 只统计失败；`terminal_result_loop`（本次新增）此前不存在。`CircuitBreakerRail` 默认关闭（N1），`agent_ras.repeat_tool` 的阈值（10）远高于本次 2~3 次调用。
3. **终态门禁挂在流结束上**：facade 的 `is_complete` 与 adapter 合成的 `chat.final` 都以 `interaction_stream` 正常结束为前提；没有墙钟看门狗，流不结束就永远不发终态。
4. **进程被杀时进程内无解**：需要 relay/桌面端在流消失时本地收尾，属另一侧改动。

## 修复口径

- **终态契约**：新增 `jiuwenswarm.terminal.v1`（`tool_result_contract.py`）；`send_file_to_user` 的"全部去重跳过"分支返回该契约，消息明确"无需再次调用、直接输出总结"，并保留可下载链接。
- **终态结果快停**：`ProgressiveToolRail.after_tool_call` 新增 `terminal_result_loop`（默认开，阈值 2）。同一工具 + 同参数 + 同终态结果跨 ReAct 迭代再次命中即 `request_force_finish`；同迭代并行批只计 1 次（`ctx.inputs.react_iteration`，回退 `ctx.extra["_react_iteration"]`）；tripped 幂等；fail-open。计数按会话挂在 rail 实例上、`before_invoke` 清空——`ctx.extra` 是 per-call 副本，跨迭代累计必须放在实例侧（见"验证"）。
- **回合 stall 看门狗**：facade 消费者在流未结束时，连续 600s 无 chunk 即取消生产者、补发 `chat.error`（`TurnStalled`）与终态；工具执行期间（`chat.tool_call` / `chat.tool_update` 均视为在执行）用 1800s 阈值；HITL（`chat.ask_user_question` / `plan.approval_required`）等待期间暂停计时。
- **正文落库**：stall 收尾前调用 `_persist_pending_final_text()`，与既有 error 终态一致，避免刷新/IM 恢复时半截正文消失。
- **文案双语**：`turn_stalled_fallback_text(lang)` 按 `preferred_language` 输出中/英文，历史与出站帧共用同一取值。

## 验证

- 单测：
  - `test_progressive_tool_rail_failure_loop.py`：4 条 terminal 用例（同迭代批合并、非终态忽略、阈值 + 幂等、关闭开关）。
  - `test_send_file_session_dedup.py`：去重跳过返回终态契约与可下载链接。
  - interface 回归：`test_interface_chat_error.py` / `test_interface_session_runtime_cleanup.py`。
- 行为探针：第 1 次不触发、同迭代并行批不触发、跨迭代第 2 次触发一次 force-finish；普通成功文本 / 不同参数 / 非契约文本均不触发。
- 日志信号：`terminal tool result loop: tool=send_file_to_user count=2`；stall 时 `turn stalled ... cancelling producer`。
- 本地端到端（假 OpenAI 模型 + 隔离 AgentServer/Gateway + Web HTTP SSE）：
  - `normal`：1 次 `chat.tool_call` + 1 次 `chat.file` + `chat.final`；
  - `terminal-loop`：3 次调用（1 成功 + 2 终态去重），第 2 次终态结果即 force-finish，护栏正文随 `chat.delta` 下发，`chat.final` 到位；
  - `stall-text` / `stall-model`：`chat.error`（`TurnStalled`）+ 中/英文案；stall 前已流出的正文在 `history.json` 中保留；
  - `hitl`：`chat.ask_user_question` 后挂起 18s 不触发 stall。
  - 该轮验证暴露并修正了一处实现偏差：计数最初写在 `ctx.extra`，而 agent-core 每个工具调用新建 context，跨迭代累计失效（实测 count 恒为 1）；改为按会话挂在 rail 实例后护栏按预期触发。
- 真实 case：12-08 `send_file_to_user` 连续 3 次（1 成功 + 2 跳过）回归，修复后第 2 次跳过即收轮，不再进入后续模型调用。

## 后续项（本版本未发）

- relay/桌面端"流消失"本地收尾：覆盖进程整体被杀的场景，需按 relay-claw 的重复工具调用兜底方案另行评估。
- 去重状态与模型上下文不一致的根因排查：复用旧工作环境时，服务端 session 认为"已发送"，模型上下文可能已被压缩丢失该历史；终态契约是对该不一致的兜底，不是根因修复。
