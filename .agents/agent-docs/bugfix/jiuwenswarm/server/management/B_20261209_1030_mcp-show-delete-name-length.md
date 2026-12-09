---
id: B_20261209_1030_mcp-show-delete-name-length
title: mcp.show / mcp.delete_custom 超长 name 透传文件系统错误（MCP_INTERNAL）
type: B
author: zhuxiangju
author_email: zhuxiangjv@gmail.com
modules:
  - jiuwenswarm/server/management
  - jiuwenswarm/server/runtime/mcp
files:
  - jiuwenswarm/server/management/mcp.py
  - jiuwenswarm/server/runtime/mcp/registry.py
  - tests/unit_tests/agentserver/mcp/test_mcp_name_length_rpc.py
designs: []
design_note: 常规缺陷修复，沿用 mcp.register_custom 既有的名称长度上限与 MCP_BAD_REQUEST 错误口径，无独立 D 文档。
---

# mcp.show / mcp.delete_custom 超长 name 透传文件系统错误修复记录

## 现象与影响

对应问题：[GitHub #14695](https://github.com/openJiuwen-ai/jiuwenswarm/issues/14695) / [GitCode #7945](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7945)。

- 向 `mcp.show` 或 `mcp.delete_custom` 传入超过 255 字节的 `name` 时，在 Linux 上客户端收到 `MCP_INTERNAL`，错误文案为 `[Errno 36] File name too long: '<工作区>/mcp/mcp_builtins/...'`，内部目录路径直接暴露给调用方。
- 触发前提是工作区下已有 `mcp/mcp_builtins` 目录（装过任意内置或 Hub 包即满足）。
- 同一个名称传给 `mcp.register_custom` 时，已经得到规整的 `MCP_BAD_REQUEST: mcp name must be at most 250 bytes`，三个入口行为不一致。

## 关联设计与当前契约

- `registry._CUSTOM_MCP_NAME_MAX_BYTES = 255 - len(".json")`（250 字节），为凭证文件 `<name>.json` 预留后缀；`_validate_custom_name()` 用它拒绝超长名称。
- 管理入口约定：`ValueError` 映射为 `type: bad_request`、`code: MCP_BAD_REQUEST`；`KeyError` 映射为 `MCP_NOT_FOUND`；其余异常才是 `MCP_INTERNAL`。

## 根因与修复决策

### 根因
`_handle_mcp_show` 与 `_handle_mcp_delete_custom` 取参后只检查是否为空。名称随后进入 `resolve_mcp_package()` 的 `Path(root) / target` 并调用 `is_dir()`；`Path.is_dir()` 只忽略部分 errno，`ENAMETOOLONG` 会上抛，穿过 `except Exception` 被归为 `MCP_INTERNAL`。

### 修复决策与备选取舍
- **采用方案**：在 `registry.py` 新增只检查长度的 `ensure_mcp_name_length()`（含 UTF-8 合法性），`_validate_custom_name()` 改为复用它（行为不变）；两个 handler 在取参和判空之后立即调用，超限抛 `ValueError`，由现有分支返回 `MCP_BAD_REQUEST`，且在任何路径解析、Hub 查询、凭证清理之前拒绝。
- **只校验长度而不套用 `_validate_custom_name`**：`mcp.show` 的 id 可能是 Hub 资产标识，`mcp.delete_custom` 也需要容忍历史记录，它们可能含有新注册不允许的字符（`/`、`\`、`:`）。完整字符规则只保留给新注册。
- **拒绝备选**：只在 `resolve_mcp_package()` 里捕获 `OSError`——会静默吞掉其他文件系统错误，且无法给出与 `register_custom` 一致的 `MCP_BAD_REQUEST` 口径。

## 回归证据与适用范围

- 候选分支：`fix/mcp-name-length-validation`（基于 `upstream/develop`）
- 环境：Windows 11，Python 3.12.10（`.venv`，设置 `JIUWENSWARM_DATA_LAYOUT=legacy`）
- `tests/unit_tests/agentserver/mcp/test_mcp_name_length_rpc.py`（11 个用例通过；仅撤销两个 handler 的改动、保留 helper 时有 6 个失败，证明用例锁定了入口行为）：
  - 两个入口对 ASCII、多字节（100 个汉字共 300 字节）、刚好超限 1 字节的名称返回 `MCP_BAD_REQUEST`，且不调用 Hub 查询、`delete_custom_mcp`、凭证清理；
  - `mcp.show` 同时检查 `id` 参数；
  - 刚好 250 字节仍正常进入查询和删除；
  - 长度校验不套用自定义名称的字符规则；孤立代理字符返回 `valid UTF-8` 的 bad_request。
- `tests/unit_tests/agentserver/mcp/test_register_custom_mcp.py` 既有用例全部通过（含 `rejects_overlong_name`）。
- 未验证范围：
  - 本机为 Windows，`Path.is_dir()` 对超长名返回 `False` 而不抛错，没有复现原始 `Errno 36`；测试因此断言「在任何路径解析之前被拒绝」，不依赖平台报错。
  - 同一文件中其余约十处按 `params["name"]` 取参的入口未改动。

## 防错模式与资料同步

- 对外暴露的管理 RPC，凡是把调用方传入的名称拼进文件路径的入口，都应在入口处限制长度并返回 `*_BAD_REQUEST`，不要让文件系统错误和内部路径穿透到客户端。

## 遗留与后续

- 其余入口（`mcp.connect`、`mcp.disconnect` 等）取参方式相同，是否同样需要长度校验未在本次评估，可另开 issue 评估。
