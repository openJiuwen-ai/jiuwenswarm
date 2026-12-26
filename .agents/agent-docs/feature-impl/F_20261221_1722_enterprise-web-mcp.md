---
id: F_20261221_1722_enterprise-web-mcp
title: 企业版 Web /mcp 命令（批次二）
type: F
author: hanxinyang
author_email: xyhan226@163.com
modules: [enterprise, web-ui]
files:
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/server/handlers/mcp.py
  - jiuwenswarm/server/management/mcp.py
  - jiuwenswarm/server/runtime/mcp/state_store.py
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/commandOutputScroll.ts
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/registry.ts
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/semantics.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/src/types/message.ts
  - jiuwenswarm/channels/web/frontend/tests/slashCommandRegistry.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/slashCommandSemantics.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/mcpCommandCard.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/chatCommandOutputScroll.test.mjs
  - tests/unit_tests/agentserver/mcp/test_enterprise_web_mcp_command.py
  - tests/unit_tests/agentserver/mcp/test_mcp_state_store.py
designs: []
design_note: 无独立 D：按需求实施。
migration_source: .agents/agent-docs/features/F_20261221_1722_enterprise-web-mcp.md
migration_revision: 820a14fbfc0c5a326388ae3e0d128aaa6c448a4c
migration_blob: 814fc653e6b4fb3e4c36ee5cef0478d34b6a9c24
migration_sha256: 9dd069afa2a24a6eabd560c11ba3f09eddf71c4ef88c689f140add65cfda783c
---

# 企业版 Web /mcp 命令（批次二）

## 改动内容

- 服务端 `server/handlers/mcp.py`：`handle_command_mcp` 在企业版且 `channel_id == "web"` 时走只读分支 `_handle_command_mcp_enterprise_web`；响应构造抽为 `_command_mcp_enterprise_web_response` 供真实分发路径复用，其余通道与个人版保持原进程级实现。可见集合 `_resolve_enterprise_web_mcp_entries`：模板 MCP 经 `load_effective_enterprise_config(request, [TemplateRefSlot.MCP])` + `mcp_entity_to_server_entry` 解析出全部候选；同时通过 `_list_visible_self_mcp_names` 合并已安装连接器包（`registry.list_local_packages()`，覆盖 builtin/hub/local 且含未连接关闭项）与 `state_store.list_registered_mcps()` 中的自定义/状态 MCP（跳过 stale 记录），并保留会话启用名单中仍未收录的名字；非模板 name 经 `_resolve_visible_mcp_entry` 依次按 `get_mcp_server_config`、`registry.build_config_entry`、状态记录 `record_to_mcp_entry` 解析，解析不到记 warning 跳过，模板同名优先且按 name 去重；取配置抛错返回 `MCP_CONFIG_UNAVAILABLE`。会话启用名单优先取请求 `params.mcp`（Web 扩展开关尚未经 `chat.send` 落盘时由前端携带），未携带时取 `get_session_equipment` 的 `session_equipment.mcp`，无会话装备快照（老会话）时兜底模板启用项；每个候选附带 `enabled`（会话是否启用，关闭状态的自装连接器同样展示为 `enabled=False`）。语义拆分：`list`（以及不带参数的 `/mcp`，前端按 `list` 发送）返回全部可见候选（含会话未启用项与关闭状态自装连接器，带 `enabled`）；`show` 仅返回已启用项，无名 `show` 返回已启用候选列表，`show <name>` 仅对已启用项返回详情并临时连接取 `tool_count`/`tool_count_status` 与 `tools`（连接失败时 `tools=[]`），未启用或不存在 name 返回 `MCP_NOT_FOUND`；`list_tools` 仅对已启用项连接，成功返回名单（可空）、连接失败返回 `MCP_INTERNAL`；缺 name 返回 `MCP_BAD_REQUEST`。个人版进程级 `show <name>` 同步拒绝未启用项，并在详情响应中携带 `tools`（复用 ToolMgr 与临时连接采集，语义不变）。描述字段：企业版从模板实体顶层 `description` 补回候选 entry（保留 `mcp_entity_to_server_entry` 原样），个人版经 `record_to_mcp_entry` 透传配置/状态中的 `description`；`_enrich_mcp_descriptions` 统一把纯文本或 `{zh,en}` 规整为当前界面语字符串，配置缺失时依次回退 `marketplace.installed_mcp_descriptions()` 与 `registry.get_connector_catalog_display()`，两者均无描述时省略该字段。
- 服务端 `server/management/mcp.py`：实际 Web 分发在 `McpManagement._handle_command_mcp` 命中企业版 Web 时复用上述响应构造，修复原先仅走进程级 `get_mcp_servers()` 导致模板 MCP 不展示的问题；个人版 show 同样在详情响应中携带 `tools`（复用 ToolMgr 与临时连接采集），语义不变。
- 服务端 `common/mcp_config.py`：新增 `fetch_mcp_tools_with_status`，与现有临时连接共用占位符解析/异常组归一/disconnect 清理，但把「连接成功」与「工具名单」分开返回 `(connected, tools)`；现有 `fetch_mcp_tools_via_temp_connection` 不改。
- 前端 `webHttpClient.ts`：ROUTES 增加 `command.mcp`（POST `/sessions/{session_id}/commands/mcp`）。
- 前端 `slashCommands/registry.ts`：注册 `mcp` 命令；`parseMcpSlashArgs` 解析裸/list/show/show name，其余子命令（写操作、inspect_inventory、list_tools、未知词、多余参数）回用法提示不发请求；`buildMcpCommandParams` 在 session 装备已 hydrate 时附带当前 `enabledMcps` 名单（`mcp` 字段），保证只读结果与面板开关即时一致；`formatMcpList/formatMcpDetail/formatMcpTools` 按纯文本格式渲染（有描述时一并附带；工具只展示名字与描述）；`formatMcpError` 按 error.code 映射文案；详情结果在消息上标记 `mcpDetailServer`；成功响应同时写入 `mcpCommandResult` 结构化 payload（list/detail/tools），错误仍只走纯文本；导出 `commandResultMessage` 与格式化函数供 MessageItem/测试复用。新增 `requestMcpTools` 拉取单个 MCP 工具名单；`executeMcpRequest` 归一结构化响应，`show <name>` 优先复用响应自带 `tools`，旧版详情未带 `tools` 且服务已启用时自动补拉一次 `list_tools`，失败保留旧式「查看工具」入口；`beginMcpCommandMessage`/`finishMcpCommandMessage`/`runMcpCommandWithFeedback` 先写入 `mcpCommandPending` 占位消息，等待期间展示加载卡片，完成后原地替换为最终结果（上下文无 `updateMessage` 时退回单条结果消息）。
- 前端 `InputArea.tsx`：两处斜杠命令上下文补充 `updateMessage`，使 `/mcp` 的 pending 加载卡片生效。
- 前端 `slashCommands/semantics.ts`：`shouldExecuteRegisteredSlashCommand` 对 `/mcp` 裸输入按 `list` 参与 allowed_args 判定（只勾 show 时裸 /mcp 按普通文本发送）。
- 前端 `ChatPanel/index.tsx` 与 `ChatPanel/commandOutputScroll.ts`：检测尾部新追加的斜杠命令结果消息（`isCommandOutput`）；与普通消息发送一致，强制滚动到底部并恢复跟随底部状态，覆盖 `/mcp` 执行、pending 占位出现及 `/mcp show` 列表行查看详情；原地替换沿用跟随逻辑，用户等待时主动上翻不会被拉回；切换会话恢复、加载更早历史和普通消息发送行为不变。
- 前端 `MessageItem.tsx`：新增 `McpStructuredCommandOutput` 卡片渲染 list（服务列表、启用/未启用统计与状态徽章、transport 标签、描述行与地址/本地进程 meta，缺失描述行不渲染；`/mcp` 与 `/mcp list` 的列表行不可点击；无名 `/mcp show` 的已启用行可点击触发 `/mcp show <name>`，请求中显示行内 spinner 并禁用重复点击）、detail（描述通栏字段仅存在时展示、接入方式、工具数量、地址；响应带 `tools` 时直接在详情卡片内嵌工具列表与计数，空列表显示空状态，不再显示「查看工具」按钮；无 `tools` 的旧式详情保留底部「查看工具」兼容入口）与 tools（工具列表卡片、工具描述缺失时隐藏，空列表显示空状态）；`mcpCommandPending` 时渲染加载卡片（`data-variant="loading"`、`aria-busy`）；旧历史消息无 `mcpCommandResult` 时仍按原 `commandOutput` 纯文本渲染。`McpDetailCommandOutput` 仅用于兼容旧详情消息，点击「查看工具」以 `action=list_tools` 追加结构化 tools 卡片消息（`/mcp show <name> tools`），请求同样携带当前已启用 MCP 名单，请求中按钮切换为 spinner 加载态并防重复，失败追加错误文案、已有详情不回退；list 与无名 show 不出按钮。卡片样式在 `ChatPanel.css`，全部使用现有语义主题变量，企业版与个人版共用；spinner 动画兼容 `prefers-reduced-motion`。
- 前端 `types/message.ts`：Message 增加 `mcpDetailServer`、`mcpCommandResult`（`McpCommandPayload`：list/detail/tools，复用 `McpServerItem`/`McpToolItem`，服务项新增 `description`，detail 增加可选 `tools`）与 `mcpCommandPending`；i18n zh/en 在 `chat.slash` 下补全部 mcp* 文案及卡片、加载态与查看详情提示文案。
- 测试：新增 `test_enterprise_web_mcp_command.py`（会话名单取数、模板优先/按名兜底/老会话兜底、请求 `mcp` 名单覆盖旧快照与显式空名单、list 含未启用项与关闭状态自装连接器、show 无名仅返回已启用项、show <name> 拒绝未启用项、show detail 携带 tools、个人版 handler/management show 携带 tools、已安装包与状态 MCP 合并去重与 stale 过滤、list_tools 拒绝未启用项、模板与自装 MCP 描述、个人版配置/市场描述兜底、无描述省略、详情工具状态、list_tools 成功/空/连接失败、错误码、个人版与非 web 回退、个人版 show 拒绝未启用项、经 `McpManagement._handle_command_mcp` 真实分发路径取会话模板 MCP 与关闭状态自装连接器）；`test_mcp_state_store.py` 覆盖 description 透传；`slashCommandRegistry.test.mjs` 补 /mcp 解析/格式化/错误映射/详情标记/结构化 payload/描述兜底与请求携带已启用 MCP 名单、详情内嵌 tools、缺 tools 自动补拉与禁用项跳过补拉、pending 加载消息原地替换与错误清理；`slashCommandSemantics.test.mjs` 补裸 /mcp 与参数门控、个人版不受管控、企业版 team 已勾选可用；`mcpCommandCard.test.mjs` 覆盖列表/详情/工具/空态卡片渲染、描述缺失隐藏、详情内嵌工具直接展示、`/mcp list` 与裸 `/mcp` 行不可点击、`/mcp show` 已启用行点击触发详情并原地替换 pending 消息、pending 加载卡片、查看工具按钮加载反馈、查看工具请求与追加 payload、无 payload 旧消息纯文本兜底。

## 验证

- 2026-12-21：定向运行 `test_enterprise_web_mcp_command.py`、`test_mcp_dual_source_routing.py`、`test_command_mcp_handler.py`，68 passed。
- 2026-12-22：定向运行 `.venv\Scripts\python.exe -m pytest tests/unit_tests/agentserver/mcp/test_enterprise_web_mcp_command.py tests/unit_tests/agentserver/mcp/test_mcp_dual_source_routing.py -q --no-cov`，44 passed；前端运行 `npm run test:slash-command-registry`（66 passed）、`npm run test:enabled-extensions`（9 passed）、`npm run test:slash-command-semantics`（23 passed）。
- 2026-12-22（结构化卡片与描述字段）：定向运行 `test_enterprise_web_mcp_command.py`、`test_mcp_dual_source_routing.py`、`test_mcp_state_store.py`，71 passed；前端运行 `npm run test:slash-command-registry`（67 passed）、`npm run test:mcp-command-card`（4 passed）、`npm run test:i18n-locales`（9 passed）、`npm run test:enabled-extensions`（9 passed）、`npm run test:slash-command-semantics`（23 passed）。均为单元/渲染验证，未做服务器部署与真实 MCP 联调。
- 2026-12-22（关闭状态自装连接器可见性修复）：定向运行 `test_enterprise_web_mcp_command.py`、`test_mcp_state_store.py`，56 passed；`git diff --check` 通过。仅后端语义修复，未改前端与构建产物。
- 2026-12-22（修正 show 语义）：`list` / 裸 `/mcp` 展示启用与未启用项，`show` 仅展示已启用项；定向运行 `test_enterprise_web_mcp_command.py`、`test_mcp_dual_source_routing.py` 与 `test_mcp_state_store.py`，73 passed；前端 `npm run test:slash-command-registry` 67 passed；`git diff --check` 通过。
- 2026-12-22（易用性优化：详情内嵌工具、列表点击查看详情与加载反馈）：定向运行 `test_enterprise_web_mcp_command.py`、`test_mcp_dual_source_routing.py`、`test_mcp_state_store.py`，74 passed；前端 `npm run test:slash-command-registry`（71 passed）、`npm run test:mcp-command-card`（8 passed）、`npm run test:i18n-locales`（9 passed）、`npm run test:enabled-extensions`（9 passed）、`npm run test:slash-command-semantics`（23 passed）与 `tsc --noEmit` 通过；均为单元/渲染验证，未做真实 MCP 联调。
- 2026-12-22（斜杠命令结果滚动到底部）：前端 `npm run test:command-output-scroll`、`npm run test:slash-command-registry`、`npm run test:mcp-command-card` 与 `tsc --noEmit` 通过；均为单元测试，未做真实浏览器联调。
- 2026-12-22（MCP 未找到报错文案）：`chat.slash.mcpNotFound` 中英文分别调整为“没有找到这个可用的 MCP，请检查是否已启用或安装”与 “No available MCP server found. Check whether it is enabled or installed.”；`npm run test:slash-command-registry` 与 `npm run test:i18n-locales` 通过。
- 2026-12-23（修正列表点击范围）：`/mcp` 与 `/mcp list` 列表行不可点击；无名 `/mcp show` 的已启用列表行恢复点击查看详情并保留 pending/工具加载反馈；前端 `npm run test:mcp-command-card`（9 passed）、`npm run test:slash-command-registry`（71 passed）、`npm run test:i18n-locales`（9 passed）与 `npm run build` 通过；未做真实浏览器联调。
