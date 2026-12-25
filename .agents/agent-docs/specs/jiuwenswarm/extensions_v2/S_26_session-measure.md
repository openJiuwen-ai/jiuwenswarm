---
id: S_26_session-measure
title: session.measure / ops.session.measure 会话用量变化通知契约
type: S
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
files:
  - jiuwenswarm/extensions_v2/event_types/session_measure.py
  - jiuwenswarm/extensions_v2/event_handlers/session_measure.py
  - jiuwenswarm/extensions_v2/handler_ops/session_ops.py
  - jiuwenswarm/extensions_v2/session_measure/service.py
  - jiuwenswarm/extensions_v2/event_types/context_usage.py
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/bootstrap.py
---

# session.measure / ops.session.measure

## 1. 范围与事实来源

会话用量快照提交后，`session.measure` 仅在首次取得可用窗口读数，或已占用 Token 数、窗口容量、占用百分比发生变化时派发。`await ops.session.measure()` 是当前 Handler 检查绑定会话的无参异步方法。平台负责取值。检查不调用模型、不写历史、不压缩上下文。

宿主在 Deep Adapter 和 Team leader 现有的 `notify_context_usage` 入口接收快照。测量服务调用 `query_views.read_session_query("session.usage", {}, context)`，仅取其 `context`。自动测量直接使用绑定快照，无需读取主历史。显式检查未绑定用量快照时，沿用 `read_session_usage` 从已提交历史获取窗口的逻辑。两个入口均不调用 `session.turns`。

平台接受快照后在内存中保存比较基线，再派发 `session.measure`。通知失败不会回滚读数。请求明细只附在自动通知上，不参与比较。

## 2. 输入输出与字段

Event 输入为平台提供的只读 Mapping。插件直接用 `event.event_input["context_tokens"]` 读取窗口已用量。

| 字段 | 类型 / 出现条件 | 含义与约束 |
| --- | --- | --- |
| context_tokens | 非负有限 number 或 null，必有 | 当前上下文窗口已占用的输入 Token 数，含缓存命中部分。无权威读数时为 null，实际空窗口为 0 |
| context_window_tokens | number 或 null，必有 | 当前窗口容量。优先取原生入口的值，缺失时取用量快照的 window |
| usage_percent | number 或 null，必有 | 占用百分数，保留原生精度和真实零值。原生值缺失时用同一容量下的快照百分数 |
| changed | 非空数组 | 固定为 `["context"]`，代表窗口首次可用或有变化 |

自动通知和主动检查产生的通知都使用顶层 `context_tokens`、`context_window_tokens` 和 `usage_percent`。`changed` 中的 `"context"` 标识窗口变化，通知中没有 `context` 对象。单独查询 `ops.session.usage()` 仍返回 `context.tokens`、`context.window` 和 `context.percent`。

Deep 或 Team 主 Agent 自动通知时，输入顶层同时提供下列本次请求字段。主动调用 `ops.session.measure()` 只检查会话读数，不附带这组字段，避免把历史摘要误认为当前请求。插件可用 `event.event_input.get("request_id")` 判断。字段只供通知使用，不写入比较记录。

| 字段 | 类型 | 来源与含义 |
| --- | --- | --- |
| session_id | str | 与 `ops.session_context.session_id` 相同的宿主会话 ID |
| request_id | str | 外层请求 ID。Team 一轮内多个模型调用共用此轮的 ID |
| input_tokens、output_tokens、total_tokens | number 或 null | 本次输入、输出和报告总量。Team 只汇总与主 Agent 窗口配对成功的模型调用 |
| cache_tokens | number 或 null | 本次命中的输入 Token 数。无缓存读数时为 null，实际报告零命中时为 0 |
| cache_hit_rate | str 或 null | 缓存命中数除以正的输入数，保留一位小数和百分号，如 `25.0%`。缺少读数或分母为零时为 null |
| model | str 或 null | Deep 汇总中的模型名或 Team 最后一次配对的主 Agent 模型名 |

CORE 回显 `{"changed":["context"]}`。Ops 在有变化时返回相同结构，无变化或没有有效窗口读数时返回 `{"changed":[]}`。空列表不会触发事件。每次返回独立的字典和列表。

字段示例、填写来源、完整链路、用户示例和获取规则见 [F_20261214_1720_session-measure](../../../feature-impl/F_20261214_1720_session-measure.md)。

## 3. 变化、并发与生命周期

仅有 USER 或 BUILTIN 订阅 `session.measure` 时，平台才为新上报调度自动测量。只注册 CORE 或订阅 `context.usage.updated` 不会启动自动测量。EventBus 在派发时检查匹配条件。显式检查无需订阅。

测量服务先合并默认 usage 查询和原生入口的窗口读数，变化判断与通知使用同一份结果。即使没有窗口 Token 数，原生占用比例或容量变化也会触发 `context`。同一占用量和容量下，整数查询保留上次原生百分数的精度。缺失读数不当作零。仅轮数、请求 ID、时间戳、请求消耗或缓存命中变化时不通知。

宿主按租户、会话目录及 `session_id` 识别同一个会话。自动入口有时没有渠道或用户字段，故 `channel_id` 和 `user_id` 不参与排队和比较记录的键。插件从本次 Handler 的 `ops.session_context` 取当前身份。

比较记录保留有效窗口和最近一次窗口观测的标识。宿主用主窗口的模型请求 ID、时间戳、序号、阶段、原始占用量和容量识别这份观测。显式检查从绑定上下文或已提交历史读到同一份观测时，沿用已确认的容量和百分比，返回 `{"changed":[]}`。新的自动上报始终重新计算，观测标识变化本身不触发通知。未绑定快照时，每次检查最多读取一次主历史。

同一 Worker 内，每个会话按提交顺序串行测量。从读取快照、比较和更新基线到通知 Handler 完成，下一项都要等待。不同会话可并行。正在处理的快照保持不变，连续排在后面的自动上报合并成一次，取最后一份会话上下文和请求数据。轮到它时再读取并比较，数值未变就不发通知。显式检查各自排队并返回独立回执，前后的自动上报分开处理。在本次通知的同一任务中再次检查当前会话，直接返回 `{"changed": []}`，避免等待自身。

当前项完成、失败或取消后，后续项继续处理。队列排空时释放。当前 Worker 在内存中最多保存 256 份会话比较记录，达到上限后淘汰最早更新的一项。淘汰或 Worker 重启后，再次收到读数会按首次处理。不同进程间不保证顺序或去重。

## 4. Handler 与错误

`register_session_ops` 在已有 `ops.build` BUILTIN 登记宿主的 `measure` 方法。宿主在数据变化时触发 `session.measure`，匹配的 USER、可选 BUILTIN、CORE 依次执行，结果逐层返回。

USER 可记录变化、刷新自己的缓存或查询 usage 明细。建议原样调用 `await next_handler(event)`。CORE 只回显通知中的 changed。宿主独立返回本次计算的 changed，事件链的返回值不会改写比较基线、统计数据或 Ops 回执。没有订阅时，显式检查发现变化仍会走默认 CORE。

| 错误 | 触发条件 |
| --- | --- |
| TypeError | 给无参 Ops 传入任何位置或命名参数 |
| SessionMeasureError，UNBOUND_INVOCATION | Runtime 未确认当前包调用有效 |
| SessionMeasureError，MISSING_SESSION_CONTEXT | 当前 Handler 未绑定会话 |
| 读取或派发异常 | 显式调用向上抛出异常，自动通知记录会话 ID 和异常堆栈 |
| TimeoutError | 单次 EventBus 通知超过 5 秒，排队时间不计入该时限 |

通知失败不会回滚已提交的比较记录。显式检查由调用方等待，取消随调用传播。自动通知由宿主异步调度，停机时取消并收集未完成的自动任务，再关闭 Registry。旧事件独立派发。

## 5. 兼容与验证

`context.usage.updated` 保留原有触发条件、`ContextUsageUpdate` 类型和 CORE 回执。需要逐请求明细的插件继续订阅它。需要窗口变化的插件订阅 `session.measure`。两次请求的窗口相同时，即使新增用户轮次，第二次请求也只通过 `context.usage.updated` 送达。两条通知共用原生入口提供的会话上下文，独立异步派发，不保证先后顺序。

`ops.session.measure()` 只检查会话快照，不产生 `context.usage.updated`。调用 `ops.session.usage()` 或 `ops.session.turns()` 只读取数据，不触发上述两条通知。

参考 Claude Mods 固定提交 `bf2323b3021c9d3db7a31e1e7d61068c3f704497` 的输入和结果字段。本地适配使用无参 Ops，由宿主读取窗口。没有可靠读数的窗口字段为 `null`。平台无可靠额度和费用来源，两者均不进入事件或变化比较。

- [事件与 Ops 功能测试](../../../../../tests/unit_tests/extensions_v2/test_session_measure.py)
- [宿主关闭测试](../../../../../tests/unit_tests/extensions_v2/management/test_local_cli.py)
- [可安装示例](../../../../../examples/extensions_v2/session_measure/README.md)
