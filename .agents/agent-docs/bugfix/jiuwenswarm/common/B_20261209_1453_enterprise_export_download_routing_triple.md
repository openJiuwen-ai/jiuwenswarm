---
id: B_20261209_1453_enterprise_export_download_routing_triple
title: 企业版资产导出签发 verified 下载并补齐路由三元组
type: B
author: whds5279
author_email: 2755136018@qq.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server/runtime/assets
files:
  - jiuwenswarm/common/file_download_token.py
  - jiuwenswarm/server/runtime/assets/service.py
  - tests/unit_tests/agentserver/test_verified_web_file_download.py
  - tests/unit_tests/server/assets/test_service.py
designs: []
design_note: 与 agent-gateway B_20261209_1436_enterprise_export_download 配套。企业导出避开 AgentOS 路径根，并把 group/bot/user 写入短效 URL。
---

# 企业版资产导出签发 verified 下载并补齐路由三元组

## 现象与影响

企业用户面 `assets.export` 签发短效下载后，Gateway 企业平面走 verified 分块下载；URL 只有 `token` 和 `user_id` 时，`file.download_verified_chunk` 报 `Agent routing identity is required`，HTTP 502。个人版共盘 path token 下载不受影响。

## 根因与修复决策

个人版导出继续用 path token + `PURPOSE_ASSET_EXPORT`。企业版把 zip 登记为带 `expires_at` 的 verified 资产（不可 `reference_only`，否则不过期），Gateway 走 E2A 分块下载，避开 AgentOS `/home/agentos` 路径根。

`generate_download_url` 增加可选 `group_id` / `bot_id`。`build_verified_asset_download_info` 在企业态且三元组不全时，从已绑定的 `TenantContext.current_triple()` 补齐。HTTP 处理链里 `TenantContext` 已绑定，`asyncio.to_thread` 会复制 contextvars。

企业版 `send_file_to_user` 仍走对象存储 `?url=`；本修复覆盖 verified 下载签发，导出是当前企业调用方。

## 回归证据

- UT：`test_generate_download_url_includes_routing_triple`、`test_verified_download_info_fills_routing_from_tenant_context`、`test_export_happy_path`、`test_export_enterprise_uses_verified_download`（`JIUWENSWARM_DATA_LAYOUT=legacy`）。
- 未验证：部署节点重新导出后的真实下载。已发出的旧 URL 不会自动补齐。

## 遗留

旧链接须重新 export。个人版导出逻辑不受 `is_enterprise()` 分支影响。
