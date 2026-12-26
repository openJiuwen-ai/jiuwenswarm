---
id: F_20261214_1744_session-metadata
title: session.metadata 事件与会话属性查询 Ops
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/extensions_v2
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/extensions_v2/handler_ops/session_ops.py
  - jiuwenswarm/extensions_v2/event_types/session_queries.py
  - jiuwenswarm/extensions_v2/query_dispatch.py
  - jiuwenswarm/server/runtime/session/query_views.py
  - jiuwenswarm/server/runtime/session/query_metadata.py
  - jiuwenswarm/server/worker/execution_host.py
  - examples/extensions_v2/session_metadata/
  - tests/unit_tests/extensions_v2/test_session_metadata.py
  - tests/unit_tests/extensions_v2/test_session_query_events.py
  - tests/unit_tests/extensions_v2/test_session_start.py
  - tests/unit_tests/extensions_v2/test_session_authorize.py
designs: []
design_note: 沿用会话查询链和已有关联记录，公开当前会话的基础属性与宿主版本。
path_time: '17:44'
path_time_note: 保留原稳定 ID 和原文件名的分钟精度。
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；固定 Git 原稿见 migration_revision / migration_blob。
path_topic: session-metadata
path_date: '2026-12-14'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261214_1744_session-metadata.md
  migration_revision: 334c7e38a8123a24ea4d74da7678aec4b58f1491
  migration_blob: 651a39366af21bad09e679488bd910605775823c
  migration_sha256: 6cc3c3dc476cf0b0179eba5c2383671797cd08ebc6475a387aaca3134700eca9
- migration_source: .agents/agent-docs/features/F_20261214_1744_session-metadata.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 651a39366af21bad09e679488bd910605775823c
  migration_sha256: 6cc3c3dc476cf0b0179eba5c2383671797cd08ebc6475a387aaca3134700eca9
migration_source: .agents/agent-docs/features/F_20261214_1744_session-metadata.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 651a39366af21bad09e679488bd910605775823c
migration_sha256: 6cc3c3dc476cf0b0179eba5c2383671797cd08ebc6475a387aaca3134700eca9
---

# session.metadata 事件与会话属性查询 Ops

| 项 | 值 |
| --- | --- |
| 修订日期 | 2026-12-26 |
| 字段和默认值 | [S_27 会话属性查询](../specs/jiuwenswarm/extensions_v2/S_27_session-metadata.md) |
| 事件公共行为 | [S_08 会话查询](../../../jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md) |
| 可安装示例 | [session_metadata](../../../examples/extensions_v2/session_metadata) |

## 1. 范围、状态与依据

一个插件希望在用户切换会话时读出当前会话的标题、标签和可见界面，并在诊断命令中显示宿主版本。插件可在 `session.attach`、`session.start` 等 Handler 内直接调用四个方法。平台提供绑定，插件不需要拼接文件路径或从前端接收会话 ID。

## 2. 能力说明与 Claude 对照

| 方法 | 谁提供数据 | 何时使用 |
| --- | --- | --- |
| `await ops.session.metadata()` | Server 根据绑定 ID 读取已保存的公开资料 | 显示标题、项目、模型配置、团队、标签和置顶等资料，允许 USER 统一调整展示值 |
| `await ops.session.id()` | Handler 的 `SessionContext.session_id` | 只需当前会话 ID 时直接读，不访问文件 |
| `await ops.session.surfaces()` | Worker 当前的界面关联记录 | 判断会话是否仍有关联的界面。同一类型多个窗口只占一项 |
| `await ops.session.version()` | 运行包版本与构建配置 | 插件诊断宿主版本，适配不同构建 |

三个直接读取的方法参考 [Claude Mods Session API](https://github.com/anthropics/claude-code/blob/bf2323b3021c9d3db7a31e1e7d61068c3f704497/mods/types/claude-code.d.ts#L2302-L2325) 和[版本字段](https://github.com/anthropics/claude-code/blob/bf2323b3021c9d3db7a31e1e7d61068c3f704497/mods/types/claude-code.d.ts#L9142-L9167)。本项目的构建日期精确到天。`session.metadata` 是 JiuwenSwarm 的会话查询扩展。

## 3. 事件契约

只有 `ops.session.metadata()` 触发同名事件。输入为 `{}`。平台将 `SessionContext` 作为 `bus.trigger` 的第二个参数传递。插件可以订阅 `session.metadata` 统一处理查询，也可以只在其他 Handler 中调用方法。查询不产生变更通知。

| 层级 | 实际职责 |
| --- | --- |
| USER | 调用 `await next_handler(event)` 获取下游结果，按需要隐藏展示字段或返回 `{"deny": "原因"}`。在本查询内再次调用 `metadata()` 会触发重入检查 |
| BUILTIN | `session_query_builtin` 在放行前后计时，复制结果，记录事件名、调用包及耗时 |
| CORE | `session_query_core` 读取受信绑定，将读取结果封装为 `{"value": ...}`。资料暂缺时返回 `{"value": null}` |

调用方得到 `value` 本身。USER 修改展示内容必须保留公开字段结构和原会话 ID。拒绝时调用方捕获 `SessionQueryDenied`。插件需要调整展示值时，建议复制下游返回对象后修改指定字段。直接构造旧版 13 个字段的对象将无法通过当前校验。公开的 `project_dir` 可以包含本地路径，展示或分享时可按需隐藏。用户身份、凭据、投递路由及内部检查点都在公开字段之外。

## 4. 方法契约

四个方法均为无参异步方法。以下是示例命令在会话 A 中将四个结果组合后的 JSON，外层字段由示例插件组装。`metadata` 对象即 `await ops.session.metadata()` 的结果。

```json
{
  "session_id": "A",
  "metadata": {
    "session_id": "A",
    "title": "评审订单模块",
    "type": "chat",
    "mode": "agent.work.normal",
    "work_mode": "work",
    "project_id": "default",
    "channel_id": "web",
    "project_dir": "",
    "model": "",
    "model_mode": null,
    "moa_enabled": false,
    "team_name": "",
    "team_template_id": "",
    "round_id": 0,
    "status": "idle",
    "persist_session": false,
    "cron_id": "",
    "created_at": 1797815000,
    "last_message_at": 1797815100,
    "last_user_message_at": 1797815080,
    "message_count": 4,
    "pinned": false,
    "pin_order": 0,
    "tags": ["review"]
  },
  "surfaces": ["desktop"],
  "version": {"version": "0.2.10", "base": "0.2.10"}
}
```

`metadata` 为空表示没有可用的已保存资料。`surfaces` 为空表示当前没有已知关联。构建提供日期时 `version` 对象还包含 `builtAt`。运行会话的状态和代次通过 `ops.session.state()` 查询。

## 5. 接入与兼容方案

启动时 `register_session_query_events` 和 `register_session_query_handlers` 从 `SESSION_QUERY_EVENTS` 注册事件、默认处理和共享 BUILTIN。`register_session_ops` 通过现有 `ops.build` 一次登记会话方法。插件只需注册自己的 Handler。

```text
用户发送 /session_metadata
  → 平台触发 server.run_command，绑定 SessionContext(A)
  → 示例 SessionMetadataProbe.on_command(event, ops, next_handler)
    ├─ id() → 已绑定的 session_id
    ├─ metadata() → session_query_method → dispatch_session_query
    │   → bus.trigger(Event("session.metadata", {}), context_A)
    │   → USER on_query → BUILTIN session_query_builtin → CORE session_query_core
    │   → read_session_query → 在线程中执行 read_session_metadata_view
    │   → read_metadata_with_status → to_session_info → 选取 24 个公开字段，有扩展字段时附带 extension_data
    │   ← CORE 包装 value → BUILTIN → USER → 校验会话 ID、解包和复制
    ├─ surfaces() → WorkerExecutionHost.session_surfaces → associations.for_session(A)
    └─ version() → 复制注册时取得的宿主版本信息
  ← 命令 Handler 返回 JSON 文本
```

CORE 沿用已有读取服务。模型、项目及团队等字段复用 `to_session_info`，渠道、团队模板、轮次编号、状态、持久化选项与标签取自同一份元数据。缺少模型选择方式时返回 `null`，缺少保存状态时返回空串。查询不触发迁移写回，也不额外读取历史、访问 Git 或查询 Runtime。保存的元数据与 `ops.session_context.metadata` 含义不同，后者只提供本次事件携带的上下文。即使 `session.start` 没有用户或渠道信息，也可通过绑定 ID 查询。双方都有归属信息且值冲突时拒绝访问。

## 6. 验收与边界

- 扩充字段后，在 Windows 上重新安装示例，通过 Web Gateway、Front 和 Worker 执行 10 次 `/session_metadata`，并在 `session.attach` 中直接查询。两种入口都拿到 24 个字段。用已保存的会话文件逐项对照，修改本地标题和标签后再次查询，原文件内容未变。
- 用隔离会话对默认查询计数，单次 Ops 调用一次 `read_metadata_with_status`，未调用历史、Git、模型或运行状态读取方法。用两个会话的文件副本做 20 并发、共 200 次查询，ID 和标签均对应各自的会话。

- 安装[示例插件](../../../examples/extensions_v2/session_metadata/README.md)，在 A 添加 `review` 标签，在 A、B、A 依次发送 `/session_metadata`，检查绑定 ID、标签及 `surfaces`。移除标签后重查应为空。
- 实际 Web Gateway、Front 和 Worker 联调验证了 A → B → A 的隔离。生命周期插件在 `session.start` 和 `session.attach` 中可读到当前资料。唯一界面离开后在 `session.detach` 中读取原会话，关联类型为 `[]`。普通对话使用本地模型协议模拟服务。
- [插件安装和结果测试](../../../tests/unit_tests/extensions_v2/test_session_metadata.py)覆盖无归属信息、归属冲突、返回副本、界面去重与移除。[公共链测试](../../../tests/unit_tests/extensions_v2/test_session_query_events.py)覆盖同名事件和 USER 拒绝。
- `/session_metadata` 的命令 Handler 直接处理查询异常，避免命令被当作普通消息交给模型。在 AgentServer 安装示例后通过 Gateway 发送命令，其他插件明确拒绝时返回 `{"error":"DENIED"}`，存储的 `tags` 为 `null` 时返回 `{"error":"METADATA_UNAVAILABLE"}`。两次命令均未产生模型请求。
- 当前只读已提交的资料，读取本身不写回。发送命令的正常对话记录仍可能更新标题、最近消息时间和计数。
