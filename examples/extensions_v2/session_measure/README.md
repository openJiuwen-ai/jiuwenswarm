# 会话用量变化通知示例

安装后订阅 `session.measure`，只记录当前会话的上下文占用变化，并提供 `/session_measure` 命令。平台提供会话身份和已有的用量观测。

将此目录内的四个文件放在 ZIP 根目录，用已有扩展包安装入口安装到 AgentServer。激活后在已有会话发送 `/session_measure`。首次取得有效读数时，命令可返回以下结果。

```json
{
  "session_id": "A",
  "receipt": {"changed": ["context"]},
  "notifications": [
    {"context_tokens": 120, "context_window_tokens": 1000, "usage_percent": 12,
     "changed": ["context"]}
  ]
}
```

数值来自实际会话，上例仅说明格式。命令只调用一次 `ops.session.measure()`，从 `notifications` 查看本插件收到的窗口读数。旧版命令中的 `usage` 字段已移除，避免重复读取历史。只需要查询当前用量时可直接调用 `ops.session.usage()`。

若已自动测量同一份快照，命令返回 `{"changed":[]}`，保留 Adapter 确认的容量和占用比例，不重复通知。没有有效读数时也会返回空变化列表。通知列表中的旧记录只代表此前收到的读数。

有插件或内置处理器订阅 `session.measure` 时，平台在收到有效用量快照后自动检查。没有订阅时跳过自动测量，插件仍可在 Handler 中显式调用 `await ops.session.measure()`。平台用同一份窗口数据比较和通知，即使没有 Token 明细，原生占用比例变化也会触发 `context`。自动测量直接使用已绑定的快照，不扫描主历史。显式检查缺少绑定快照时，沿用用量查询的历史读取逻辑。通知 Handler 可用 `await next_handler(event)` 继续派发。

示例只缓存最近 64 条通知，按租户、会话目录和会话 ID 筛选，插件重载时清空。自动通知和命令共用比较记录，即使自动入口缺少渠道或用户信息，重复检查相同读数也不会再发通知。日志可搜索 `session.measure session=`。测试入口：`tests/unit_tests/extensions_v2/test_session_measure.py`，包含真实安装ZIP和EventBus往返，使用受控历史，不依赖模型或前端。


## 如何选择订阅

- 查看每次请求的 Token 和缓存消耗，继续订阅 `context.usage.updated`，按 `event.event_input.request_id` 识别请求。原有插件无需迁移。
- 只在上下文占用量、窗口容量或占用比例变化时刷新，订阅 `session.measure`。通过 `event.event_input["changed"]` 判断变化项，使用 `event.event_input["usage_percent"]` 获取占用百分比。

上面展示的是插件主动检查产生的通知。平台自动通知时还会附上本次请求明细。两种入口都用顶层窗口字段，`changed` 中的 `context` 表示窗口发生变化。以下是一次自动通知的完整输入。

```json
{
  "session_id": "A", "request_id": "r1", "model": "main",
  "input_tokens": 320, "output_tokens": 40, "total_tokens": 360,
  "cache_tokens": 80, "cache_hit_rate": "25.0%",
  "context_tokens": 120, "context_window_tokens": 1000, "usage_percent": 12.04,
  "changed": ["context"]
}
```

插件可用 `event.event_input.get("request_id")` 判断是否有本轮明细。无参 Ops 主动检查时省略请求字段。独立查询 `ops.session.usage()` 仍使用嵌套的 `context` 对象。

例如，窗口首次报告 120/1000 时插件收到通知。用户又发送一条消息，轮数增加但窗口读数相同，只有逐请求事件收到这次上报。占用变为 240/1000 时，测量再次通知，`changed` 为 `["context"]`。如需轮数，可单独调用 `await ops.session.turns()`。

同一会话的测量会等上一次通知处理完成。等待期间连续到达的自动更新只保留最新一份，轮到它时再判断变化。显式检查单独排队，不同会话可以并行。需要每次请求的消耗明细时，请订阅 `context.usage.updated`。
