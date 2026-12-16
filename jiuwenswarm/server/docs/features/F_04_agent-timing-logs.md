# Agent 耗时明细日志

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-11-30 |
| 范围 | AgentServer 启动、会话装配与预热、OfficeAce PC 召回、RequestSummaryRail 模型与工具尝试 |
| 关联 spec | [S_12_observability-and-logging](../../../common/docs/specs/S_12_observability-and-logging.md) |
| 测试基线 | 见验证 |

## 背景

现有 AgentServer 启动文本日志和请求级汇总可以定位整轮慢请求，但逐次模型、工具和自动召回在主日志中缺少可筛选的耗时明细。

## 决策

- 沿用现有启动锚点、会话装配时间和请求性能回调。输出独立的 `jiuwenswarm.server.timing` 日志，现有请求汇总字段与 `request_summaries.jsonl` 格式保持兼容。
- 仅在启用后保留在途调用元数据。完成和异常回调一次性消费该记录，SDK 跳过回调时由请求收尾消费。首包耗时只使用关联到调用 ID 的单份流式样本。
- 工具计时按当前请求内的 agent、ReAct 轮次、重试序号和工具调用 ID 匹配。缺少工具调用 ID 时使用每次尝试的序号，保存在单个回调上下文中，避免并行工具共享 `extra` 时串号。
- OfficeAce PC 走已有 Provider 的 `prefetch` 入口，保留 SDK 预热缓存、请求内容和返回语义。主动检索只在工具日志归类。
- 从 JiuwenSwarm 的用户配置读取开关。RelayClaw 只负责启动 sidecar，沿用 sidecar 原有日志目录与配置入口。
- 以 wheel 嵌入宿主时，可在进程启动前设置 `PERF_TIMING_LOGS_ENABLED=true` 覆盖 YAML。开关复用性能配置快照；模型和工具事件仍由已挂载的请求回调产生。

## 拒绝的方案

- 把调用列表塞进汇总会推迟记录到整轮结束，并把长请求的明细集中到单行。分次事件沿用现有日志轮转并可按请求 ID 追查。
- 从文本 `[MODEL_HTTP]` 日志或 APM span 反推时长会混入辅助模型用途，并使本地日志依赖 SDK 文案或 Trace Provider。

## 验证

- Windows 本地 `.venv` 运行 perf、请求汇总、会话预热、OfficeAce PC 召回、AgentServer 启动及 JSON 格式化相关测试，共 185 项通过。测试退出时，AgentServer 的 `atexit` 日志写入已关闭的 pytest 输出流，打印了一条日志告警。
- PR 检视后用根目录 `pytest.ini` 的 AUTO 模式重跑上述范围，186 项通过。召回的三个参数化用例均实际运行。工具回归覆盖不同回调上下文、跨轮次复用工具调用 ID，以及无 ID 的并发工具。另通过锁定版 SDK 的 `AbilityManager.execute` 注入工具结果，核对了失败、重试成功和另一工具成功的三条记录。
- 后续检视用扩展字段复现了保留字段重名导致的 `TypeError`。收集入口过滤保留字段后，重跑同一范围 187 项通过，覆盖保留字段优先级和无 ID 工具的独立计时。
- 在临时目录通过用户 YAML 开启 `dual` 和耗时明细，确认实际 logger 同时生成 `agent_server.log` 和 `agent_server.json`，并逐行解析 JSON 核对 `event`、`duration_ms`、`status` 和 `rid`。
- RelayClaw 登录后的完整 PC 对话尚未实测。

## 已知遗留

- 确认范围是 RelayClaw PC 单 Agent 对话。Team、独立 SDK 调用和压缩等旁路需要独立验证。
- Provider 解读 `empty_or_fallback` 以及 SDK 超时取消的限制见 S_12。请求级挂起调用的时间截至请求结束，和底层调用实际退出时间可能不同。
