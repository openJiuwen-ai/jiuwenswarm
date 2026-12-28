# 电脑休眠超过回合阈值，唤醒后回合 stall 看门狗误取消在途回合

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-28 |
| 严重程度 | 高：Windows 上任务执行中休眠超过 `timeout_seconds`（默认 600s），唤醒后任务必然被取消 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/turn_stall_guard.py`、`jiuwenswarm/server/runtime/agent_adapter/interface.py` |
| 测试基线 | `tests/unit_tests/agentserver/test_turn_stall_guard.py` 26 passed；同目录 `test_interface_interrupts.py`、`test_interface_session_runtime_cleanup.py`、`test_interface_deep_stream_outbound.py` 与 `tests/unit/agentserver/test_interface_chat_error.py` 55 passed |
| 关联 spec | 无（契约未变：`execution_guard.turn_stall.*` 配置键、阈值与 `TurnStalled` 语义均不变） |

## 现象

任务执行中让 Windows 休眠约 17 分钟再唤醒。唤醒后整轮立即失败，前端显示「服务异常 本次请求未能完成」。
日志（2026-12-28，会话 `hitl...`）：

```text
[LoopMonitor] 事件循环停摆 ~1025s
[JiuWenSwarm] turn stalled 600.0s without progress (hitl_waiting=False tool_in_flight=False); cancelling producer
team_helpers: event stream cancelled / 流式任务被取消 / run_stream_task finished
随后 3 个在途 LLM 调用报 LLM stream timeout，会话写入 chat.error（error_type=TurnStalled）
```

`turn stalled` 比 `[LoopMonitor]` 的停摆判定还早约 0.04s 触发。

## 根因

回合看门狗用 `time.monotonic()` 累计「距最后一帧的秒数」（`TurnStallGuard.elapsed()`），默认 600s 判定
`TurnStalled` 并取消生产者。Windows 的 `time.monotonic` 包含休眠时间：休眠期间进程冻结、没有任何帧，
唤醒后第一拍消费者循环（`asyncio.wait_for(..., timeout=0.1)` 的 `TimeoutError` 分支）看到
`elapsed() >= 600`，立即取消回合。

进程级 watchdog 早已按「进程在运行、心跳不动」的时长判死（[[B_19_loop-watchdog-host-suspend]]，
`_AwakeStallClock`），回合级看门狗没有同步。

把阈值临时调到 86400 后再做一次休眠测试：唤醒后回合未被取消，在途 LLM 调用报流超时后数秒内由重试
机制恢复并继续推进。说明生产者本身能在唤醒后恢复，误取消是唯一阻断点。

## 决策

在 `TurnStallGuard` 增加 `note_idle_tick()`，消费者循环每轮判定超时前调用，收到帧时也检查等待队列期间是否休眠。

- 比较本拍与上一拍的墙钟差和进程 CPU 时间差（`time.process_time`）。二者之差 ≥ `HOST_SUSPEND_GAP_SECONDS`
  （30s）即判定宿主休眠过：进程没在运行就不耗 CPU，而墙钟照走。此时把计时起点挪到当前时刻，并打一条
  INFO 日志。
- 每帧输出把比较基线带到当前时刻：帧之后紧接着休眠同样能识别；唤醒后的帧不会被按休眠前那一拍再报一次。
- DeepResearch 的静默起点取原产物心跳（无心跳时取工具开启时间）和最近唤醒时间中较晚的一项。普通父流帧不为研究续期。
- 唤醒后进程在运行却仍无帧（等网络、等锁、生产者卡死）照常累计，到点仍收成 `TurnStalled`。

唤醒后在途 LLM 调用的超时重试见 [Harness 休眠恢复说明](../../../agents/harness/docs/bugfix/B_40_llm-timeout-host-suspend-retry.md)。

## 拒绝的方案

- **沿用 `_AwakeStallClock` 的逐拍累计（每拍最多计一个周期）**：回合看门狗的时钟可注入、单测直接断言
  `elapsed()`，改成逐拍累计要重写现有计时口径；且消费者循环被同步阻塞几十秒时逐拍累计同样会少计，
  不如直接识别休眠。
- **只看墙钟差，不看 CPU 时间**：事件循环被 CPU 密集工作占住时，进程确实在运行，不该重置。
- **读取宿主的 suspend/resume 标记**：[[B_19_loop-watchdog-host-suspend]] 已否决，事件写出时间不可靠。
- **调大 `timeout_seconds`**：休眠时长没有上限，且会让真卡顿的判定一起变慢。
- **唤醒后提示用户手动继续**：在途任务本可自动恢复，让用户手动续跑是多余的打断。

## 验证

- 单测 `tests/unit_tests/agentserver/test_turn_stall_guard.py`：
  - 休眠 8 小时后 `elapsed()` 归零；唤醒后 601s 无帧仍判 stall；
  - 等网络 / 等锁的静默（墙钟逐拍推进、CPU 不动）累计到 600s，不被当成休眠；
  - CPU 密集阻塞 600s（墙钟与 CPU 同步增长）不重置计时；
  - 帧之后紧接着休眠仍能识别，之后的帧把基线带到现在；
  - facade 端到端：首帧后休眠 1 小时，0.2s 后来的帧不被 0.5s 阈值掐断，回合正常收到 `chat.final`；
    首帧后休眠 1 小时、随后生产者真的无进展，仍收到一条 `TurnStalled`。
- 真实休眠：修复前复现 2 次，均被误取消；修复后未在真实休眠的机器上验证。

## 已知遗留

- 事件循环被同步阻塞 30s 以上（非休眠）也会被识别为休眠并重置计时，回合看门狗推迟一个阈值周期。
  阻塞 120s 以上由进程级 watchdog 处理。
- 成员（teammate）侧在途 LLM 调用唤醒后的恢复路径未实机覆盖；组长侧已观察到自动重试恢复。
