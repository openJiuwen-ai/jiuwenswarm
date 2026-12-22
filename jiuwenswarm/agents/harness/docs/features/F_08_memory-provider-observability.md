# 外接记忆的请求轨迹

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-22 |
| 范围 | 单 Agent 和团队外接记忆装配、请求上下文、插件采集、服务关闭 |
| 关联 spec | [团队外接记忆](../specs/S_27_team-external-memory-rail.md) · [服务生命周期](../../../server/docs/specs/S_01_overview-and-boundaries.md) |
| 需求 | [Issue 7899](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7899) |

## 一次请求能查到什么

在同一条轨迹中查看模型前的自动预取、模型选中的记忆工具、回答结束后的后台同步。每项操作的业务结果由插件在对应操作内补充。未上报的数量保持未知。

| 查看位置 | 可以确认的事实 |
|---|---|
| 请求根上的 `jiuwen.memory.prefetch.wait` | 前台等到结果、停止等待或取消。等满 300 ms 后的 `pending` 表示任务仍在执行 |
| `search_memory` 的 `jiuwen.memory.attempt` | 每次真正调用预取方法的序号、耗时和结果。同一任务重试不会新建 span |
| 已有的 `tool.external_memory_search` | 工具执行耗时。插件按 `get_current_tool_span()` 查找并校验工具 Span 后，可看到召回数、过滤后条数，以及其自行创建的检索子 span |
| 请求根上的 `jiuwen.memory.sync.scheduled` | 本轮提交了一次后台同步。与 `jiuwen.memory.sync_turn` 按 `jiuwen.memory.operation_id` 对应 |
| `jiuwen.memory.sync_turn` | 从实际执行到返回、报错或取消的时间。`returned` 只说明方法返回，是否保存成功要核对业务回执 |
| 团队的 `jiuwen.memory.skipped` | 包装层根据角色或消息来源跳过了预取或同步。跳过时不会调用底层插件 |

## 装配和请求归属

单 Agent 的 `build_external_memory_rail` 和团队的 `_build_team_external_memory_rail` 共享 `build_memory_provider` 选择插件并各自组装 `ExternalMemoryRail`，只传身份参数，不向 Rail 或插件注入任何上报对象，也不传 TracerProvider。预取和后台同步由 `ExternalMemoryRail` 基于原生 OTel 创建并激活 `search_memory` 与 `jiuwen.memory.sync_turn`，插件在 `prefetch`、`sync_turn` 内用 `trace.get_current_span()` 写业务结果。工具调用不同，工具 Span 由工具框架创建和结束，Rail 只转发 `handle_tool_call`。插件在工具内主动调用 `openjiuwen.extensions.observability.span_context.get_current_tool_span()` 查找本次工具 Span，不能假设 `trace.get_current_span()` 是工具。需要给内部步骤单独计时时，用共享的 `get_tracer(MEMORY_TRACER_NAME)` 自建子 Span，显式指定父级并写入直接父级非空三字段，并自行结束。只写事件时不需要另建子 Span。Swarm 既有 `SpanRegistryProcessor` 维持 dev-stable 行为，不增加记忆专用继承，也不额外补挂处理器。团队包装类核对当前 Span 的追踪器名称和操作名后写 `jiuwen.memory.skipped`，无法识别时跳过采集，角色策略不变。

SDK 的 `open_agent_run_span` 已调用 `set_root_span`。请求上下文统一使用 agent-core 的 `bind_root_span_context` 传递。常驻队列在进程内保留提交时的三项实际绑定，即根 Span、根匹配用的会话 ID 和当前请求 ID，不写入业务入参也不持久化，执行时按这些绑定恢复，避免子会话被父根属性覆盖，退出时恢复原绑定。团队成员用子会话查找团队根。省略 `request_id` 时保留旧语义，只传子会话 ID 的老调用方仍使用团队根并保持原请求编号。显式传入 `request_id` 时绑定请求，传空根和空串则显式隔离继承。

单轮 invoke 的 OTel attach/detach 用 token 恢复上游当前 Span，与请求绑定独立处理，`after_invoke` 归还上下文，避免下一轮沿用已结束的 invoke。后台预取和同步在调度时保存所属根，执行时以它创建子 Span，即使请求结束仍有关联，根事件只在根活跃时写入。

工具框架在调用开始时将工具 Span 压入当前任务的工具上下文，结束时弹出并关闭。Rail 直接转发 `handle_tool_call`。插件取 `get_current_tool_span()`，核对工具名、当前绑定根的 trace ID 和已有请求编号。请求编号优先取根属性，缺少时用 `get_current_request_id()`。只补齐工具上缺失的字段，保留已有值。并行同名调用在各自任务中取对应的工具，SkillTurbo 未提供调用 ID 时也走这条路径。

无有效工具、无根、标识冲突、记录已结束或采集失败时，跳过采集，业务执行一次。不能回退向外层写事件。嵌套调用依赖框架为内层建立独立的工具 Span，仅凭同名无法识别一次未建 Span 的内层调用。

## 如何复用现有观测链路

agent-core Rail 使用共享追踪器为预取和同步计时。JiuwenSwarm 沿用现有的 `SpanRegistryProcessor`、工具回调、本地轨迹存储和 OTLP 导出，没有新增指标或第二条导出链路。

创建子 Span 时指定父级只建立追踪关系。插件还要从直接父级取出非空的 `openjiuwen.request.id`、`openjiuwen.session.id`、`openjiuwen.agent.mode`，通过 `attributes` 传给子 Span。不要复制工具参数等其他属性。这样在复用宿主追踪器或只启用本地轨迹时，插件都不依赖专门的字段继承处理器。

记忆 span 的追踪器名称为 `openjiuwen.harness.observability.rail.memory`。该范围的 span 由任务自行结束。原生 SDK 在单次请求清理时保留它们，仍能在整个观测组件关闭时清理。服务停止接收请求后等待任务，超时取消，关闭插件后再由原有流程刷新并关闭观测。

## 插件上报约束

- 预取和同步在 `trace.get_current_span()` 上记录事件。工具在核验后的 `tool` 上记录事件。自建子 Span 用 `get_tracer(MEMORY_TRACER_NAME)`，传 `context=trace.set_span_in_context(parent)` 和上述三个字段。推荐用 `with start_as_current_span(...)`。手动 `start_span(...)` 不切换当前 Span，需在 `finally` 中调用 `end()`。
- 只保护采集语句，不把检索或写入放进 `suppress`。采集失败不重试业务，业务只执行一次，无可靠父级时不创建子 Span，不回退外层，不创建孤儿，不结束框架 Span。
- 只写必要的计数、布尔量、耗时和有限状态，不写查询原文、记忆正文、个人标识、凭据、原始异常或堆栈。不改写框架的请求编号、会话编号、模式、工具调用编号和状态。
- 线程池默认不携带调用上下文。回到原任务上报，或在业务明确管理上下文时使用 Python 提供的上下文传播机制。没有绑定时不根据会话猜测目标。
- 对返回空字符串的插件不推断命中数。`returned` 只表示方法正常返回，写入结果以实际回执为准。

## 回归入口

- `tests/integration/telemetry/test_memory_observability.py` 覆盖普通和流式请求、宿主复用、同名并发、SkillTurbo 和跨轮写回。验证检索子 Span 指向本次工具，三个字段与直接父级一致，未复制工具调用参数。
- `tests/unit_tests/telemetry/test_span_registry.py` 覆盖原有注册表行为。`tests/agents/swarm/test_team_external_memory_rail.py`、`tests/unit_tests/agentserver/memory/test_external_memory_builder.py` 和 `tests/unit_tests/server/test_external_memory_shutdown.py` 分别覆盖团队策略、装配和关停。
- 使用配套 agent-core 在本地运行上述测试和遥测适配器测试共 85 个，全部通过。外接模型与记忆服务为测试替身，真实写入结果需另核对实际服务回执。
