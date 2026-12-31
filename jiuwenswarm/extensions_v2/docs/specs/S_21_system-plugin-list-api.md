# 系统插件列表与批量操作接口规约

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 / 编号 | spec / S_21 |
| 最近修订 | 2026-12-08 |
| 所属模块 | `extensions_v2/management/adapter.py`、`extensions_v2/management/catalog.py` |
| 特性依据 | [F_36](../features/F_36_system-plugin-list-api.md) |
| 基础协议 | [S_02 后端包管理协议](S_02_backend-package-management.md) |

本规约补充系统插件在接口 2.0 下的目录查询、过滤、排序、分页和批量启停/卸载。
请求方法、认证、路由、安装、导入、详情、文件预览及单包启停/卸载继续遵循 S_02。

## 1. 范围与术语

- 适用范围：`extensions.v2.catalog` 的列表参数与响应；`extensions.v2.uninstall`、
  `extensions.v2.set_enabled` 的 `package_ids` 批量形态。
- 系统插件来源：`builtin`（预设副本）、`hub`（SkillHub 下载）、`local`（用户上传或导入）。
  `preset`、`enterprise` 仅作为请求别名映射到 `builtin`，响应不使用。
- 卡片标识：`packageId` 是安装目录名，也是启停和卸载使用的值；`id` 是目录卡片的稳定标识。
- 系统插件没有编辑接口。更新包内容通过安装新版本后再启用完成；不再另设 `update`。

## 2. 目录查询

### 2.1 请求

`extensions.v2.catalog` 的 params：

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `scope` | `"catalog" \| "mine"` | 保持兼容。`catalog` 返回预设与 Hub 目录卡，`mine` 返回已安装副本。 |
| `filter` | `str` | 接口 2.0 别名。`plaza`/`builtin`/`builtin+hub` 等价 `scope=catalog`；`mine`/`local` 等价 `scope=mine`。同时传且映射冲突时返回 `INVALID_PARAMS`。 |
| `source` | `str \| list[str]` | 来源过滤，可逗号分隔。取值 `builtin`、`hub`、`local`；`preset`/`enterprise` 归一到 `builtin`。 |
| `installed` | `bool` | 安装态过滤：`true` 仅已安装，`false` 仅未安装；缺省不过滤。 |
| `category` | `str` | 分类标签过滤。`""`/`all` 不限；`other` 只匹配空分类。 |
| `query` | `str` | 关键字搜索；空格分词后全部命中。匹配包 ID、双语名称/描述、分类和标签，不区分大小写。 |
| `page` | `int` | 从 1 开始。省略时保持旧行为，返回过滤后的全量列表。 |
| `page_size` | `int` | 1～100，默认 20。 |
| `sort_by` | `str` | `update_time`、`name`、`hot_score` 或 `install_count`。省略时保持目录既有顺序；Hub 指标缺失或非法时按 0 处理。 |
| `order` | `str` | `asc` 或 `desc`，默认 `desc`。 |
| `refresh` | `bool` | 触发 Hub 目录后台重拉，沿用 S_02 的缓存语义。 |

未知参数、非法枚举、非布尔 `installed`、非整数页码或页大小返回 `INVALID_PARAMS`。
列表参数只影响本次投影，不改变安装台账和运行态。

### 2.2 响应

```json
{
  "packages": [],
  "items": [],
  "total": 0,
  "page": 1,
  "page_size": 20,
  "has_more": false,
  "degraded": false,
  "truncated": false,
  "categories": [{"category": "Software Development", "count": 3}],
  "cache": {}
}
```

- `packages` 与 `items` 是同一组卡片的兼容别名；旧客户端只读 `packages`。
- `total` 是过滤后的匹配总数；`page` 缺省为 1；`page_size` 为实际页大小；
  `has_more` 表示当前页之后仍有数据。
- `categories` 在 `category` 过滤前、`source`/`installed`/`query` 过滤后统计；空分类以
  `category=""` 表示，由前端归入“其他”。
- `degraded` 表示 Hub 目录不可用而降级为仅本地卡片；`truncated` 当前恒为 `false`，
  系统插件目录不截断 Hub 结果。
- `cache` 仅在 `scope=catalog` 且存在 Hub 缓存元数据时返回，结构沿用 S_02。

### 2.3 卡片字段

在 S_02 目录卡片字段基础上补充：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `source` | `str` | `builtin` / `hub` / `local`。`origin` 仍保留 `preset` / `user` / `hub` 的精确来源。 |
| `category` | `str` | 分类标签；Hub 取资源分类名，本地包取 `display.category`，未知为空。 |
| `update_time` | `int` | Unix 毫秒。市场安装优先取安装台账保存的 Hub 资源更新时间；没有市场时间（本地导入/预置或旧台账）时取 manifest 的 `update_time`，否则取 `manifest.json` 的修改时间；未知为 0。状态变化不刷新。 |

`display.category` 是可选展示字段，与 `display.name`、`display.description` 同级；
不参与加载校验。响应仍使用 camelCase 的既有卡片字段，新增字段为 `category`、
`update_time`。

## 3. 批量操作

批量卸载和批量启停均可传 `locale`，默认 `zh`，也支持 `en`。插件仍被使用时，该项保留批量结果中的 `code`，`error` 用当前语言说明需要先关闭的插件。其余项继续处理。

### 3.1 批量卸载

`extensions.v2.uninstall` 新增批量形态：

```json
{"package_ids": ["pkg.a", "pkg.b"]}
```

- 不接受 `version`；每项删除该包的全部已安装版本，与单包省略 `version` 的语义一致。
- 已启用的包先停用再删除；停用失败时该项卸载失败，其他项继续。
- 返回：

```json
{
  "reports": [],
  "results": [
    {"package_id": "pkg.a", "ok": true},
    {"package_id": "pkg.b", "ok": false, "code": "EXTENSION_PACKAGE_BUSY", "error": "..."}
  ]
}
```

- `reports` 汇总本次实际产生的 Core Report；`results` 按请求顺序逐项给出结果。
- 单项失败不把整个请求改成 `ok=false`；调用方按 `results` 展示逐项结果。
- 空数组或非字符串项返回 `INVALID_PARAMS`。

### 3.2 批量启用/停用

`extensions.v2.set_enabled` 新增批量形态：

```json
{"package_ids": ["pkg.a", "pkg.b"], "enable": true}
```

- 不接受 `version`；作用于各包当前生效版本，没有生效版本时作用于最新安装版本，
  与单包语义一致。
- 已处于目标状态的项直接跳过，不调用管理器，结果带 `"skipped": true`；加载失败等
  `overallStatus` 为 `failed` 的项不算已启用，仍需实际执行并返回真实结果。
- 未安装或不存在的包返回该项失败，不中断其他项。
- 返回结构同批量卸载；成功启用仍按 S_02 通知已就绪的 WebUI 连接。

### 3.3 兼容性

- 单包 `package_id`（可带 `version`）形态保持原请求和响应不变。
- 批量形态不改变安装台账、版本选择或恢复快照格式。
- 旧客户端不传 `page`、`sort_by`、`source` 时仍得到全量卡片；新增响应字段可忽略。

## 4. 不变量

1. 列表只读：过滤、排序、分页不触发安装、启停或 Hub 下载。
2. `source` 过滤使用卡片来源；`origin` 仅用于精确展示，不改变 `source` 语义。
3. 名称排序沿用共享列表层的本地化排序；同值按包名稳定排序。
4. 更新时间优先使用市场来源的 `update_time`；没有市场时间时才回退本地 manifest 时间，不使用安装台账的 `installed_at`。
5. 批量操作逐项提交，单项失败不回滚已成功项，也不伪造成功 Report。
6. 系统插件批量选择只对已安装包开放；预设和 Hub 未安装卡片不进入批量作用域。

验证入口：`tests/unit_tests/extensions_v2/management/test_system_plugin_list_api.py`、
`tests/unit_tests/extensions_v2/management/test_management_adapter.py`。
