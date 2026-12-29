---
id: B_20261229_1526_mcp-vault-shared-handle
title: 修复 MCP 凭据保存与模型密钥共用 vault 时的同进程重复打开失败
type: B
author: liangfuqi
author_email: liangfuqi1@h-partners.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server/runtime/mcp
files:
  - jiuwenswarm/common/workspace_secrets.py
  - jiuwenswarm/common/security/security_gateway.py
  - jiuwenswarm/server/runtime/mcp/credential.py
  - tests/unit_tests/agentserver/mcp/test_mcp_credential.py
  - tests/unit_tests/common/test_model_config_vault.py
designs: []
design_note: 对 S_04_workspace-secrets 存储契约的小范围修复，未单独立项设计。
---

# 修复 MCP 凭据保存与模型密钥共用 vault 时的同进程重复打开失败

## 现象与影响

AgentOS 部署环境（153，releases/0.2.10 代码）中，用户配置知识库 remote-mcp 后，前端多次调用 `mcp.save_credentials` 全部失败，agent_server.log 只有被包装后的 `RuntimeError: MCP credential storage unavailable`。`state.json` 停在 `registered`，从未出现 `mcp.connect`，`mcp_rag_rag_search` 不进入会话工具列表；模型自行 `curl` 探测 MCP 地址，又因沙箱 N2 网络策略拒绝 192.168.0.0/16 超时，最终答复"MCP 不可用"。

同进程内只要模型 api_key 或 `file_download_secret` 等路径先打开过 security-gateway vault，该进程后续所有 MCP 凭据保存都会失败，MCP 无法进入 connected 状态，直到进程重启且打开顺序反过来才可能侥幸成功。

## 关联设计与当前契约

依据 [S_04_workspace-secrets](../../../specs/jiuwenswarm/server/runtime/S_04_workspace-secrets.md)：WorkspaceSecret 默认使用数据根下的 security-gateway/vault，写入后校验回读值，禁止回退明文。本次修复不改变记录格式、路径布局与失败语义，只修正同进程内的 vault 句柄管理。

## 根因与修复决策

根因：`WorkspaceSecret` 维护独立的模块级 `_vault` 缓存，与 `security_gateway.py` 的进程级 `_VAULT` 缓存各自对同一个 `vault.db` 调用 `Vault.open()`。openjiuwen-security 限制同一进程内一个数据库只能有一个打开的 Vault 实例，第二次打开抛 `InvalidError: vault: this database is already open in this process`；`CredentialStore.save_token` 的 `except Exception: raise RuntimeError(...) from None` 吞掉真实异常，只留外层提示。

采用方案：`WorkspaceSecret._open_vault` 不再自建缓存，改为委托 `security_gateway.open_vault_at(directory)`，复用进程级句柄缓存（`read/write/delete` 以 `with` 上下文取句柄）。`security_gateway` 新增 `_canonical_vault_dir`（`os.path.realpath`）作为缓存键，避免同一目录不同写法（符号链接、相对路径）被误判为不同目录而重复打开。显式目录句柄在 `_VAULT_LOCK` 内按目录缓存于 `_VAULT_HANDLES` 并 pin 引用计数：首次未命中在锁内 `Vault.open()` 后登记，后续调用与并发调用共享同一句柄，最后一个 pin 释放时关闭退役句柄；`_open_vault` 切换到某目录时接管该目录已缓存的显式句柄，不再打开第二个。`CredentialStore.save_token` 补充 `logger.warning` 记录底层异常类型与信息，对外仍抛原异常消息。

考虑过的备选：给 `Vault.open` 传私有参数 `_allow_duplicate=True` 跳过注册表检查。被拒绝：依赖私有参数、同进程两条独立 sqlite 连接与密钥缓存并存，易随 openjiuwen-security 版本失效。只调整启动顺序（让 MCP 保存先于模型密钥打开 vault）被拒绝：无法覆盖运行期任意时序。仅在 `open_vault_at` 未命中时直接打开而不缓存（初版实现，PR 检视指出）被拒绝：并发调用同一目录会二次 `Vault.open()` 触发同类错误，且单线程 `write`+校验 `read` 也会反复重开。

## 回归证据与适用范围

本地 venv（Python 3.11.16）定向验证：
- `tests/unit_tests/agentserver/mcp/test_mcp_credential.py` 全量 35 项通过：新增 `test_store_save_reuses_vault_opened_by_model_secrets`（按线上顺序先 `put_secret`/`get_secret` 打开模型 vault 再 `CredentialStore.save_token`，还原 `workspace_secrets.py` 后稳定失败于 `RuntimeError: MCP credential storage unavailable`）与 `test_store_save_opens_vault_once`（保存含校验读只打开一次 vault）。
- `tests/unit_tests/common/test_model_config_vault.py` 全量通过，新增 `test_concurrent_open_vault_at_same_dir_opens_once`：4 线程并发 + 后续复用，`Vault.open` 计数为 1；对初版实现反向验证稳定失败。
- `tests/unit_tests/common/test_security_gateway_secrets.py`、`tests/unit_tests/common/test_file_download_token.py`、`tests/unit_tests/server/marketplace/test_asset_publish_api.py`、`tests/unit_tests/agentserver/mcp/test_mcp_hub_marketplace.py` 等相关 6 个测试文件共 204 项通过。

现场验证：在 153 临时覆盖同内容文件后，按真实顺序（先 `put_secret` 再 `WorkspaceSecret.write`）在沙箱路径副本上复现脚本通过；用户在 153 重试后 `state.json` 变为 connected。该次覆盖属临时手段，正式交付以重新构建 whl 为准。

未验证范围：Windows DPAPI 分支未改；未在 Windows 上运行测试。

## 防错模式与资料同步

同一库同一进程只保留一个打开句柄，缓存键统一取 realpath；包装异常时保留底层日志，避免 `from None` 抹掉可定位信息。S_04 契约无变化，无需更新。

## 遗留与后续

无。
