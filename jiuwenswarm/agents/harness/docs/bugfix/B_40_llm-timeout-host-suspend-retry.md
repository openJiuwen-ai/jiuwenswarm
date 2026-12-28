# 宿主休眠唤醒后首包超时不重试，整轮任务终态失败（OA.08000030）

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_40 / llm-timeout-host-suspend-retry |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/llm_retry_notify_rail.py`（`_suspend_clocks` / `before_model_call` / `on_model_exception`） |
| 归档日期 | 2026-12-28 |
| 测试基线 | `tests/unit_tests/agentserver/test_model_timeout_delivery.py` + `tests/unit_tests/agents/harness/common/rails/` 382 passed |

## 现象与影响

Windows 上团队任务执行中让宿主休眠约 19 分钟再唤醒。唤醒后 1 秒内 4 个在途模型流全部报
`LLM stream timeout`，其中 2 个 `stage=first_chunk, chunk_count=0, first_chunk_elapsed=1159.34s`，
2 个 `stage=idle_chunk, chunk_count=216 / 416, idle_elapsed≈1158.5s`。团队随即收尾：

```text
team.log  DeepAgent round failed (code=181001, attempts=0): [181001] model call failed, reason: LLM stream timeout: stream frame timeout: stage=first_chunk, timeout=180.0s, chunk_count=0, first_chunk_elapsed=1159.34s, ...
```

relay-claw 把 `llm_first_chunk_timeout` 映射为 OA.08000030，错误文本命中 `LLM stream timeout` 后显示
「模型流式响应超时。稍后重试。」。这 4 个流是 11:55:01–11:55:06 发起的，11:55:07 即进入休眠，
实际只等了模型几秒。

## 根因

- agent-core `Model.stream` 的帧超时用 `asyncio.timeout` 加单调时钟。Windows 的 `time.monotonic` 包含
  休眠时间，唤醒时所有在途流的 180s 计时器都已过期。
- 重试轨规定首包超时只要 `first_chunk_deadline_reached`（上报的已等待时长 ≥ 超时阈值）就不重试，
  并写出 `llm_first_chunk_timeout` 终态错误帧。该规则的前提是「这 180s 确实花在等模型上」，而这里
  等满的是休眠。
- 已出内容阶段（`idle_chunk`）的超时本来就重试，但团队里任一成员终态失败即触发整队收尾，
  其它成员的重试来不及完成。回合看门狗的同类问题见 server 模块 B_26 `turn-stall-host-suspend`。

## 决策

在 `NotifyingLLMRetryRail` 用操作系统的成对时钟识别一通模型调用期间是否发生过宿主休眠。
休眠期间「含休眠的墙钟」照走、「不含休眠的清醒时钟」停住，两者的差值之差就是休眠时长：

- `before_model_call` 记下 `_suspend_clocks()` 返回的 `(墙钟, 清醒时钟)`。各平台来源：
  - Windows：`time.monotonic`（QPC，含休眠）与 `QueryUnbiasedInterruptTime`（100ns 刻度，不含休眠）；
  - Linux：`CLOCK_BOOTTIME`（含休眠）与 `CLOCK_MONOTONIC`（不含休眠）；
  - 其它平台返回 `None`。
- `_host_suspended_seconds` 用 `(墙钟差) - (清醒时钟差)` 得到这通调用期间的休眠时长，下限为 0。
- 休眠 ≥ 30s（`_HOST_SUSPEND_GAP_SECONDS`，与 `turn_stall_guard` 同口径）时，超时不再套用
  「首包等满不重试」规则，照常走重试；休眠时长也不计入 `cumulative_wait_seconds`。
- 平台不支持或休眠不足 30s 时，行为与原来完全一致。

注意 Linux 的 `time.monotonic` 就是 `CLOCK_MONOTONIC`，不含休眠，不能当墙钟用。首版曾把 Linux
分支写成 `CLOCK_MONOTONIC - CLOCK_BOOTTIME`，结果 Linux 上任何 ≥30s 的正常等待都会被判成休眠，
真实首包超时被改成重试；经检视指出后改为上述成对采样，并由按平台打桩系统时钟接口的单测守住。

## 拒绝的方案

- **整通调用的「墙钟差减进程 CPU 时间」**：进程等网络响应时本来就不耗 CPU，真实的 180s 首包等待
  会被误判成休眠，真实的首包超时也会被重试。看门狗能用这个口径是因为它每 0.1s 采样一拍。
- **复用回合看门狗 / LoopMonitor 的停摆事件**：它们只在前端消费者循环里采样，判定结果与模型
  超时回调在唤醒后同一轮事件循环里的触发顺序不确定，且 harness 需要反向依赖 server 模块。
- **在 agent-core 里让帧超时剔除休眠时长**：根因层面的修法，但属于跨仓契约变更（超时语义与
  `error_details` 字段），需要 agent-core 发版并刷新依赖；host 侧修复即可覆盖本问题。
- **放开「首包等满不重试」规则**：模型服务确实长时间不回首包时，重试只会再等一轮，保留原规则。

## 验证

单测 `tests/unit_tests/agentserver/test_model_timeout_delivery.py`。用例只打桩各平台的系统时钟接口
（Windows 的 `ctypes.windll.kernel32.QueryUnbiasedInterruptTime`、Linux 的
`time.clock_gettime`），`_suspend_clocks` 与 `_host_suspended_seconds` 走真实实现，并在
Windows、Linux 两个平台分支上各跑一遍：

- 休眠时长 = 墙钟差减清醒时钟差：休眠 1158.94s 得 1158.94，无休眠等待 180.02s 得 0，时钟抖动不产生负数；
- 首包 / 已出内容阶段超时，调用期间休眠 1159s → 发起重试，只写 `retry_notification`，不写终态错误帧；
- 真实等待 180s（两个时钟同步推进）→ 仍不重试，行为不变；
- 休眠 20s（低于阈值）→ 仍不重试；
- 平台不支持清醒时钟 → 仍不重试；
- 休眠导致的重试用尽后 → 仍写 `llm_first_chunk_timeout` 终态帧，`cumulative_wait_seconds` 不含休眠时长。

本机 Windows 实测：`time.monotonic()` 与 `QueryUnbiasedInterruptTime` 相差 1173s，与当日一次休眠
时长吻合，确认该时钟不计入休眠。

## 已知遗留

- 修复后未在真实休眠 + 团队模式下实机验证续跑；首包超时的成员发起重试后团队运行时是否仍会
  收尾，需实机确认。
- macOS 没有对应的清醒时钟，休眠唤醒后仍按原规则终态失败。
- agent-core 上报的 `elapsed_seconds` 仍包含休眠时长，只是 host 侧不再据此判定。
