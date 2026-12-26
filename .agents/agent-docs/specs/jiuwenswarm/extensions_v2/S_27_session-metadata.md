---
id: S_27_session-metadata
title: 会话属性查询契约（session.metadata、id、surfaces、version）
type: S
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
---

# 会话属性查询

## 1. 入口和作用域

四个方法都在扩展 Handler 中异步调用，无需传参数。宿主把已确认的会话绑定到 `ops.session_context`，调用方不能指定另一个会话。只有 `metadata()` 分发查询事件。

| 方法 | 返回值 | 来源 |
| --- | --- | --- |
| `await ops.session.id()` | `str` | 当前 Handler 绑定的 `session_id` |
| `await ops.session.metadata()` | `dict` 或 `None` | 当前会话已保存的公开元数据，经 `session.metadata` 查询链处理 |
| `await ops.session.surfaces()` | `list[str]` | 本 Worker 中仍与该会话关联的界面类型 |
| `await ops.session.version()` | `dict[str, str]` | 运行宿主的版本和可用构建信息，可在没有会话的 Handler 中调用 |

无会话绑定时，前三个方法抛出 `RuntimeError`。直接读取的三个方法不产生同名事件。安装示例包才会提供示例命令，四个 Ops 由平台提供。

## 2. session.metadata

2026-12-26 修订。默认查询按当前绑定会话 ID 返回原有 24 个公开字段。存档中有扩展字段时，额外返回 `extension_data`。表中的缺省值用于缺少相应字段的旧会话。

沿用[会话查询公共协议](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md)。事件输入为 `{}`。默认链为匹配的 USER → 查询 BUILTIN → `session_query_core`。成功时事件输出 `{"value": 对象或 null}`，Ops 只返回其中的值。USER 可返回 `{"deny": "原因"}`，Ops 调用方收到 `SessionQueryDenied`。二者互斥。

| 公开字段 | 类型与缺省值 | 含义 |
| --- | --- | --- |
| `session_id` | str，宿主绑定 ID | 必须与当前会话一致，包括 USER 返回的对象 |
| `title` | str，空串 | 存储的会话标题 |
| `type` | str，`chat` | 普通会话为 `chat`，群聊为 `group_chat` |
| `mode` | str，`unknown` | 会话的执行模式，例如 `agent.work.normal` |
| `work_mode` | str，`work` | 平台工作模式，沿用 SessionInfo 的默认值 |
| `project_id` | str，空串 | 关联的项目 ID |
| `channel_id` | str，空串 | 会话保存的渠道标识，例如 `web` 或 `tui`。当前关联的界面由 `surfaces()` 提供 |
| `project_dir` | str，空串 | 保存的项目目录，可能包含本地路径。当前工作目录通过 `cwd()` 查询 |
| `model` | str，空串 | 已保存的模型名称。仅保存模型选择引用时可以为空，不解析引用或激活模型 |
| `model_mode` | `auto`、`manual` 或 null | 自动或手动选择模型。未记录有效选择方式时为 null |
| `moa_enabled` | bool，false | 会话保存的多模型协作开关 |
| `team_name` | str，空串 | 会话关联的团队名称 |
| `team_template_id` | str，空串 | 建立团队时使用的模板 ID |
| `round_id` | int，0 | 已保存的轮次编号。已提交的用户轮数通过 `turns()` 查询 |
| `status` | str，空串 | 最后保存的状态，例如 `idle`。实时运行状态通过 `state()` 查询 |
| `persist_session` | bool，false | 创建会话时保存的持久化选项。即使为 false，磁盘上仍可存在会话元数据 |
| `cron_id` | str，空串 | 关联的定时任务 ID |
| `created_at` | 数字或 null，缺省 0 | 会话创建时间，Unix 秒 |
| `last_message_at` | 数字或 null，缺省 0 | 最近一条消息的时间，Unix 秒 |
| `last_user_message_at` | 数字或 null，缺省 null | 最近一次用户输入的时间，Unix 秒 |
| `message_count` | int，0 | 元数据记录的消息数，用户轮数由 `turns()` 提供 |
| `pinned` | bool，false | 会话是否置顶 |
| `pin_order` | int，0 | 置顶排序值 |
| `tags` | 字符串数组，`[]` | 会话当前已保存的标签，沿用 [S_23](S_23_session-tags.md) |
| `extension_data` | JSON 对象，可选 | 同一会话的插件通过 [`ops.session.update_metadata()`](S_28_session-create.md) 保存的共享字段。缺失或为空对象时省略。嵌套键保留原名，即使与平台字段同名也不覆盖顶层值 |

CORE 通过 `read_metadata_with_status(cache_bust=True)` 读取已落盘内容，复用 `to_session_info` 和同一份元数据，只返回表中字段。默认查询不读取消息历史，不访问 Git 或运行中的会话实例。用户身份、权限配置、渠道和投递上下文、模型选择对象及内部检查点不公开。请求级 `SessionContext.metadata` 提供当前调用的上下文，两者用途不同。调用方得到独立副本，修改本地返回值不会保存。标签写入仍使用 `ops.session.tag(...)`。

会话不存在、已删除、已归档或无资料时返回 `None`。文件读取或解析失败报 `METADATA_READ_FAILED`，存储 ID 与绑定冲突报 `METADATA_BINDING_MISMATCH`。路径越界，或宿主和存储同时提供的 `channel_id`、`user_id` 任一不一致时报 `METADATA_ACCESS_DENIED`。只提供会话 ID 的事件仍可查询。完成事件链后，返回对象的 ID 与绑定不符报 `INVALID_QUERY_RESULT`。

## 3. 直接读取

`surfaces()` 按当前会话筛选 `SessionAssociationStore.for_session` 的关联记录。同类型多个窗口只列一次，有 `terminal` 时放在首位，其余按关联记录遍历顺序排列。支持的类型沿用 `RenderSurface`，即 `terminal`、`desktop`、`mobile`、`vscode`。当前 Web 渠道映射为 `desktop`。没有关联或没有界面提供方时返回 `[]`。不返回客户端 ID、窗口 ID 或视口详情。

`version()` 返回 `version`（宿主运行包完整版本）和 `base`（构建配置中的基础版本）。有有效构建日期时附带 `builtAt`，格式为 `YYYY-MM-DD`。本项目只保存日期，缺失时省略该字段。会话代次由 `ops.session.state()` 提供。
