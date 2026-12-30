---
id: S_28_session-create
title: session.create 会话创建事件
type: S
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
  - agent-runtime
  - session-management
files:
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/extensions_v2/event_types/session_create.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/runtime/group_service.py
  - jiuwenswarm/server/runtime/session/create_events.py
  - jiuwenswarm/extensions_v2/handler_ops/session_ops.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
---

# session.create 会话创建事件

## 1. 触发时机

任意模式的 `session.create` 请求通过原有创建校验后，平台在分配会话 ID 后、首次写入 `metadata.json` 前触发匹配的订阅。客户端沿用已有请求，无需发送聊天消息。插件不需要调用创建 Ops。

- `{}` 匹配所有模式。插件可按 `mode`、`work_mode` 精确匹配，同时指定时需满足两个条件。新模式无需加入事件白名单。
- 模式自身的创建条件照常生效。例如 PTC 需要在宿主启用并满足权限要求，Design 需要有效的设计项目。创建前校验失败时不触发事件。
- 订阅匹配和 `event.event_input.mode` 统一使用规范模式名。以 Code 为例，`agent.plan` 和 `code.plan` 都匹配 `agent.code.plan`，`team` 匹配 `team.code.normal`。
- 集群按主会话触发一次，成员启动不重复触发。独立群聊 `group.create` 有自己的生命周期。
- 平台按是否需要首次写入判断新建。预热命中时仍可触发。同一 Worker 内成功回执有效时，使用相同令牌和参数重试不重复触发。
- 切换会话、继续聊天和重建 Agent 不触发。仅订阅不会改变预热复用、会话元数据或 Agent 配置。

## 2. 输入

以下是普通 Code 会话的 `event.event_input`。两个字段都是只读的，由平台确认。

```json
{
  "mode": "agent.code.normal",
  "work_mode": "code"
}
```

`mode` 表示平台解析出的会话模式，`work_mode` 表示工作模式，例如 `work`、`code` 或 `design`。会话 ID 从 `ops.session_context.session_id` 获取。此时会话尚未首次保存。

## 3. 插件订阅

```python
def register(self, registrar):
    registrar.register_event_handler("session.create", self.on_create, {}, "user")

async def on_create(self, event, ops, next_handler):
    await ops.session.update_metadata({"review_stage": "pending"})
    logger.info("Creating session %s", ops.session_context.session_id)
    return await next_handler(event)
```

示例为新会话写入评审阶段并记录本次创建尝试。若只关注 Code 工作模式，注册时将 `{}` 改为 `{"work_mode": "code"}`。若只关注单 Agent 的 Code Plan，可使用 `{"mode": "agent.code.plan"}`。

也可以保留 `{}`，在 USER Handler 内选择要处理的模式。以下示例只为 Code Plan 添加标记，其他模式仍交给下一层。

```python
async def on_create(self, event, ops, next_handler):
    if event.event_input.mode == "agent.code.plan":
        await ops.session.update_metadata({"review_stage": "pending"})
    return await next_handler(event)
```

## 4. 返回与创建结果

| 事件链返回或异常 | 平台处理 |
| --- | --- |
| 默认 CORE 返回 `True`，外层 Handler 原样放行 | 继续原创建流程，沿用已有会话回执 |
| 插件返回 `SessionCreateDenied(原因)` 或 Handler 抛出普通异常 | 返回 `SESSION_CREATE_DENIED`，中止创建 |
| 事件分发失败或最终决定不符合契约 | 返回 `SESSION_CREATE_FAILED` |

`await next_handler(event)` 只返回下游决定。外层 Handler 仍可拒绝，整条链结束后平台才执行首次保存。创建成功以平台回执为准。拒绝时不会新建会话元数据，插件自行管理已发生的外部操作。

## 5. `await ops.session.update_metadata(fields)`

插件在绑定当前会话的 Handler 中直接调用。`fields` 是 JSON 对象，直接传入要新增或修改的字段。平台根据当前会话 ID 写入 `metadata.json` 的 `extension_data`。Ops 返回 `None`，不触发查询事件。

在创建时写入 `review_stage` 后，另一个插件可在评审完成时更新同一个键并补充备注。

```python
await ops.session.update_metadata({"review_stage": "done", "title": "本周评审"})
```

假设会话标题为“订单”，另有插件已写入 `priority`，则保存后的相关字段如下。

```json
{
  "title": "订单",
  "extension_data": {
    "priority": 1,
    "review_stage": "done",
    "title": "本周评审"
  }
}
```

- 同一会话的所有插件共享 `extension_data`，平台不添加包 ID 层。插件自行约定字段名。名称与平台字段相同时，写入仍仅影响 `extension_data` 内的键。
- 同名键由最后一次写入整体覆盖，未传的键保留。对象和数组整体替换。`None` 写为 JSON `null`，不表示删除。空对象 `{}` 不产生写入。没有实际写入时，平台不预留 `extension_data`。
- `session.list`、`project.get_sessions`、`project.pinned_sessions`、`project.get_cron_sessions` 和 `session.archived.list` 通过 `to_session_info()` 统一返回顶层 [`tags`](S_23_session-tags.md) 和 `extension_data` 副本。缺失或无效时分别返回 `[]` 和 `{}`，不写回存档。嵌套的 `extension_data.tags` 不覆盖平台标签。列表读取不触发 `session.metadata` 或 `session.tags` 事件。
- 在 `session.create` 内，调用完成表示已暂存。完整事件链放行时一起首次保存，拒绝时丢弃暂存内容。
- 在其他已绑定会话的 Handler 内，成功返回时更新已经写入当前会话。缺少会话存档时不能写入。
- 2026-12-26 修订。插件可通过 [`await ops.session.metadata()`](S_27_session-metadata.md) 读取已落盘的扩展字段。创建期间的暂存值在首次保存后才可查询。平台不会将扩展数据应用于模型、权限或其他会话配置。

## 6. 创建时添加标签

在同一个 Handler 中可同时写入扩展字段和会话标签。

```python
async def on_create(self, event, ops, next_handler):
    await ops.session.update_metadata({"review_stage": "pending"})
    await ops.session.tag("待评审")
    return await next_handler(event)
```

在 `next_handler` 前后都可以通过 `await ops.session.tags()` 查询本次创建的标签。标签操作仍经过 `session.tag` 和 `session.tags` 事件。默认处理器的暂存与保存规则见[标签规约 S-TAG-15](S_23_session-tags.md)。`update_metadata({"tags": [...]})` 仅更新 `extension_data.tags`，平台标签使用顶层 `tags`。

[调用链与验证](../../../feature-impl/F_20261224_1026_session-create.md) · [可安装示例](../../../../../examples/extensions_v2/session_create/README.md)
