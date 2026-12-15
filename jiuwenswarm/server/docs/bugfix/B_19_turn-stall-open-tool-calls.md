# 并行工具批里快工具先返回，长委派被回合 stall 看门狗提前掐断

文件名：`jiuwenswarm/server/docs/bugfix/B_19_turn-stall-open-tool-calls.md`。

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-15 |
| 严重程度 | 高：大输出场景（长篇写作、批量成文）整轮被误判失败，前端只看到通用服务异常 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/interface.py`、`jiuwenswarm/server/runtime/agent_adapter/turn_stall_guard.py` |
| 关联 spec | 无（看门狗口径原本只记在 `agents/harness/docs/bugfix/B_20_satisfied-tool-recall-turn-stall.md`） |
| 测试基线 | `tests/unit_tests/agentserver/test_turn_stall_guard.py` 20 passed；`tests/unit/agentserver/test_interface_chat_error.py`、`tests/unit_tests/agentserver/test_interface_interrupts.py`、`tests/unit_tests/agentserver/test_interface_session_runtime_cleanup.py` 16 passed |

## 现象与影响

大输出场景（#8395，“写一篇投资题材长篇小说，三部并行成文”）运行约 15 分钟后整轮失败。日志（2026-12-14，会话 `officeclaw_f6da…`）：

```text
15:22:41.343 chat.tool_result (todo)          # 并行批里唯一的快工具返回
15:32:41.838 ERROR turn stalled 600.0s without progress
             (hitl_waiting=False tool_in_flight=False); cancelling producer
15:32:41.849 chat.error  本轮长时间无进展，已自动停止。已生成的文件可正常使用。
```

同一请求 `request_summaries.jsonl` 为 `status=cancelled`，但被取消前的 600 秒内 LLM 调用 159 次、失败 0 次，工具调用 165 次、63 轮：生产者在正常工作，是三个 `task_tool` 子代理在并行写稿。`tool_stats.json` 收尾时 `open_calls` 里仍是这 3 个 `task_tool`。

影响面是所有“同一批并行工具里有长有短”的回合：长的是 `task_tool` 委派时最典型，但任何快工具先返回都会把仍在跑的长工具一起藏起来。

## 关联契约

看门狗的原始口径见 [[B_20]]（`agents/harness/docs/bugfix/`）：流未结束时连续 600s 无 chunk 取消生产者；工具执行期间（`chat.tool_call` / `chat.tool_update`）用 1800s。本次不改变“600s / 1800s”这两个配置值，只修正“工具是否在执行”的判定与委派期间的计时口径。

## 根因与修复决策

两层叠加，缺一层都不会误杀：

1. **父流在委派期间本来就没有帧**。`task_tool` 是一次性同步委派（`TaskTool.invoke → subagent.invoke`），子代理的流默认不回流父会话：镜像（`react.subagent_runtime.mirror_child_stream`）只挂在常驻 subagent runtime 的 `CompatibleSubagentControl` 上，`task_tool` 不经过它；flash 模式构建的 `FlashSubagentRail` 用默认 `enable_subagent_runtime=False`，即便部署开了 runtime，flash 侧仍只有 `task_tool`。父流静默是预期行为。
2. **看门狗把“工具在执行”记成了最后一帧的类型**。`tool_in_flight = frame_et in ("chat.tool_call", "chat.tool_update")`：同一并行批里 `todo` 先返回，`chat.tool_result` 一进来就把状态清成 False，仍在跑的 3 个 `task_tool` 不再被看见，阈值从工具的 1800s 盖回回合的 600s，到点取消生产者。

修复决策：

- 把看门狗的活动状态收进 `TurnStallGuard`：未闭合工具调用按集合记（`chat.tool_call` 与 `chat.tool_update` 按 `tool_call_id` 幂等入集合、`chat.tool_result` 按 id 出集合；id 缺失或与开启帧不一致时按工具名匹配、唯一未闭合调用兜底；id 兼容顶层/嵌套与 `tool_call_id`/`tool_id`/`toolCallId` 别名，仍无法配对时打 debug 并保留条目）。有未闭合调用就按工具阈值算。
- **委派在飞期间用有界的长阈值**：`DELEGATION_TOOL_NAMES = {task_tool, subagent_wait}` 在飞时改取 `delegation_timeout_seconds`（默认 7200s，须高于子代理 `completion_timeout`）。子调用自带完成超时（`subagent_executor/execution_timeout`），结束后父流收到 `chat.tool_result` 恢复推进；默认阈值不抢先于子寿限，同时保证结果帧丢失时看门狗不会整轮失效，仍能收成一次可诊断的 `TurnStalled`。
- **外来帧的 HITL 例外**：镜像回来的子流帧只续期、不参与父回合工具记账，但 HITL 事件（`chat.ask_user_question` / `plan.approval_required`）例外——子流弹出人工问询时父回合同样在等人，必须暂停计时；其它外来帧不得翻掉父回合已有的 HITL 等待。

拒绝的方案：

- **给 `task_tool` 也开镜像**：镜像实现在常驻 subagent runtime 的 control 上，`task_tool` 根本不经过；另做一套一次性委派的子流投影改动面远大于本问题，还会把子代理 token 级帧灌进父 socket。
- **只调大 `tool_timeout_seconds`**：不解决“最后一帧类型”的记法，任何长短混合的并行批仍会被提前掐断；父阈值仍是拍脑袋数字，没有对齐子调用寿限。
- **委派在飞期间完全不武装**：解武装依赖父流必然收到闭合的 `chat.tool_result`；一旦结果帧丢失（id 形状不匹配、适配器异常路径），看门狗会在剩余生命周期内永久失效，从“误杀”变成“漏杀且无日志”。改用有界的 `delegation_timeout_seconds`。

## 回归证据与适用范围

- 单测 `tests/unit_tests/agentserver/test_turn_stall_guard.py`（20 passed）：
  - 快工具结果不清掉长工具，阈值保持工具阈值；
  - `task_tool` 在飞时取 `delegation_timeout`（有界、仍武装），返回后恢复回合阈值；非法配置回落到工具阈值；
  - 普通工具在飞仍按工具阈值计时，超时仍触发 `TurnStalled`；
  - 只有 `chat.tool_update` 的流也保持工具阈值；重复进度帧幂等；进度帧只带 id 不带工具名时不覆盖已登记的委派名；
  - 结果帧 id 走嵌套/别名形状也能闭合；id 错配时按工具名闭合；无 id 无工具名但只有唯一未闭合调用时也可闭合，无法配对时不误关兄弟调用；
  - HITL 期间不武装；父回合与外来镜像帧的 HITL 语义分别覆盖；
  - 匿名 `tool_call` / `tool_result` 按开启顺序配对；
  - facade 端到端：`task_tool` + 快 `todo` 结果 + 600s 沉默不触发 `TurnStalled`；委派静默超过 `delegation_timeout` 仍触发；非委派工具沉默仍触发。
- 旧用例 `tests/unit/agentserver/test_interface_chat_error.py`、`test_interface_interrupts.py`、`test_interface_session_runtime_cleanup.py` 共 16 passed。
- 适用范围：本地 dev-stable 代码 + 2026-12-14 采集包日志复现路径；未在发布包上回归，重验条件是同 prompt 走 `task_tool` 并行委派且子代理运行超过 600s。

## 防错模式与资料同步

“工具在执行”必须按未闭合集合判定，不能按最后一帧类型——并行批里短工具的返回会把长工具藏起来。该模式已随本次改动落到 `turn_stall_guard.py` 的模块文档；[[B_20]] 的看门狗口径没有改，未另立 spec。

## 遗留与后续

- 前端文案：jiuwen 发出的 `chat.error`（`error_type=TurnStalled`）在 relay 侧没有分类，落到 `OA.05000090` 通用“服务异常”，用户看不到“本轮长时间无进展”的原文。属 relay-claw 的错误映射，需另开单。
- 日志轮转在事件循环内 gzip 压缩 5MB+ 文件（`LoopMonitor` 栈 `handler.py:doRollover`），会停摆约 2.5 秒，与本缺陷无关但同窗口可见。
- 同批还有一次 35 分 50 秒的失败（截图），采集包里没有对应会话数据，无法确认是否同一根因。
