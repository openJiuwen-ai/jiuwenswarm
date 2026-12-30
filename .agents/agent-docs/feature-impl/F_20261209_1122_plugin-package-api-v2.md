---
id: F_20261209_1122_plugin-package-api-v2
title: Agent 插件接口 v2
type: F
author: "ray_le"
author_email: "lilei336@huawei.com"
modules:
  - jiuwenswarm/server
  - jiuwenswarm/server/runtime
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/common/schema
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/server/runtime/extension_package_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/management_requests.py
  - jiuwenswarm/server/runtime/agent_adapter/management_routes.py
  - jiuwenswarm/channels/web/frontend/src/services/pluginPackagesApi.ts
designs: []
design_note: 本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。
path_time: '11:22'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261209_1122_plugin-package-api-v2.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: plugin-package-api-v2
path_date: '2026-12-09'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261209_1122_plugin-package-api-v2.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 1348c37ac0e8355a9421578dda992699a325c2ff
  migration_sha256: 15eb8ef3571fe7929af429739ccde5ebc7009d002365a371f445710029359c31
- migration_source: .agents/agent-docs/features/F_20261209_1122_plugin-package-api-v2.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 1348c37ac0e8355a9421578dda992699a325c2ff
  migration_sha256: 15eb8ef3571fe7929af429739ccde5ebc7009d002365a371f445710029359c31
migration_source: .agents/agent-docs/features/F_20261209_1122_plugin-package-api-v2.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: 1348c37ac0e8355a9421578dda992699a325c2ff
migration_sha256: 15eb8ef3571fe7929af429739ccde5ebc7009d002365a371f445710029359c31
---

# Agent 插件接口 v2

## 范围

Web 前端与 AgentServer 之间的 `plugin_packages.*` 接口：插件包的列表、详情、编辑、导入、安装与卸载。系统插件（`extensions.v2.*`）与 Office 加载项属于其他资源族，不在本文范围。

## 接口一览

| 接口 | 用途 |
|---|---|
| `plugin_packages.list` | 列表、筛选、搜索、排序、分页 |
| `plugin_packages.show` | 详情 |
| `plugin_packages.update` | 编辑本地插件包 |
| `plugin_packages.uninstall` | 批量卸载 |
| `plugin_packages.import_local` | 从服务端本地路径导入插件包 |
| `plugin_packages.create` | 创建本地插件包 |
| `plugin_packages.install` | 安装插件包 |
| `chat.send` 的 `plugin_names` | 设置本轮会话加载的插件 |

## 通用约定

### 传输

WebSocket 一问一答，失败响应 `ok=false`，`payload` 含 `type`、`error`、`code`。

### 资源字段

`list` / `show` 共用；标为 Hub 的字段仅市场卡片返回。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 本地包为目录名；市场资源为 Hub `asset_id` |
| `package_name` / `packageName` | string | 运行时包名；市场卡片未安装时回退 `id` |
| `display_name` / `description` | string | 单语显示名、描述，中文优先 |
| `display_name_i18n` / `description_i18n` | `{zh,en}` | 双语对象 |
| `displayName` / `displayDescription` | string \| `{zh,en}` | 包清单原文 |
| `category` | string | 分类标签；未知为 `""` |
| `source` | string | `builtin` / `hub` / `local`；`enterprise` 为兼容保留值 |
| `editable` | bool | 仅用户自建或上传的本地包为 `true` |
| `installed` | bool | 是否已安装 |
| `version` / `installedVersion` | string | 当前目录/可安装版本；已安装 Hub 插件回退安装版本；本地/内置包列表不返回，详情为包内版本 |
| `connection_state` | string | `connected` / `connecting` / `disconnected`，表示依赖连接器是否就绪 |
| `update_time` | int | 内容更新时间，Unix 毫秒；未知为 `0` |
| `avatar` | string | 图标 URL 或 data URL；无图标为 `""` |
| `publisher_name` / `install_count` / `view_count` / `like_count` / `star_count` / `hot_score` | — | Hub 指标 |
| `tags` / `tags_i18n` | string[] / `{zh,en}[]` | 标签 |
| `default_enabled` | bool | 仅已安装的记忆插件返回 |

### 页面范围与来源

| 枚举 | 取值 | 说明 |
|---|---|---|
| `filter` | `plaza` / `mine` | `plaza`=内置货架 + Hub 市场；`mine`=已安装 + 本地草稿；不传返回全量 |
| `filter`（兼容） | `builtin` / `builtin+hub` / `local` | `builtin` 仅内置；`builtin+hub` 等价 `plaza`；`local` 等价 `mine` |
| `source` | `builtin` / `hub` / `local` | 来源筛选；`enterprise` 为兼容保留值，当前不产生卡片 |

| 取值 | 含义 | 兼容输入 |
|---|---|---|
| `builtin` | 内置货架或已安装内置 | `built_in` |
| `hub` | Hub 市场卡片或市场安装 | `hub` |
| `local` | 用户创建或上传 | `customize` |
| `enterprise` | 兼容保留；当前不产生卡片 | `preset` / `enterprise_preset` |

规则：`filter` 决定取数范围，`source` 只在该范围内筛选；插件没有企业目录源参数；兼容值不能跨接口复用。

### 分页与排序

- `page` 不传返回全量，`page_size` 默认 20、最大 100；响应返回 `total`、`page`、`page_size`、`has_more`。
- 传 `source`、`category` 或 `installed` 时 `total` 为过滤后匹配数；页码越界返回空 `items`，`total` 不变。
- `degraded=true` 表示市场目录不可用且无缓存；`truncated=true` 表示超过本次拉取上限。
- 不传 `sort_by` 保留目录既有顺序。
- `update_time`：缺失按 `0`，同值按 `package_name` 升序。
- `name`：按 `display_name` 排序，中文优先、缺失回退 `package_name`，不区分大小写；有中文本地化时按拼音，否则按 Unicode 码点；`asc`=A-Z，`desc`=Z-A。
- `hot_score` / `install_count`：缺失或非法按 `0`，同值按 `package_name` 升序；界面仅降序、仅广场展示。
- 广场默认 `hot_score desc`，我的默认 `update_time desc`；排序在合并结果集上执行，翻页稳定。

### 更新时间

`update_time` 表示内容最后变更时间，不是安装或连接时间。

| 资源 | 取值 |
|---|---|
| 本地创建 / 上传导入 / 编辑 | create / import / update 时写入 |
| 内置 | manifest `update_time` → `manifest.json` 修改时间 |
| Hub 卡片 | Hub 列表或详情的 `update_time` |
| 已安装的 Hub 包 | 当前安装版本的 Hub `update_time` → manifest `update_time` → `manifest.json` 修改时间 |

无法解析时为 `0`，排序按最旧处理。

## 接口明细

### `plugin_packages.list`

请求字段：

| 字段 | 说明 |
|---|---|
| `filter` | 缺省全量；`plaza` / `mine`；兼容值见通用约定 |
| `source` | 来源筛选，数组或逗号串 |
| `category` | 分类标签；`""`/`all` 不限，`other` 为未分类，`category_id` 按[连接器接口文档](F_20261209_1122_mcp-api-v2.md)附录映射 |
| `query` | 关键词；空白不搜索 |
| `installed` | 安装态过滤 |
| `page` / `page_size` / `sort_by` / `order` | 见通用约定 |
| `cache_mode` / `refresh` | 市场目录缓存控制 |

响应 `payload.type="list"`：

| 字段 | 说明 |
|---|---|
| `items` | 资源列表 |
| `packages` | 与 `items` 同值的兼容别名 |
| `total` / `page` / `page_size` / `has_more` | 分页信息 |
| `degraded` / `truncated` | 目录降级、截断标记 |
| `categories` | `{category,count}`，在 `category` 过滤前计算，受 `filter`/`source`/`query` 影响；可选 |
| `cache` | 目录缓存元数据；存在时返回 |

语义：

- `plaza` 为内置货架 + Hub 市场，同一 `id` 只返回一张卡，已安装卡回填 `installed=true`。
- `mine` 为已安装的内置/Hub 插件 + 用户创建或上传的本地包；未安装的本地草稿仍返回。
- `installed` 为 `true`/`false` 时分别只返回已安装/未安装（本地草稿与市场卡片），`categories` 同口径。
- manifest 损坏或类型不符的包跳过，不阻塞整次列表。
- 搜索匹配包名、显示名与描述的中英文、分类、标签；不区分大小写，空格分词后全部命中；市场侧用同一关键词查询 Hub，与本地卡片合并后再过滤、排序、分页；直接查询目录，不使用缓存。

失败：`PLUGIN_BAD_REQUEST`、`PLUGIN_INTERNAL`。

### `plugin_packages.show`

请求 `{id}`：本地包名或市场 `asset_id`。响应 `payload.package` 为适用的资源字段，另加：

| 字段 | 类型 | 说明 |
|---|---|---|
| `pending_connectors` | string[] | 未就绪的连接器名 |
| `details` | string | 详情文本（README 摘要） |
| `skills` / `tools` / `rails` | object[] | 能力卡片：`{id, displayName, displayDescription, avatar?}` |
| `mcps` | object[] | 连接器或包内 MCP 卡片，额外含 `kind`：`package` / `connector` |
| `quickInputs` | string[] | 快捷输入 |
| `persona` | string | Hub 资料提供的专家人设；无则空串 |

早期设计中的 `memory_access` 字段未实现，现已弃用。`plugin_packages.show` 不返回记忆服务状态。

失败：`PLUGIN_NOT_FOUND`、`PLUGIN_BAD_REQUEST`、`PLUGIN_INTERNAL`。

### `plugin_packages.update`

请求字段：

| 字段 | 说明 |
|---|---|
| `id` | 本地包名 |
| `new_id` | 新包 ID；省略或相同表示不重命名；须通过目录名校验且不与现有本地/内置包冲突 |
| `name` / `description` | 新显示名、描述；须非空，显示名不得与现有插件重复（排除自身） |
| `skills` | 省略保持原值；`[]` 清空；新加入项须为工作空间已有技能，包内同名技能可直接保留 |
| `mcps` | 省略保持原值；`[]` 清空；每项须为本地已安装连接器；包内自带 MCP 不受影响 |

至少提供 `name`、`description`、`new_id`、`skills`、`mcps` 之一；校验通过后一次性写入，失败不保留部分修改。仅 `editable=true` 的本地包可编辑。

成功 `payload.type="updated"`，`item` 含 `id`、`update_time`，重命名时含 `previous_id`。

失败：`update_failed` / `PLUGIN_NOT_FOUND`；`update_failed` / `PLUGIN_NOT_EDITABLE`（非本地包）；`PLUGIN_BAD_REQUEST`（字段非法、名称重复、ID 冲突、技能不存在、连接器未安装）；`PLUGIN_INTERNAL`。

### `plugin_packages.uninstall`

请求 `{ids?, id?, names?}`；`ids` / `id` 二选一，`ids` 也接受 `names`。

行为：

- 删除用户侧包体与市场条目。
- 内置卸载后列表仍返回该 `id` 且 `installed=false`；本地包卸载后从列表消失。
- 连接器为全局共享资源，不随插件卸载；包声明过连接器时返回 `notice`。
- 已加载到会话的插件先卸载运行实例。
- 同名包同时存在于内置货架与本地目录时视为冲突，返回错误，不静默选择。

部分条目失败时整体仍 `ok=true`；`payload.type="uninstalled"`，含 `results[]`（`id`、`source`、`ok`、失败时 `code`/`error`）与可选 `notice`。空 `ids` 或参数非法为 `PLUGIN_BAD_REQUEST`。

### `plugin_packages.import_local`

请求 `{path}`：服务端绝对路径或 `~/...`，支持 zip / tar / tar.gz 或含 `manifest.json` 的目录。

校验规则：

- 压缩包成员不得包含 `..`、绝对路径或符号链接。
- 包根须含 `manifest.json` 且 `package_type="plugin"`。
- 包 `id` 与显示名不得与现有插件重复。
- 声明的宿主机连接器无法解析时导入失败，并删除已复制的包。

成功 `payload.id`。失败：`PLUGIN_BAD_REQUEST`（路径、manifest、类型、重复、连接器不存在）；`PLUGIN_INTERNAL`。导入只上架，安装需另调 `plugin_packages.install`。

### 创建、安装与会话加载

`plugin_packages.create` 请求：

| 字段 | 说明 |
|---|---|
| `id` | 包名；不得与现有内置或本地包冲突 |
| `name` | 单语名称，同时写入 `display_name`；不得重复 |
| `description` | 单语描述 |
| `skills` | 可为 `[]`；每项须为工作空间已有技能 |
| `mcps` | 连接器名数组，缺省 `[]` |

重复时返回 `PLUGIN_BAD_REQUEST`。创建后 `installed=false`、`source=local`、`update_time` 为创建时间。

`plugin_packages.install` 请求：

| 字段 | 说明 |
|---|---|
| `id` | 包 ID 或市场 `asset_id` |
| `from_hub` | 强制走市场下载 |
| `replace_local` | 用市场版本替换冲突的本地包 |
| `local_fingerprint` | 替换确认用的本地指纹 |

依赖连接器未就绪时返回 `ok=false` + `payload.pending_connectors`，续连后幂等重试；本地包冲突等需二次确认的场景返回 `payload.error_code` / `conflict`。

`chat.send` 的 `plugin_names` 为本轮加载的插件数组；缺省或 `[]` 卸载本会话全部插件。每项须 `installed=true` 且声明的连接器 `connected`，否则返回 `chat.error` 并拒绝本轮请求。

## 错误码

| code | 接口 | 含义 |
|---|---|---|
| `PLUGIN_NOT_FOUND` | show / update / uninstall | 包不存在 |
| `PLUGIN_NOT_EDITABLE` | update | 非本地包，不可编辑 |
| `PLUGIN_BAD_REQUEST` | 全部 | 参数非法或字段校验失败 |
| — | install / chat.send | 连接器未就绪：`ok=false` + `pending_connectors` |
| `PLUGIN_INTERNAL` | 全部 | 内部错误 |

## 兼容输入

- `filter=builtin|builtin+hub|local` 按通用约定映射。
- `source=built_in|customize|preset|enterprise_preset` 归一为新值；`source=enterprise` 兼容保留，当前不产生卡片。
- 不传 `filter` 返回内置 + Hub + 本地全量；不传 `page` 返回全量；不传 `sort_by` 保留目录顺序。
- `packages` 与 `items` 同值；`packageName` / `displayName` / `displayDescription` 与对应 snake_case 字段同源返回。
- 单条 `uninstall {id}` 等价 `ids:[id]`。

分类标签与连接器接口文档附录相同：本地包读取 manifest 的 `category`，缺失为 `""`；Hub 卡片使用 Hub 分类名；已安装包按 Hub 目录回填。

## 验证

本文为接口契约整理，未改代码。2026-12-09 按实现文件核对接口方法、来源枚举、分页排序与错误码；未运行真实插件安装联调。
