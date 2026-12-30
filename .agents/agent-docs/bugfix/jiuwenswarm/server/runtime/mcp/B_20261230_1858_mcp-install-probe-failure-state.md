---
id: B_20261230_1858_mcp-install-probe-failure-state
title: mcp.install 连接探测失败后记录停留在 connecting
type: B
author: xiaozouwyx
author_email: 552408653@qq.com
modules: [mcp-management]
files:
  - jiuwenswarm/server/management/mcp.py
  - jiuwenswarm/server/runtime/mcp/connection_ops.py
  - tests/unit_tests/agentserver/mcp/test_command_mcp_handler.py
  - tests/unit_tests/agentserver/mcp/test_mcp_connect_probe_settle.py
designs: []
design_note: 无独立 D：沿用连接状态机与 settle_connecting_mcp 的既有语义，仅补齐 install 路径探测失败后的状态收敛。
---

# mcp.install 连接探测失败后记录停留在 connecting

## 现象与影响

GitHub #17755 / GitCode #9278：`mcp.install` 安装 Hub MCP 后内嵌连接探测失败（返回 `connect.type=connect_failed`），但 `mcp.show` 与 `mcp.list(filter=local)` 的 `connection_state` 仍长期停留在 `connecting`，前端卡片一直显示「连接中」，用户无法从状态判断安装后的真实连接结果。

## 根因与修复决策

- `connect_mcp` 在连接开始时写入 `state=connecting`；探测失败时，`mcp.connect` 通过 `rollback_failed_connect` 回滚记录（Hub 删除记录、自定义回到 `registered`）。
- `mcp.install` 为避免卸载刚下载的 Hub 包，以 `rollback_on_probe_failure=False` 调用共享连接流程，探测失败分支不执行任何状态收敛，记录保持 `connecting`。
- 修复：探测失败且不回滚时调用 `settle_connecting_mcp(name, probe_ok=False)`，仅在记录仍为 `connecting` 时收敛（Hub 包 → `disconnected`，自定义 → `registered`），不会覆盖已完成的连接。`mcp.install` 的 WebSocket 管理路径与 `marketplace_ops.execute_install` 共用的 `connection_ops.run_mcp_connect_flow` 同步修复，两条路径行为一致。

## 回归证据与适用范围

- `tests/unit_tests/agentserver/mcp/test_mcp_connect_probe_settle.py`：install 路径（`rollback_on_probe_failure=False`）探测失败调用 `settle_connecting_mcp(name, probe_ok=False)` 且不回滚；默认 connect 路径仍走 `rollback_failed_connect`。
- `tests/unit_tests/agentserver/mcp/test_command_mcp_handler.py`：`mcp.install` 探测失败返回 `connect_failed` 并收敛状态，安装保持可重试。

范围：仅 install 探测失败分支；探测成功仍翻 `connected`，认证失败/取消路径不变。

## 防错模式与资料同步

连接流程的非回滚模式必须把 `connecting` 记录收敛到明确的终态，不能只返回失败而不更新持久状态。无独立 spec 需要同步。

## 遗留与后续

仅单测覆盖，未做实机 Hub 安装验证。
