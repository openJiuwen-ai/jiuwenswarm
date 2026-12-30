# 新建会话时写入评审标记

把 `manifest.json`、`extension.py` 和两份 README 放在 ZIP 根目录。安装并启用后，在任意可用模式下新建会话即可。客户端无需增加请求字段，也无需发送聊天消息。

```python
def register(self, registrar):
    registrar.register_event_handler("session.create", self.on_create, {}, "user")

async def on_create(self, event, ops, next_handler):
    await ops.session.update_metadata({"review_stage": "pending"})
    logger.info(
        "[session-create] session=%s mode=%s work_mode=%s",
        ops.session_context.session_id, event.event_input.mode, event.event_input.work_mode,
    )
    return await next_handler(event)
```

`session.create` 在第一次保存前触发。平台先暂存本次字段，等整个事件链放行后再随会话一起保存。日志表示插件已运行，最终是否创建成功请看平台回执。

## 同时添加会话标签

如果还要给新会话打标签，可将示例的 `on_create` 改为以下写法。

```python
async def on_create(self, event, ops, next_handler):
    await ops.session.update_metadata({"review_stage": "pending"})
    await ops.session.tag("待评审")
    return await next_handler(event)
```

创建期间可用 `await ops.session.tags()` 查看暂存的标签。整条创建链放行后，`metadata.json` 首次保存就包含顶层 `tags` 和 `extension_data.review_stage`。创建被拒绝时两者都会丢弃。通过 `update_metadata` 写入名为 `tags` 的字段只会更新 `extension_data.tags`。

## 由插件选择模式

默认的 `{}` 匹配所有通过 `session.create` 新建的会话。集群按主会话触发一次。独立群聊使用 `group.create`，有自己的生命周期。

只关注 Code 工作模式时，将注册条件改为 `{"work_mode": "code"}`。只关注单 Agent 的 Code Plan 时，可使用 `{"mode": "agent.code.plan"}`。在 Code 下，旧名称 `agent.plan` 和 `code.plan` 也会命中这个订阅，Handler 收到的模式统一为 `agent.code.plan`。也可以保留 `{}`，在自己的 Handler 中决定何时写入。

```python
async def on_create(self, event, ops, next_handler):
    if event.event_input.mode == "agent.code.plan":
        await ops.session.update_metadata({"review_stage": "pending"})
    return await next_handler(event)
```

把 `next_handler` 放在条件外，让其他模式也能继续创建。

## 验证

1. 使用包内默认实现，分别新建普通会话、计划会话和集群会话。在 Worker 日志中搜索 `[session-create]`，核对 ID 和模式。打开对应会话目录的 `metadata.json`，确认 `extension_data` 内有 `"review_stage": "pending"`。
2. 切换会话并继续聊天，确认不重复触发。卸载后新建会话，确认没有这个标记。原会话已经写入的字段会保留。

## 更新已有会话

其他绑定当前会话的 Handler 也可以调用同一个 Ops。例如评审完成时调用下面一行，原有的 `review_stage` 被覆盖，缺少的 `review_note` 被新增。

```python
await ops.session.update_metadata({"review_stage": "done", "review_note": "已通过"})
```

本次写入只更新 `metadata.json` 的 `extension_data`。同一会话的插件共享这个对象，由插件约定键名。同名键以最后一次写入为准，未传的键保留。传入 `title` 只会更新 `extension_data.title`，会话标题保持不变。

```json
{
  "extension_data": {
    "review_stage": "done",
    "review_note": "已通过"
  }
}
```

创建成功后，在绑定该会话的其他 Handler 中读取已保存的评审状态。创建期间暂存的字段要等首次保存后才可见。没有扩展字段时，查询结果省略 `extension_data`。

```python
metadata = await ops.session.metadata()
stage = (metadata or {}).get("extension_data", {}).get("review_stage")
```
