---
id: B_20261225_1700_enterprise-preset-name-conflict
title: 企业版预置连接器与广场/自定义同名后运行时身份冲突
type: B
author: meizi6
author_email: meizi1@huawei.com
modules:
  - jiuwenswarm/server/runtime/mcp
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/mcp/marketplace.py
  - jiuwenswarm/server/runtime/mcp/marketplace_ops.py
  - jiuwenswarm/server/runtime/mcp/ops_dispatch.py
  - jiuwenswarm/server/runtime/mcp/connection_ops.py
  - jiuwenswarm/server/management/mcp.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts
  - jiuwenswarm/channels/web/frontend/src/services/connectorApi.ts
  - jiuwenswarm/channels/web/frontend/src/types/connector.ts
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/MarketplacePage.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/McpDetailPage.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ExtensionPickerPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/agentserver/mcp/test_enterprise_preset_name_conflict.py
  - tests/unit_tests/agentserver/mcp/test_enterprise_preset_mcp_cards.py
  - tests/unit_tests/agentserver/mcp/test_enterprise_session_mcp_reconcile.py
  - tests/unit_tests/agentserver/mcp/test_mcp_list_query.py
designs: []
design_note: 依据企业连接器整体设计中运行时身份为 mcp.servers[].name 的约定，以及 GitCode issue 8876 的已确认处理规则；无独立 D 文档。
---

# 企业版预置连接器与广场/自定义同名后运行时身份冲突修复记录

## 现象与影响

GitCode [issue 8876](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8876)：企业版同一 Agent 内，管理员下发的预置连接器与用户从广场安装或自定义注册的连接器可以使用同一个运行时名称。

复现后可见：

- 广场安装同名包成功。
- 「我的扩展」合并时本地同名卡片挤掉预置卡片。
- `mcp.show` 按服务名查找时落到本地包，详情和工具来自广场地址，而不是预置模板。
- 会话按名称挂载 MCP 时，本地 `state.json` 会盖住预置。
- 管理员后加同名预置时，用户侧已经装好的广场包继续占用该名称。

运行时身份是 `mcp.servers[].name`，`chat.send` 的 `mcp` / `enabledMcps` 也是名称列表。同名共存会让界面和实际调用指向不同连接器。个人版没有 `mcp_template` 预置，广场安装本来就会拒绝内置同名，因此这次规则只约束企业版。

## 关联设计与当前契约

无独立设计文档。依据：

- `/root/mz1/agent-runtime/docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业连接器整体设计.md`：预置来自 `mcp_template`，运行时按服务名识别。
- 已确认处理规则：同一 Agent 内连接器运行时名称唯一；广场安装和自定义注册遇到预置同名直接拒绝；管理员后加同名预置时，预置继续可调用，本地同名项保留在「我的」列表并标记停用；提示出现在列表、详情和会话选择器，不在聊天运行时弹窗；不改全局 `get_mcp_servers()` 合并顺序，避免影响个人版。

`F_20261209_1122_mcp-api-v2` 仍记录当时的接口形态，其中 `MCP_NAME_CONFLICT` 只写了自定义注册与内置/市场/本地包冲突。本次把企业预置同名纳入同一错误码，属于当前实现，不回写该历史特性文档。

## 根因与修复决策

根因是企业版把「展示身份」和「运行时名称」拆开处理，但合并、安装、注册、详情和会话挂载没有统一以预置名称为准：

- 「我的」合并时本地已有名称优先，预置卡片被丢掉。
- 安装和自定义注册没有对照当前 Agent 的预置名称。
- 按服务名 `mcp.show` 先查本地包。
- `register_mcp_by_name` 先查本地配置，企业会话会挂上同名广场包。
- 卸载把同名项当成不可删除的预置。

选择名称唯一并拒绝新的同名安装/注册，而不是像技能那样允许共存。技能可以靠来源区分；MCP 会话挂载和工具调用只认服务名。

具体行为：

- 企业版广场安装、自定义注册遇到当前 Agent 预置同名时返回 `MCP_NAME_CONFLICT`。
- 「我的」列表同时保留本地项和预置项；本地项带 `conflict_with_preset`。自定义残留若 `id` 等于服务名，改为 `local__{name}`，避免详情落到预置。
- 按服务名查看详情时优先返回预置，即使已安装 Hub 记录的 `asset_id` 与该服务名相同也不跳过预置匹配。残留本地项通过 `source=hub|customize` 打开，便于卸载或删除。不是预置名的 Hub `asset_id` 仍按资产记录打开。
- 会话选择器隐藏冲突本地项。列表和详情提示用户卸载或删除本地同名项。
- 企业版按名称注册运行时 MCP 时优先使用预置缓存；个人版仍先本地后缓存。
- 预置详情拉取工具失败时，详情仍应打开。mz1 上不可达预置地址会让 MCP 客户端抛出 `CancelledError`，原先只捕获 `Exception`，导致 `mcp.show` 被取消。现在把这种失败当成工具列表为空；真正的请求取消仍向上抛。
- `fill_mcp_tools_fallback` 仅在企业版跳过预置卡片的本地补工具；个人版仍走原来的补工具路径。
- 前端 `MCP_NAME_CONFLICT` 中英文提示、残留项停用展示、选择器过滤、详情 `source` 参数和批量卸载标识调整都只在企业版生效。个人版自定义注册撞内置名时，仍显示原来的后端原文。
- 冲突残留的自定义项若仍连接，详情页先解绑再删除；不能直接进入删除确认，否则连接态守卫会立刻关掉弹窗。

未改全局 `get_mcp_servers()` 的 `state.json` 优先顺序，个人版路径保持原样。

## 回归证据与适用范围

候选：本地 `release_1224_bugfix`，基线 `cc63c94357`，未提交工作区改动。

单元测试（`.venv/bin/pytest --no-cov`）：

- `tests/unit_tests/agentserver/mcp/test_enterprise_preset_name_conflict.py`
- `tests/unit_tests/agentserver/mcp/test_enterprise_preset_mcp_cards.py`
- `tests/unit_tests/agentserver/mcp/test_enterprise_session_mcp_reconcile.py`
- `tests/unit_tests/agentserver/mcp/test_mcp_list_query.py`
- `tests/unit_tests/agentserver/mcp/test_register_custom_mcp.py`

结果：108 passed。覆盖企业拒绝、个人版跳过、详情优先预置、残留项按 source 打开、同名本地包可卸载、预置工具列表遇到 `CancelledError` 时详情仍返回、企业预置卡片不被本地 fallback 填工具，以及个人版 `fill_mcp_tools_fallback` 仍走原路径。前端 `connectorStoreFriendlyErrors` 覆盖个人版保留 `MCP_NAME_CONFLICT` 原文、企业版映射中文提示。后续补了 `asset_id` 与服务名相同仍返回预置，以及冲突自定义项连接态先解绑的回归。

mz1（namespace `mz1`，用户 `user1`，Web `http://127.0.0.1:30090`）用临时预置 `amap`、`hi8-workdays` 验证，验证后已解绑并删除这两份模板，Agent 模板恢复为原来的 `default_model` 引用。用户原有广场包 `harmonyos-mcp`、`hi8-workdays` 仍保留。

实际入口与观察：

- `mcp.list filter=mine`：残留广场 `hi8-workdays` 带 `conflict_with_preset: true`，同时出现企业预置 `amap`、`hi8-workdays`。
- 广场安装 `amap` 返回 `MCP_NAME_CONFLICT`。
- 自定义注册 `hi8-workdays` 返回 `MCP_NAME_CONFLICT`，文案指向企业预置。
- 默认 `mcp.show amap` / `hi8-workdays` 返回 `source=enterprise`；`source=hub` 仍返回残留广场包。
- 页面「我的扩展」残留卡片显示「已停用」和冲突说明，且没有「使用」；预置详情可打开。会话「+ / 扩展 / 连接器」只列出 HarmonyOS 与两个预置，不列出残留同名项。广场安装高德地图弹出名称冲突提示。

未验证：个人版实机、聊天真正调用预置工具（探测预置 URL 为不可达地址）、残留项在 mz1 上的实际卸载（避免拆掉用户原有 `hi8-workdays`）。卸载路径由单元测试覆盖。

重验条件：企业预置加载、mine 合并、`mcp.show` / install / register_custom、会话 MCP 注册顺序，或前端 `conflictWithPreset` 展示发生变化时。

## 防错模式与资料同步

可复用约束：企业版 MCP 的运行时名称在同一 Agent 内唯一；预置名称优先于本地同名包；详情补工具失败不得取消 `mcp.show`；这次冲突提示和列表交互只约束企业版。本次写入本故障记录。当前没有独立 MCP spec 可同步。前端冲突文案已同时提供中英文。

## 遗留与后续

- 全局 `get_mcp_servers()` 仍是 `state.json` 覆盖同名项。企业会话挂载已改为优先预置缓存，但其他直接读该合并结果的路径仍可能看到本地同名配置。
- 验证用的临时预置已清理。代码未提交，也未开 PR。
- 个人版未做实机回归；单元测试覆盖了个人版跳过预置冲突检查、个人版缓存回退、个人版保留 `MCP_NAME_CONFLICT` 原文，以及个人版 `fill_mcp_tools_fallback` 原路径。
