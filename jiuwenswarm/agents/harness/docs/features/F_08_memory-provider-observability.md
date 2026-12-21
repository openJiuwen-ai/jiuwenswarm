# 外接记忆的请求轨迹

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-20 |
| 范围 | 单 Agent 和团队外接记忆装配、请求上下文、插件采集、服务关闭 |
| 关联 spec | [团队外接记忆](../specs/S_27_team-external-memory-rail.md) · [服务生命周期](../../../server/docs/specs/S_01_overview-and-boundaries.md) |
| 需求 | [Issue 7899](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7899) |

## 一次请求能查到什么

在同一条轨迹中查看模型前的自动预取、模型选中的记忆工具、回答结束后的后台同步。每项操作的业务结果由插件在对应操作内补充。未上报的数量保持未知。

| 查看位置 | 可以确认的事实 |
|---|---|
| 请求根上的 `jiuwen.memory.prefetch.wait` | 前台等到结果、停止等待或取消。等满 300 ms 后的 `pending` 表示任务仍在执行 |
| `search_memory` 的 `jiuwen.memory.attempt` | 每次真正调用预取方法的序号、耗时和结果。同一任务重试不会新建 span |
| 已有的 `tool.external_memory_search` | 工具执行耗时。插件适配后可看到召回数、过滤后条数，以及其自行创建的检索子 span |
| 请求根上的 `jiuwen.memory.sync.scheduled` | 本轮提交了一次后台同步。与 `jiuwen.memory.sync_turn` 按 `jiuwen.memory.operation_id` 对应 |
| `jiuwen.memory.sync_turn` | 从实际执行到返回、报错或取消的时间。`returned` 只说明方法返回，是否保存成功要核对业务回执 |
| 团队的 `jiuwen.memory.skipped` | 包装层根据角色或消息来源跳过了预取或同步。跳过时不会调用底层插件 |

## 装配和请求归属

单 Agent 的 `build_external_memory_rail` 和团队的 `_build_team_external_memory_rail` 使用同一个装配函数。每个 Rail 持有一个 `TraceRecorder`，插件声明 `supports_memory_observability = True` 后，才在首次初始化收到它。旧 SDK 的 Rail 不接受该参数时沿用原构造方式。团队包装类可独立记录跳过原因，原样转发插件的能力声明。

普通和流式入口在创建运行根之后调用 `bind_run_request`。快照保存不可变的父级标识、请求编号、会话编号和模式，活动根的弱引用仅用于补充等待和调度事件。交互队列传递快照，任务队列按当前轮次取回快照。异步同步任务在提交时确定归属，在真正开始工作时创建 span。即使下一轮复用会话，上一轮的同步依然使用原根上下文。

工具通过 SDK 调用编号、工具名和请求归属核对已有 span。工具框架保留结束权。匹配失败时插件仍运行，跳过这次采集。插件收到的 Recorder 只在调用时读取当前上下文，不含长期绑定的请求或工具对象。

## 如何复用现有观测链路

agent-core Rail 使用共享追踪器为预取和同步计时。JiuwenSwarm 的 `TraceRecorder` 从同一套 SDK 运行时获取追踪器。沿用现有的 `SpanRegistryProcessor`、工具回调、本地轨迹存储和 OTLP 导出。没有新增指标或第二条导出链路。

记忆 span 的追踪器名称为 `openjiuwen.harness.observability.rail.memory`。该范围的 span 由任务自行结束。原生 SDK 在单次请求清理时保留它们，仍能在整个观测组件关闭时清理。服务停止接收请求后等待任务，超时取消，关闭插件后再由原有流程刷新并关闭观测。

## 插件上报约束

- 优先使用 `with recorder.start_span("vector_search")`。块内的 `recorder.add_event` 写子 span，退出后恢复上层操作。手动创建只开始计时，`handle.add_event` 始终指定这个子 span，调用方在 `finally` 中执行 `handle.end()`。
- 名称用固定标识符，最多 96 个字符。每次最多检查 16 个字段，字段值接受布尔值、有符号 64 位整数、有限浮点数和预定义状态。当前 span 已有 64 条事件时停止接受新的插件事件。不要把原文、记录、凭据或异常信息拼进名称或字段。
- 线程池默认不携带调用上下文。回到原任务上报，或在业务明确管理上下文时使用 Python 提供的上下文传播机制。没有绑定时不根据会话猜测目标。
- 上报失败不会重试业务。手动创建的子 span 需要调用方负责结束。对返回空字符串的插件，不推断命中数。

## 回归入口

在加载配套 agent-core 的环境运行 `tests/integration/telemetry/test_memory_observability.py`。它用真实 DeepAgent 和 SQLite、测试模型和测试插件执行普通及流式请求，验证搜索、直接回答和跨轮晚到同步。再运行 `tests/unit_tests/telemetry/test_memory_recorder.py`、`tests/unit_tests/server/test_external_memory_shutdown.py`、两处装配用例及 agent-core 的队列、Rail 和观测测试。生产插件须另行核对实际加载的实现和写入回执。
