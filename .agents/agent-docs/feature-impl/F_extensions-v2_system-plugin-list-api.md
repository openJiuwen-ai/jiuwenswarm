---
author_note: 原稿正文及署名信息完整保留；结构化作者待核实，不在迁移时推断。
designs: null
author: null
files: []
type: F
title: 系统插件接口 2.0 开发方案
design_note: 历史原稿无已登记本仓 D 声明，保留未知状态；正文方案依据保持。
legacy_id: F_36_system-plugin-list-api
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；无可靠创建日期时不使用修订或迁移日期。
path_topic: extensions-v2_system-plugin-list-api
path_date: null
modules: []
id: F_extensions-v2_system-plugin-list-api
migration_previous_sources:
- migration_source: jiuwenswarm/extensions_v2/docs/features/F_36_system-plugin-list-api.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 4df353f9f4e4ab8bcaca09f1d4b550c074bf6265
  migration_sha256: e29d5015c796e342c322461ab1dd7a2aeaa4b24a5662171044bea95ec023d1be
migration_source: jiuwenswarm/extensions_v2/docs/features/F_36_system-plugin-list-api.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: 4df353f9f4e4ab8bcaca09f1d4b550c074bf6265
migration_sha256: e29d5015c796e342c322461ab1dd7a2aeaa4b24a5662171044bea95ec023d1be
---

# 系统插件接口 2.0 开发方案

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 / 编号 | feature / F_36 |
| 最近修订 | 2026-12-09 |
| 状态 | 已实现 |
| 接口规约 | [S_21 系统插件列表与批量操作接口](../../../jiuwenswarm/extensions_v2/docs/specs/S_21_system-plugin-list-api.md) |
| 基础协议 | [S_02 后端包管理协议](../../../jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md) |
| 关联特性 | [F_34 系统插件启用状态](F_extensions-v2_system-plugin-enable.md)、[F_35 系统插件还原](F_extensions-v2_system-plugin-recovery.md) |

## 1. 目标与范围

系统插件与连接器、Agent 插件使用同一套市场列表交互：服务端来源/分类/搜索/排序/分页、
更新时间展示，以及“我的扩展”中的批量启用、停用和卸载。

本期交付：

- `extensions.v2.catalog` 增加 `filter`、`source`、`installed`、`category`、`query`、`page`、
  `page_size`、`sort_by`、`order`，保留 `scope`、`refresh`。
- 系统插件卡片补充 `source=builtin|hub|local`、`category`、`update_time`。
- `extensions.v2.uninstall`、`extensions.v2.set_enabled` 增加 `package_ids` 批量形态，
  逐项返回结果；批量启停跳过已处于目标状态的项，批量卸载先停用已启用项。
- 前端系统插件子页改用服务端列表参数，与 Agent 插件子页共享分页、排序和搜索交互。

不在本期范围：

- 系统插件编辑。系统插件内容由包作者维护，升级通过安装新版本完成。
- 系统插件 HTTP 北向映射。继续通过现有 WebSocket 管理 RPC。
- 安装、导入、详情、文件预览、版本切换和恢复快照的语义变化。

## 2. 复用基线

| 已有能力 | 复用方式 |
| --- | --- |
| `server/runtime/marketplace/listing.py` | 直接复用 `normalize_sources`、`filter_cards`、`sort_cards`、`paginate`、`build_category_facets`、`CatalogResult`。 |
| `extensions_v2/management/catalog.py` | 继续由 `list_catalog`/`list_mine` 生成系统插件卡片；只补卡片字段和来源值。 |
| `extensions_v2/management/hub_catalog.py` | Hub 卡片补 `category`、`update_time`；目录查询和缓存继续使用 `list_hub_system_plugins`。 |
| `extensions_v2/management/adapter.py` | 在同一适配器内解析新增参数，不新增 RPC 方法。 |
| `systemPluginStore.ts` | 增加列表元数据和参数复用，沿用现有安装/启停/卸载 action。 |
| `MarketplacePage.tsx` | 系统插件子页复用 Agent 插件的服务端列表、滚动加载和选择模式。 |

不新建平行目录服务、不复制过滤/排序逻辑，也不改 Core 的包管理生命周期。

## 3. 后端设计

### 3.1 请求解析

参数与校验以 [S_21](../../../jiuwenswarm/extensions_v2/docs/specs/S_21_system-plugin-list-api.md) 为准；`_Request` 只承载新增列表字段。
`source` 先经共享 `normalize_sources`，再把 `preset`/`enterprise` 归一到 `builtin`。未知键继续拒绝，
避免把安装参数误传进列表请求。

### 3.2 列表流水线

`_dispatch` 的 `catalog` 分支：

1. `list_catalog` 或 `list_mine` 生成本地卡片。
2. `scope=catalog` 时追加 Hub 卡片，按 `id`/`packageName` 去重，保持既有规则。
3. 计算来源过滤后的分类 facet。
4. 依次执行来源/分类/关键字过滤、排序、分页。
5. 返回 `packages`/`items` 与列表元数据；`cache` 只在有值时返回。

`total` 使用过滤后的匹配数；系统插件没有 Hub 分页截断，`truncated` 为 `false`。
Hub 不可用时维持现有降级行为，返回本地卡片并标记 `degraded=true`。

### 3.3 卡片字段

卡片按 [S_21](../../../jiuwenswarm/extensions_v2/docs/specs/S_21_system-plugin-list-api.md) 输出 `source`、`category`、`update_time`。
`catalog._summary` 从 `origin`/`display`/安装台账投影，`hub_catalog.hub_card` 从
`HubAssetSummary` 取分类名与更新时间；Hub 安装时把资源 `update_time` 写入安装台账，
不使用 `installed_at`。

### 3.4 批量操作

适配器在单包分支前处理 `package_ids`：

- `_batch_uninstall`：逐项读取当前卡片；已启用项先调用单包 `set_enabled(false)`，
  再调用单包 `uninstall`。每项捕获 `PackageNotFound`、`HubNotFoundError`、
  `ExtensionFailure` 和参数错误，写入 `results` 后继续。
- `_batch_set_enabled`：逐项读取当前卡片；`enabled` 已等于目标值时返回
  `skipped=true`，不调用管理器；其余复用单包 `set_enabled`。
- 聚合 `reports` 供现有通知和日志使用；`results` 按请求顺序返回。
- 单包请求路径完全保留，批量请求不接受 `version`。

## 4. 前端设计

### 4.1 服务层

`extensionsV2Api.catalog` 增加可选列表参数，并把响应的 `total/page/page_size/has_more/
degraded/truncated/categories` 挂到返回数组上，复用 `attachCatalogPageMeta`。

### 4.2 Store

`systemPluginStore` 增加：

- `listMeta: { catalog, mine }`
- `listParams: { catalog, mine }`
- `loadCatalog/loadMine` 支持 `params`、`reuseParams`、`append`、`silent`。
- 翻页追加时按 `id` 去重；静默刷新只替换当前页切片。
- 安装、启停、卸载后的内部刷新使用上次参数，避免把分页结果覆盖成全量列表。
- `uninstallMany`、`setEnabledMany` 改为调用一次批量 RPC，按 `results` 汇总失败项；
  不再在前端逐条调用单包接口。

### 4.3 页面

- 系统插件子页与 Agent 插件子页一样，使用 `MarketplacePage` 的 `listParams`、
  滚动加载和选择模式。
- “我的扩展”二级菜单直接列出 Agent 插件、系统插件、连接器，插件不再有第三级子页；
  切换二级菜单时同时更新 `myKind` 与 `pluginKind`。
- 工具栏提供来源、排序、搜索；广场系统插件使用 `builtin`/`hub` 来源，
  “我的扩展”使用 `local`/`hub` 来源。
- 系统插件暂未提供内置安装来源：“我的扩展”隐藏“内置”选项，残留的 `builtin` 选择回落到
  “全部”；后端 `source=builtin` 过滤保持兼容，后续支持内置包时放开前端隐藏即可。
- 广场系统插件增加分类 tab，由服务端 `categories` 驱动。
- “我的扩展 / 系统插件”的批量操作沿用现有文案和蓝色开关：
  批量卸载会先停用再删除全部版本，批量启停跳过已处于目标状态的项。
- 移除系统插件子页的客户端搜索/来源过滤和“安装状态”过滤，避免与服务端参数重复。

## 5. 兼容与迁移

- 旧请求 `{scope, refresh}` 返回全量 `packages`；旧客户端可忽略 `items` 和列表元数据。
- 列表参数不持久化；切换 tab 时重置来源、分类和选择集。
- `source` 从 `hub`/`local` 扩展为 `builtin`/`hub`/`local`，详情页和卡片标签同步；`origin`
  保留原值，安装台账不需要迁移。
- 批量 RPC 只新增参数分支，不改变单包调用、恢复快照和版本目录。

## 6. 测试

后端：

- `test_system_plugin_list_api.py`：参数解析、来源/分类/搜索过滤、名称与更新时间排序、
  分页、facets、旧 `scope` 兼容、响应元数据；批量卸载先停用、批量启停跳过、单项失败继续。
- `test_management_adapter.py`：目录卡片字段与旧请求回归。
- `tests/unit_tests/server/runtime/test_marketplace_listing.py`：共享层既有覆盖保持通过。

前端：

- `test:plugin-mine-actions`：系统插件分页参数、批量启停/卸载走批量接口、跳过结果。
- `test:system-plugin-store`：列表参数与元数据、批量 RPC 与逐项失败。
- `test:webui-client`：`extensions.v2.catalog` 响应兼容。
- `test:i18n-locales`、`tsc -p tsconfig.json --noEmit`。

未执行项需在验证记录中注明，不把模拟数据验证写成真实 Hub 或企业 SPI 联调。

## 7. 风险与限制

- 系统插件本地包没有统一的发布时间字段，`update_time` 只能回退到 manifest 修改时间；
  该时间可能接近安装时间，但不使用安装台账。
- 批量卸载逐项执行，整体耗时随数量增长；前端沿用现有加载态和逐项结果提示。
- Hub 目录不可用时分类 facet 只覆盖本地卡片，与现有降级行为一致。
- 分类依赖 Hub 分类名或包作者填写 `display.category`；未填写时归入“其他”。

## 8. 验证

后端（Windows，`.venv/Scripts/python.exe -m pytest ... --no-cov`，2026-12-09 复跑）：

- `tests/unit_tests/extensions_v2/management/test_management_adapter.py`
- `tests/unit_tests/extensions_v2/management/test_hub_catalog.py`
- `tests/unit_tests/extensions_v2/management/test_system_plugin_list_api.py`

结果：`123 passed`。覆盖目录参数解析、来源/分类/搜索过滤、排序、分页、facet、
批量卸载先停用、批量启停跳过、逐项失败继续。

前端（`jiuwenswarm/channels/web/frontend`，2026-12-09 复跑）：

- `npm run test:plugin-mine-actions`：56 passed。
- `npm run test:system-plugin-store`：3 passed。
- `npm run test:webui-client`：49 passed。
- `npm run test:i18n-locales`：8 passed。
- `npx tsc -p tsconfig.json --noEmit`：通过。

未执行：真实 Hub 与企业 SPI 联调、完整前后端测试集、真实页面交互回归。
