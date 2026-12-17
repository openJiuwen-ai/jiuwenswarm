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
    {"context": {"tokens": 120, "window": 1000, "percent": 12}, "rateLimits": [], "turns": 2,
     "changed": ["context", "turns"]}
  ]
}
```

数值来自实际会话，上例仅说明格式。若原生通知已先到或再次检查没有变化，receipt.changed 为 []，不会新增通知。未知会话/无读数也可返回空 changed，不表示用量为0。生产暂未提供 rateLimits/cost 读数，不推算费用。

自动入口是原生可接受用量快照发布；显式入口是插件 Handler 中 `await ops.session.measure()`。`await ops.session.usage()` 和 `turns()` 只查询，不触发通知。通知 Handler 可用 `await next_handler(event)` 继续派发，需要详细数据时直接查询 usage，无需再次调用 measure。

示例只缓存最近 64 条通知，按租户、会话目录和会话 ID 筛选，插件重载时清空。自动通知和命令共用比较记录，即使自动入口缺少渠道或用户信息，重复检查相同读数也不会再发通知。日志可搜索 `session.measure session=`。测试入口：`tests/unit_tests/extensions_v2/test_session_measure.py`，包含真实安装ZIP和EventBus往返，使用受控历史，不依赖模型或前端。

## 从旧订阅迁移

已移除 `context.usage.updated`。旧插件需要修改注册名称和 Handler 取值方式，更新插件包后重新加载。用 `ops.session_context.session_id` 识别会话，用 `event.event_input["changed"]` 判断变化。上下文用量见 `event.event_input["context"]`，已提交轮数见 `event.event_input.get("turns")`。通知没有逐请求的 request_id，也不能按通知次数累计轮数。
