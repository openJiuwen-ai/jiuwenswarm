---
id: B_20261223_1439_workspace-secrets
title: 修复市场发布密钥明文存储与 MCP 凭据弱密钥问题
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [jiuwenswarm/common, jiuwenswarm/server/runtime/marketplace, jiuwenswarm/server/runtime/mcp]
files: [jiuwenswarm/common/workspace_secrets.py, jiuwenswarm/server/runtime/marketplace/asset_publish_api.py, jiuwenswarm/server/runtime/mcp/credential.py, jiuwenswarm/server/runtime/mcp/marketplace.py, jiuwenswarm/server/runtime/mcp/state_store.py, pyproject.toml, uv.lock, tests/unit_tests/agentserver/mcp/test_mcp_credential.py, tests/unit_tests/agentserver/mcp/test_mcp_hub_marketplace.py, tests/unit_tests/server/marketplace/test_asset_publish_api.py]
designs: []
design_note: 用户确认方案 A，参照 GitCode PR 13020、13021，未单独立项设计。
---

# 修复市场发布密钥明文存储与 MCP 凭据弱密钥问题

## 根因与修复

原 scope.key 直接保存随机密钥。MCP 使用机器和用户标识派生 AES 密钥，缺少独立秘密。按 S_04_workspace-secrets 将两者迁入独立存储，保留发布历史身份，按首次访问逐项迁移，卸载时同步清理记录。

基线 4256c9c715 已依赖 openjiuwen-security，但尚无 PR 所用的模型密钥封装。直接复用 Vault 的多进程模式和相同字段定义。锁定的 0.0.3b4 在 Windows 上依赖缺失的 resource 和 fcntl，Windows 改用用户级 DPAPI。存储失败不得创建明文替代文件。

## 回归证据与限制

Windows 项目 .venv 下运行 test_mcp_credential.py、test_mcp_credential_boundary.py、test_asset_publish_api.py，96 项通过。覆盖 v1 和明文迁移、并发字段更新、写失败、引用错配、密钥恢复和删除。另运行 test_mcp_hub_marketplace.py 中 uninstall 相关用例，4 项通过。

市场测试中 4 项 Windows 扩展路径比较、4 项 INVALID_PACKAGE 失败。用 HEAD 原始实现重跑相同 8 项全部复现。未在 Linux 或 macOS 运行真实 Vault。迁移前必须保留原账号和目录，未访问的旧文件保持原状。

补充回归覆盖旧凭据迁移写入失败后仍可读取，以及 Hub 卸载在凭据清理失败时保留原状态并支持重试。按锁定依赖在 Windows 上定向运行存储、卸载和发布密钥用例，18 项通过，1 项 POSIX 新建目录权限测试跳过。
