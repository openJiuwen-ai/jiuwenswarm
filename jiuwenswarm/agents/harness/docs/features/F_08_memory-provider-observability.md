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
| 已有的 `tool.external_memory_search` | 工具执行耗时。插件适配后可看到召回数、过滤后条数，以及其自行创建的检索子 span |
| 请求根上的 `jiuwen.memory.sync.scheduled` | 本轮提交了一次后台同步。与 `jiuwen.memory.sync_turn` 按 `jiuwen.memory.operation_id` 对应 |
| `jiuwen.memory.sync_turn` | 从实际执行到返回、报错或取消的时间。`returned` 只说明方法返回，是否保存成功要核对业务回执 |
| 团队的 `jiuwen.memory.skipped` | 包装层根据角色或消息来源跳过了预取或同步。跳过时不会调用底层插件 |

## 装配和请求归属

单 Agent 的 `build_external_memory_rail` 和团队的 `_build_team_external_memory_rail` 共享 `build_memory_provider` 选择插件并各自组装 `ExternalMemoryRail`，只传身份参数，不向 Rail 或插件注入任何上报对象，也不传 TracerProvider。插件在 `prefetch`、`handle_tool_call`、`sync_turn` 内用 `trace.get_current_span()` 写业务结果。需要给内部步骤单独计时时，用 `get_tracer(MEMORY_TRACER_NAME)` 自建子 Span 并自行结束。团队包装类核对当前 Span 的追踪器名称和操作名后写 `jiuwen.memory.skipped`，无法识别时跳过采集，角色策略不变。

SDK 的 `open_agent_run_span` 已调用 `set_root_span`。常驻执行器提交队列时直接用 `get_bound_root_span()` 取本轮根，进入本轮用 `bind_request_root()` 绑定，finally 恢复原绑定。单轮 Agent 在 `after_invoke` 归还 OTel 上下文，避免下一轮沿用已结束的 invoke。后台预取和同步在调度时保存所属根，执行时以它创建子 Span，根结束后仍可关联，根事件只在其活跃时写入。

记忆工具只在 `_tool_func` 调用插件前用 `tool_call(工具名)` 临时激活已有工具 Span，不额外缓存私有调用 ID。工具 Span 的创建与结束仍由工具框架负责：框架先触发 `TOOL_CALL_STARTED` 并压入工具 Span，`_tool_func` 通过 `get_current_tool_span()` 匹配本次 Span 并激活到 `handle_tool_call` 返回或异常，退出后恢复原上下文，最后由 `TOOL_CALL_FINISHED` 结束。`tool_span(name)` 只接受绑定根存在、仍在记录、与根同 Trace、`gen_ai.tool.name` 相符且请求编号不冲突的最内层未结束工具 Span，命中后补齐缺失的请求字段。并行同名调用各在自己的异步任务上下文看到本任务压入的 Span。真实 `SkillTurboExecutor.use_tool` 经 `SkillTurboEnvironment` 取到的已注册工具没有 `tool_call_id`，同样走这条路径。

未匹配（无根、无未结束工具 Span、名称或请求不符、已结束）、不可记录或激活失败时，只在本调用范围内屏蔽请求根绑定并切到无效当前 Span，退出恢复原绑定，插件仍执行一次。插件在自建子 Span 前检查 `is_recording()`，没有可记录父级时不另起轨迹。匹配不手工压栈或弹栈。边界：同一执行上下文内同名工具重入时按最晚开始且仍在记录的 Span（内层）匹配，内层结束后外层恢复。同一上下文中同名并发复用若内层未建立独立 Span，仅凭工具名无法区分，跨任务隔离依赖框架为每次调用建立并压入独立 Span。

## 如何复用现有观测链路

agent-core Rail 使用共享追踪器为预取和同步计时。JiuwenSwarm 沿用现有的 `SpanRegistryProcessor`、工具回调、本地轨迹存储和 OTLP 导出，没有新增指标或第二条导出链路。

`SpanRegistryProcessor.on_start` 只对记忆追踪器创建的 Span 按 `(trace_id, parent_span_id)` 查直接父项，补齐缺失的 `openjiuwen.request.id`、`openjiuwen.session.id` 和 `openjiuwen.agent.mode`，不覆盖子 Span 已有值。父项过期或因容量限制被移出索引时，只接受仍在记录且标识与 `span.parent` 完全相符的 OTel 直接父；无法确认就留空，不按会话推断。其他追踪器的继承规则保持原样。

记忆 span 的追踪器名称为 `openjiuwen.harness.observability.rail.memory`。该范围的 span 由任务自行结束。原生 SDK 在单次请求清理时保留它们，仍能在整个观测组件关闭时清理。服务停止接收请求后等待任务，超时取消，关闭插件后再由原有流程刷新并关闭观测。

## 插件上报约束

- 事件写当前操作：`trace.get_current_span().add_event(...)`。自建子 Span 用 `get_tracer(MEMORY_TRACER_NAME)`；`with start_as_current_span(...)` 退出时自动结束并恢复上层操作，手动 `start_span` 时由调用方在 `finally` 中 `end()`。
- 只保护采集语句，不把检索或写入放进 `suppress`；采集失败不重试业务。
- 只写必要的计数、布尔量、耗时和有限状态，不写查询原文、记忆正文、个人标识、凭据、原始异常或堆栈；不改写框架的请求编号、会话编号、模式、工具调用编号和状态。
- 线程池默认不携带调用上下文。回到原任务上报，或在业务明确管理上下文时使用 Python 提供的上下文传播机制。没有绑定时不根据会话猜测目标。
- 对返回空字符串的插件不推断命中数；`returned` 只表示方法正常返回，写入结果以实际回执为准。

## 回归入口

在加载配套 agent-core 的环境运行 `tests/integration/telemetry/test_memory_observability.py`。它用真实 DeepAgent 和 SQLite、测试模型和测试插件执行普通及流式请求，验证搜索、直接回答、跨轮晚到同步、工具子 span 的请求字段，以及采集关闭时不另起轨迹；另用同步屏障让两次同名查询真实重叠，核对每次查询事件归属、子 Span 父 ID 和请求字段，并通过真实 `SkillTurboEnvironment` 与 `SkillTurboExecutor.use_tool` 验证无调用 ID 时插件事件仍落在对应工具 Span 且请求字段一致。再运行 `tests/unit_tests/telemetry/test_span_registry.py`、`tests/unit_tests/server/test_external_memory_shutdown.py`、两处装配用例（`tests/unit_tests/agentserver/memory/test_external_memory_builder.py`、`tests/agents/swarm/test_team_external_memory_rail.py`）及 agent-core 的队列、Rail 和观测测试。生产插件须另行核对实际加载的实现和写入回执。
