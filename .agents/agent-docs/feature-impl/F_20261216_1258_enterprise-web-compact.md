---
id: F_20261216_1258_enterprise-web-compact
title: 企业版 Web 斜杠命令目录与 /compact（批次一）
type: F
author: hanxinyang
author_email: xyhan226@163.com
modules: [enterprise, web-ui]
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/registry.ts
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/semantics.ts
  - jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/src/types/message.ts
  - jiuwenswarm/channels/web/frontend/tests/enterpriseUiVisibility.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/slashCommandRegistry.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/slashCommandSemantics.test.mjs
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py
  - jiuwenswarm/server/dispatch.py
  - jiuwenswarm/server/handlers/commands.py
  - jiuwenswarm/server/management/commands.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/session/query_messages.py
  - jiuwenswarm/server/wire_truncate.py
  - jiuwenswarm/server/worker/execution_requests.py
  - tests/unit_tests/agentserver/test_agentserver_cli_commands.py
  - tests/unit_tests/agentserver/test_enterprise_session_bootstrap.py
  - tests/unit_tests/server/test_handler_dispatch_agents.py
designs: []
design_note: 无独立 D：按需求实施。
migration_source: .agents/agent-docs/features/F_20261216_1258_enterprise-web-compact.md
migration_revision: 19547a49f30c641c6a7b946b1df5d5bef4c59056
migration_blob: cc5484353fe0922b1c68a9f0bd3b9b9c213652cf
migration_sha256: 45d3790547c3a8c98d4a8dc5b397fcffbaadabad7794b56634852795fe6a56a5
---

# 企业版 Web 斜杠命令目录与 /compact（批次一）

## 改动内容

- `webHttpClient.ts`：`ROUTES` 增加 `commands.list`（GET `/commands`）、`command.compact`（POST `/sessions/{session_id}/commands/compact`）与 `command.compact.status`（GET `/sessions/{session_id}/commands/compact/{operation_id}`）映射。
- `semantics.ts`：新增 `isSlashCommandArgsAllowed` 与 `SlashCommandExecutionOptions`，`shouldExecuteRegisteredSlashCommand` 按命令的 `allowed_args` 判定——企业版未勾选的命令或参数不执行，按普通文本发送；`supportsWebSlashCommands(mode, enterprise)` 让企业版 team 与普通会话共用命令目录，个人版 team 保持关闭。
- `InputArea.tsx`：命令目录与技能目录拆分加载、失败互不拖累；切换 Agent 时重置并重新拉取命令目录；`slashExecutionOptions` 将当前命令的 `allowed_args` 传给执行判定。
- `registry.ts`：企业版 `/compact` 改为提交任务并每 3 秒轮询 `command.compact.status` 到终态（`compactResultOutput` 复用结果文案；提交被 `FORBIDDEN` 拒绝时提示 `compactForbidden`；任务丢失 `reason=lost` 时提示 `compactLost`；同一会话避免重复提交/重复轮询）；个人版保持同步单请求（超时 600 秒）；`restoreCompactOperationFromHistory` 在刷新后按历史最近一条 `context.compact_task` 记录继续轮询或直接回显终态（个人版忽略）。
- `historyRestore.ts` / `App.tsx` / `MessageItem.tsx` / `types/message.ts` / i18n：解析并回放 `context.compact_task` 任务状态记录；`isCompactTaskStatus` 记录只用于恢复任务进度，不作对话展示；补充中英文 `compactForbidden`、`compactLost` 文案。
- 服务端 `handlers/commands.py`：企业版且 `channel_id == "web"` 时 `command.compact` 走异步任务（内存登记`_CompactOperation`、立即返回 `operation_id`、进行中重复提交幂等、终态写 `context.compact_task` 记录）；其余通道与个人版走同步核心 `_run_compact_core`；新增 `handle_command_compact_status`（未知或重启后 `operation_id` 返回 `failed` + `reason=lost`）。`management/commands.py` 管理 WS 路径共享同一异步分支。同步核心保持请求透传给 `get_agent` 与 `compress_context`，不构建根 DeepAgent。
- 服务端登记与记录：`common/schema/message.py` 增加 `COMMAND_COMPACT_STATUS`；`server/dispatch.py`、`server/worker/execution_requests.py`、`extensions/runtime_management_extension/pod_rest_map.py` 注册状态查询方法与路由；`server/runtime/session/query_messages.py`、`server/wire_truncate.py` 保留 `context.compact_task` 记录；`server/runtime/agent_adapter/interface.py`、`interface_deep.py` 在 `compress_context` 冷启动时透传 request 并应用企业版模型配置。
- 测试：`slashCommandSemantics.test.mjs`、`enterpriseUiVisibility.test.mjs` 覆盖 `allowed_args` 过滤、企业版 team 已勾选命令可执行与个人版 team 全部关闭；`slashCommandRegistry.test.mjs` 覆盖企业版提交轮询、失败/丢失文案、刷新恢复去重与个人版同步；`test_agentserver_cli_commands.py` 覆盖企业版 web 异步任务、幂等、失败、lost、非 web 同步、个人版同步、管理 WS 路径与请求透传；`test_handler_dispatch_agents.py` 校验处理方法注册表；`test_enterprise_session_bootstrap.py` 覆盖冷启动企业模型 bootstrap。
- 评审修复（2026-12-23）：`_COMPACT_OPERATIONS` 增加上界 `_COMPACT_OPERATIONS_MAX_ENTRIES = 1024`，新会话登记超限时按插入顺序淘汰最早终态条目（`accepted`/`running` 进行中任务不淘汰，极端全进行中时可短暂超过上界），避免长期运行内存无界增长；被淘汰的 `operation_id` 查询返回 `failed` + `reason=lost`。后台压缩任务改用模块级强引用集合 `_COMPACT_TASKS` 暂存并在 `add_done_callback` 中移除、记录未预期异常，避免事件循环只弱引用导致任务被丢弃；`_run_compact_operation` 捕获 `asyncio.CancelledError` 时写入 `failed` 内存终态（`error="compaction cancelled"`）与 `context.compact_task` 终态历史记录后再重新抛出，不把取消伪装成成功或静默丢失。
- 测试（评审修复）：`test_enterprise_web_compact_operations_evict_oldest_terminal` 覆盖有界淘汰且跳过进行中任务；`test_enterprise_web_compact_cancel_writes_failed_terminal` 覆盖取消写 `failed` 终态与历史记录、任务完成后从强引用集合移除。

## 验证

- 2026-12-23（评审修复）：定向运行 `test_agentserver_cli_commands.py`，新增两条用例通过，企业版 web compact 相关既有用例全部通过（整文件 58 passed，另有 18 条 `test_internal_jiuwenbox_bootstrap_persists_enabled` 因本工作区 venv 的 `openjiuwen.harness.rails.evolution.EvolutionManager` 导入失败而失败，与本改无关）；`git diff --check` 通过。
