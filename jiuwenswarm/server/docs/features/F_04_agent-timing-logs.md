# Agent 耗时明细日志

2026-12-17 · [S_12 日志规范](../../../common/docs/specs/S_12_observability-and-logging.md) · [B_19 日志归属](../bugfix/B_19_timing-correlation.md)

## 启用和读取

启动前设置 `PERF_TIMING_LOGS_ENABLED=true`，保留默认启用的请求汇总（若已关闭，模型和工具 Rail 事件需要 `PERF_SUMMARY_ENABLED=true`），
在两仓的 INFO 日志中搜索 `[TIMING-V2]`。旧版六类耗时明细停止输出。请求汇总及 latency 日志继续使用原格式。

```text
[TIMING-V2] event=request_start request_id=r1 timestamp=2026-12-16T01:00:00.000000Z method=chat.send channel_id=officeclaw
```

## 首帧和回答

| 边界 | 含义 |
|---|---|
| `request_start` → `llm_first_chunk` | 已解析请求进入分发至模型流返回首块，首块可能只有元数据 |
| `request_start` → `first_token` | 至服务端流生产者收到首帧，用 `event_type` 区分推理、工具和正文 |
| `request_start` → `first_answer` | 至已有回答事件判断首次命中，不能保证正文非空 |
| `stream_producer_done` → `request_end` | 流生产完成信号至服务端分发收尾，不含客户端渲染 |

## 调用和并行

- DeepAgent 组织任务，ReActAgent 执行模型和工具循环。两层分别观察调用前钩子、主体和调用后钩子。
- `memory_wait_done` 表示前台等待结束。出现 `memory_wait_pending` 时查询仍在后台继续。以 Provider 查询正常返回的 `memory_recall_end` 为召回终点，另看 `memory_attach_end` 判断是否写入提示词。
- 主、子 Agent 使用相同的请求汇总 Rail。模型尝试用 `llm_call_id`，流用 `span_id`，工具用 `tool_call_id`。结合 Agent、轮次和重试序号区分并发调用。辅助模型流无法唯一归属时单独保留。
- 只记录现有值。缺失标识、异常重试、跳过或取消时保留不完整记录。一次请求内并行区间不能直接相加。

- `session_prepare_end` 在新建路径记录 `ok` 或 `degraded`，已有实例返回时记录 `reused`。同一请求可发生多次会话获取，分别配对。
- `checkpoint_ready` 表示配置与检查点后端准备完成。`instance_create_end` 到 `session_pre_run_done` 覆盖创建 Session 以及检查点恢复。后面的 `history_loaded` 也可能只是检查后发现没有可恢复的历史。

## 验证

`tests/unit_tests/perf/test_timing_log.py` 覆盖开关、UTC 格式、会话启动请求号、模型流关联、辅助调用隔离、重试、用量、并发工具和日志异常。
会话和 Provider 的回归用例分别位于 `tests/unit_tests/server/handlers/test_session_prepare.py` 和
`tests/unit_tests/agentserver/memory/test_external_memory_builder.py`。
