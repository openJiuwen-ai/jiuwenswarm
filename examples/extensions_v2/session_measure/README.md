# 会话用量变化通知示例

安装后订阅 `session.measure`，记录当前会话的用量变化，并提供 `/session_measure` 命令。无需修改 Adapter、采集 SessionContext、接入 UI 或配置模型凭据；宿主负责会话身份和已有观测。

将此目录内的四个文件放在 ZIP 根目录，用已有扩展包安装入口安装到 AgentServer。激活后在已有会话发送 `/session_measure`：

```json
{
  "session_id": "A",
  "receipt": {"changed": ["context", "turns"]},
  "usage": {"context": {"tokens": 120, "window": 1000, "percent": 12}, "rateLimits": []},
  "turns": 2,
  "notifications": [
    {"context_tokens": 120, "context_window_tokens": 1000, "usage_percent": 12,
     "turns": 2, "changed": ["context", "turns"]}
  ]
}
```

数值来自实际会话，上例仅说明格式。若原生通知已先到或再次检查没有变化，receipt.changed 为 []，不会新增通知。未知会话/无读数也可返回空 changed，不表示用量为0。示例命令的 `usage` 来自独立查询，`notifications` 才是收到的事件内容。

有插件或内置处理器订阅 `session.measure` 时，平台在收到有效用量快照后自动检查。没有订阅时跳过自动测量，插件仍可在 Handler 中显式调用 `await ops.session.measure()`。平台用同一份窗口数据比较和通知，即使没有 Token 明细，原生占用比例变化也会触发 `context`。调用 `await ops.session.usage()` 和 `turns()` 只查询，不触发通知。通知 Handler 可用 `await next_handler(event)` 继续派发。

示例只缓存最近 64 条通知，按租户、会话目录和会话 ID 筛选，插件重载时清空。自动通知和命令共用比较记录，即使自动入口缺少渠道或用户信息，重复检查相同读数也不会再发通知。日志可搜索 `session.measure session=`。测试入口：`tests/unit_tests/extensions_v2/test_session_measure.py`，包含真实安装ZIP和EventBus往返，使用受控历史，不依赖模型或前端。


## 如何选择订阅

- 查看每次请求的 Token 和缓存消耗，继续订阅 `context.usage.updated`，按 `event.event_input.request_id` 识别请求。原有插件无需迁移。
- 只在窗口占用或已提交轮数变化时刷新，订阅 `session.measure`。通过 `event.event_input["changed"]` 判断变化项，使用 `event.event_input["usage_percent"]` 获取占用百分比。

上面展示的是插件主动检查产生的通知。平台自动通知时还会附上本次请求明细。两种入口都用顶层窗口字段，`changed` 中的 `context` 表示窗口发生变化。以下是一次自动通知的完整输入。

```json
{
  "session_id": "A", "request_id": "r1", "model": "main",
  "input_tokens": 320, "output_tokens": 40, "total_tokens": 360,
  "cache_tokens": 80, "cache_hit_rate": "25.0%",
  "context_tokens": 120, "context_window_tokens": 1000, "usage_percent": 12.04,
  "turns": 2, "changed": ["context", "turns"]
}
```

插件可用 `event.event_input.get("request_id")` 判断是否有本轮明细。无参 Ops 主动检查时省略请求字段。独立查询 `ops.session.usage()` 仍使用嵌套的 `context` 对象。

例如，首次读数为 120/1000、1 轮。下一个请求只改变请求 ID 和输入 Token 时，逐请求插件会收到两次通知，测量插件只收到首次通知。随后窗口变为 240/1000 且轮数仍为 1 时，测量插件收到 `["context"]`。两个事件独立调度。

同一会话的测量会等上一次通知处理完成。等待期间连续到达的自动更新只保留最新一份，轮到它时再判断变化。显式检查单独排队，不同会话可以并行。需要每次请求的消耗明细时，请订阅 `context.usage.updated`。
