# Hub 资产查询版本参数与 system_plugin 类型契约断裂导致 V2 系统插件查询失败

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-31 |
| 严重程度 | 高：V2 系统插件列表、详情、文件预览与安装查询全部失败，错误被包装为 `INTERNAL_ERROR` |
| 范围 | `jiuwenswarm/server/runtime/marketplace/hub_asset_port.py`、`hub_asset_type_adapter.py`、`hub_client.py`、`hub_models.py`、`hub_extensions.py`、`hub_install_state.py` |
| 测试基线 | `tests/unit_tests/server/test_hub_asset_query.py` 10 passed |
| 关联 spec | 无（marketplace 模块无独立 spec，沿用 server 四类文档目录） |

## 现象

V2 包管理查询不存在或指定版本的系统插件时返回：

```text
INTERNAL_ERROR / V2 package management failed
```

预期不存在的资源返回 `PACKAGE_NOT_FOUND`，指定版本与默认版本查询应返回对应 Hub 详情。

## 根因

1. `hub_extensions.query_system_plugin` 构造 `HubAssetQuery(kind="system_plugin", asset_id=..., version=...)`，但 `HubAssetQuery` 只有 `kind`、`asset_id` 两个字段，调用即抛 `TypeError`，被管理面通用异常分支包装为 `INTERNAL_ERROR`。
2. 补上 `version` 后，`query_asset` 首先调用 `get_hub_asset_type_contract(request.kind)`，而 `HubAssetKind` 与 `_CONTRACTS` 未注册 `system_plugin`，真实 Hub 类型为 `system-plugin`，该路径改为抛 `ValueError` 并被映射为 `INVALID_PARAMS`，仍未打通。
3. V2 详情投影读取 `HubAssetDetail.package_profile`、`preview_url`、`versions`，文件预览调用端口 `list_version_files`；这些字段与方法此前未在稳定端口和 `HubClient` 中落地，查询通过后仍会在详情投影失败。
4. 显式 `version` 直接透传给 `get_version`，未校验是否属于 Hub 公开版本；Hub 目录项返回 `all_versions`（已发布版本列表），可用于公开性校验。

## 决策

- `HubAssetQuery` 增加可选 `version: str = ""`；空值或空白回退 `item.public_latest_version`。
- 显式版本必须属于公开版本：优先校验 `item.all_versions`，字段缺失时只接受与 `public_latest_version` 相等的版本；不满足抛 `HubNotFoundError`，管理面映射为 `PACKAGE_NOT_FOUND`。
- 在稳定端口契约中注册 `system_plugin`：`hub_plugin_type="system-plugin"`、`local_package_type="extension"`、`accepted_hub_types={"system-plugin"}`，并补齐 `system-plugin`/`system_plugin` 的 asset_type 映射。
- 端口补齐 V2 详情与预览所需字段：`HubAssetDetail.preview_url/package_profile/versions`，`HubCatalogItem.all_versions`，`HubVersionDetail.preview_url/package_profile`（解析 `agent_package_profile`），`HubClient.list_version_files` 走 `/versions/{version}/files`。
- `HubInstallRecord` 接受 `system_plugin` 作为持久化 kind。

## 拒绝的方案

- **删除 `query_system_plugin` 的 `version` 参数**：V2 详情与安装支持指定版本，删除参数会使指定版本查询退化为最新版。
- **把 `system_plugin` 归并到 `plugin` 契约**：Hub 上 `agent-plugin` 与 `system-plugin` 是不同资源类型，归并后会被类型一致性校验拒绝。
- **显式版本直接透传 `get_version`**：服务端令牌请求可能读到未公开版本，详情、文件预览与安装下载都会暴露未发布内容。
- **逐个拉取版本详情做公开性校验**：额外网络请求且版本详情不携带公开状态字段；目录项的 `all_versions` 已提供公开版本集合。

## 验证

- `tests/unit_tests/server/test_hub_asset_query.py` 覆盖：指定公开版本、默认公共最新版、未公开版本拒绝、缺少版本列表时回退比较、`system_plugin` 类型与端口字段、版本查询 404 透传、`preview_url`/`package_profile`/`all_versions` 解析、版本文件列表端点。
- 真实 SkillHub 探测（2026-12-31）：`plugin_type=system-plugin` 返回 200 且目录项含 `all_versions`/`public_latest_version`；`plugin_type=system_plugin` 返回空列表，确认映射值应为 `system-plugin`。
- 真实 AgentServer + 真实 SkillHub `extensions.v2.show` 验证（2026-12-31）：system-plugin 资产 `workswarm-theme` 默认版本与指定版本 `2.3.3` 均返回 200；未公开版本 `9.9.9` 与不存在资产均返回 `PACKAGE_NOT_FOUND`。

## 已知遗留

- 真实 Hub 是否对服务端令牌强制版本公开性未单独验证；客户端以 `all_versions` 做前向校验，若 Hub 后续调整该字段语义需同步更新端口契约。
- 既有 Hub 实例若既无 `all_versions` 又需要查询非最新公开版本，客户端只能接受 `public_latest_version`；需 Hub 升级后补齐版本列表。
