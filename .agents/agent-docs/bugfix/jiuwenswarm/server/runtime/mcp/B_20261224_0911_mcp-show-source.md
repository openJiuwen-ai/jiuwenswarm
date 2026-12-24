---
id: B_20261224_0911_mcp-show-source
title: 按包名查询 MCP 连接器详情时误用其他来源的安装记录
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules:
  - mcp-management
files:
  - jiuwenswarm/server/runtime/mcp/marketplace.py
  - tests/unit_tests/agentserver/mcp/test_mcp_hub_marketplace.py
designs: []
design_note: 恢复 mcp.show 已有的来源选择语义，沿用现有安装记录匹配逻辑。
---

# 按包名查询 MCP 连接器详情时误用其他来源的安装记录

## 现象与定位

企业版的两个来源分别提供同名的 MCP 连接器。只安装来源 A 的版本后，按包名调用 `mcp.show` 并指定来源 B，响应却包含 A 的资产 ID、已安装版本和 `installed: true`。直接用 B 的资产 ID 查询可以得到 B 的详情。

`show_mcp_with_hub` 按资产 ID 查找时传入了 `source_id`，回退到按包名查找时却没有核对来源。即使没有匹配的记录，同名的 Hub 本地目录也会让查询提前返回，跳过指定来源的详情查询。

## 修复与回归

复用 `_hub_mcp_record` 校验资产类型和来源。指定来源未匹配时，继续走原有的详情解析流程。未指定来源时保留本地回退。内置和自定义连接器优先使用自身信息，避免混入同名 Hub 包的更新时间。

`test_mcp_hub_marketplace.py` 覆盖按包名切换来源、请求未注册来源、同源与省略来源查询，以及内置和自定义连接器与 Hub 同名的情况。验证时同时核对来源、资产 ID、版本和安装状态，仅检查包名无法区分这两个来源。
