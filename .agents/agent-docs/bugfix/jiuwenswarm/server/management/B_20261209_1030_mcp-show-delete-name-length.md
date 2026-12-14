---
id: B_20261209_1030_mcp-show-delete-name-length
title: mcp.show / mcp.delete_custom 超长 name 透传文件系统错误（MCP_INTERNAL）
type: B
author: zhuxiangju
author_email: zhuxiangjv@gmail.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server/management
  - jiuwenswarm/server/runtime/marketplace
  - jiuwenswarm/server/runtime/mcp
files:
  - jiuwenswarm/common/mcp_package_manifest.py
  - jiuwenswarm/server/runtime/mcp/package_manifest.py
  - jiuwenswarm/server/runtime/mcp/credential.py
  - jiuwenswarm/server/runtime/mcp/skill_installer.py
  - jiuwenswarm/server/runtime/mcp/marketplace.py
  - jiuwenswarm/server/runtime/mcp/registry.py
  - jiuwenswarm/server/runtime/marketplace/hub_client.py
  - jiuwenswarm/server/management/mcp.py
  - tests/unit_tests/agentserver/mcp/test_mcp_name_length_rpc.py
designs: []
design_note: 常规缺陷修复，在包目录、凭据文件与远程 Hub 资产各自边界施加受控校验与路径错误处理，保留既有 state.json 记录与合法长标识管理能力，无独立 D 文档。
---

# mcp.show / mcp.delete_custom 超长 name 透传文件系统错误修复记录

## 现象与影响

对应问题：[GitHub #14695](https://github.com/openJiuwen-ai/jiuwenswarm/issues/14695) / [GitCode #7945](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7945)。

- 向 `mcp.show` 或 `mcp.delete_custom` 传入超过文件系统单路径段上限的 `name` 时，在 Linux 上 `Path.is_dir()` 会抛出 `ENAMETOOLONG`（`[Errno 36] File name too long: '<工作区>/mcp/mcp_builtins/...'`），被统一归为 `MCP_INTERNAL`，内部目录路径直接暴露给调用方。
- 触发前提是工作区下已有 `mcp/mcp_builtins` 目录（装过任意内置或 Hub 包即满足）。

## 关联设计与当前契约

不同存储与查询边界各自有独立的长度与格式契约，不能在 Web RPC 入口混用凭据文件名上限：
- **本地包目录名边界**（`mcp/mcp_builtins/<pkg>/`、`mcp/mcp_hub/<pkg>/`、`mcp/skills/<pkg>/`）：无 `.json` 后缀，单目录名上限为 POSIX `NAME_MAX`（255 UTF-8 字节）。
- **本地凭据文件名边界**（`mcp/credentials/<name>.json` 与 `mcp.register_custom`）：预留 `.json` 后缀，上限为 `255 - len(".json") = 250` UTF-8 字节。
- **`state.json` 既有记录边界**：JSON 字典键无文件系统文件名长度限制；TUI `command.mcp action=add` 或历史数据中已落盘的 251+ 字节记录必须仍可通过 Web `mcp.show` 读取并通过 `mcp.delete_custom` 删除。
- **远程 Hub 资产 ID 边界**：远程标识不对应本地文件名（上限 512 UTF-8 字节，合法的 251 字节 Hub asset ID 对应短包名时应正常返回详情）。

## 根因与修复决策

### 根因
`resolve_mcp_package()`、`load_mcp_package()`、`marketplace.py`、以及 `CredentialStore._path()` / `uninstall_mcp_skills()` 在构造本地路径并调用 `is_dir()` / `is_symlink()` 时未在各自边界先校验路径段合法性与长度，也未拦截 `ENAMETOOLONG` / `EINVAL`，导致原始 `OSError` 与工作区内部路径透传到客户端。

### 修复决策与备选取舍
- **采用方案（按边界分层校验）**：
  - **包目录边界（`jiuwenswarm/common/mcp_package_manifest.py`、`skill_installer.py`、`marketplace.py`）**：新增 `PACKAGE_DIR_NAME_MAX_BYTES = 255`、`validate_package_dir_name()`、`is_valid_package_dir_name()` 与 `is_existing_package_dir()`。`resolve_mcp_package()` 与 `uninstall_mcp_skills()` 在存在性探测时，对超出 255 字节或非单级目录名的标识直接返回不存在，并在 `is_dir()` 捕获 `ENAMETOOLONG`/`EINVAL` 兜底；`load_mcp_package()` 对路径超限抛出不含内部路径的 `McpPackageError`；`_validate_hub_package_name()` 补齐 255 字节校验。
  - **凭据文件边界（`jiuwenswarm/server/runtime/mcp/credential.py`）**：在 `CredentialStore._path()` 中校验 UTF-8、无 `\0` 及 `_CREDENTIAL_NAME_MAX_BYTES = 250`，并对 `is_symlink()`/`resolve()` 的 `ENAMETOOLONG`/`EINVAL` 转为不含内部路径的 `ValueError`。`register_custom_mcp` 保持既有 250 字节注册校验不变。
  - **远程 Hub 资产 ID 边界（`marketplace.py`、`hub_client.py`）**：在 Hub 查询边界校验 UTF-8、无 `\0\r\n` 及 512 字节上限（允许合法的 251 字节 Hub asset ID，拒绝超长垃圾 ID 且不发起远端请求）。
  - **RPC 入口与既有记录（`jiuwenswarm/server/management/mcp.py`、`registry.py`）**：移除 `_handle_mcp_show` / `_handle_mcp_delete_custom` 入口的 250 字节截断，仅做非空与合法 UTF-8 检查（防孤立代理字符），确保 TUI 写入的 251+ 字节记录可正常查询和删除。
- **拒绝备选**：在 `_handle_mcp_show` 与 `_handle_mcp_delete_custom` 入口统一套用 250 字节凭据文件名上限——会阻断对 TUI 创建的 251 字节记录的查询/删除，并误拒 251 字节合法本地包目录和 251 字节 Hub asset ID。

## 回归证据与适用范围

- 候选分支：`fix/mcp-name-length-validation`
- 环境：Windows 11，Python 3.12.10（`.venv`，设置 `JIUWENSWARM_DATA_LAYOUT=legacy`）
- 回归测试：`tests/unit_tests/agentserver/mcp/test_mcp_name_length_rpc.py`、`test_register_custom_mcp.py`、`test_delete_custom_mcp.py`、`test_command_mcp_handler.py`、`test_mcp_credential.py`、`test_mcp_credential_boundary.py`、`test_mcp_package_manifest.py`：
  - 覆盖 TUI `command.mcp action=add` 创建 251 字节禁用连接器 → Web `mcp.show` 查询 → `mcp.delete_custom` 删除 → 二次删除返回 `MCP_NOT_FOUND`；
  - 覆盖 251 字节本地 package 目录 `mcp.show` 正常返回详情；
  - 覆盖 251 字节 Hub asset ID（指向短包名）`mcp.show` 正常返回详情；
  - 覆盖 `ENAMETOOLONG` 模拟下各本地路径边界（`resolve_mcp_package`、`load_mcp_package`、`CredentialStore`）均不泄露内部路径；
  - 覆盖 250/255/512 三套边界独立校验及孤立代理字符返回 `MCP_BAD_REQUEST`。

## 防错模式与资料同步

- 对不同存储/协议介质（目录名 255 B、带后缀凭据文件 250 B、JSON 键值记录、远程 Hub ID）的标识校验必须落在各自边界，不在多路复用查询/删除 RPC 入口做一刀切截断；本地路径操作捕获 `ENAMETOOLONG`/`EINVAL` 时必须省略内部工作区绝对路径。

## 遗留与后续

无。
