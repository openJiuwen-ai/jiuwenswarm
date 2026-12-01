---
id: B_20261130_1527_manual-compact-tool-schema
title: 手动压缩兼容无参数定义的智能体卡片
type: B
author: l_x_d
author_email: linxiangda@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/agent_ws_server.py
  - jiuwenswarm/server/handlers/commands.py
  - jiuwenswarm/server/management/commands.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/utils/stream_utils.py
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/registry.ts
  - jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/compact.ts
  - jiuwenswarm/channels/tui/frontend/tests/compact-command.test.mjs
  - tests/unit_tests/agentserver/test_input_guard.py
  - tests/unit_tests/agentserver/test_context_usage.py
  - tests/unit_tests/agentserver/test_agentserver_cli_commands.py
designs: []
design_note: 延续现有的手动压缩与用量查询契约，修正工具定义的统计转换。
---

# 手动压缩兼容无参数定义的智能体卡片

## 现象与根因

Work 模式完成一轮对话后执行 `/compact`，Web 显示网络异常或请求超时。两次请求实际都到达 AgentServer，并在压缩前的 token 统计中因 `ToolInfo.parameters` 校验失败返回错误。`/context` 的工具 token 统计也能触发相同异常。

Core 的 `AgentCard.input_params` 默认是 `None`，`ToolInfo.parameters` 接受字典或 Pydantic 模型类型。适配器在从卡片构造统计所需的 `ToolInfo` 时，将已存在的 `None` 原样传入。这里统一用空字典表示缺省参数定义，保留已有的非空参数定义和卡片自身的转换方法。

## 手动压缩与用量统计

手动压缩的结果以 Core 返回和上下文保存为准。压缩前或压缩后的展示统计抛错时记录日志，成功响应继续返回 `result: compressed`，`stats` 为 `null`。会话快照照常保存。压缩有摘要时，命令入口照常保留压缩边界和摘要并发送完成事件。Web 和 TUI 在统计缺失时显示压缩成功，省略 token 变化。

## 回归证据

- workswarm `1192af306c` 加本次修改，agent-core `release/v0.1.22` 的 `0d95413363aa`。使用真实 `AgentCard` 的两个新增用例在修复前均复现 `ToolInfo.parameters` 校验异常，修复后与 `/compact` 及用量查询相关的定向用例共 12 项通过。
- 在独立会话中使用真实适配器和 Core 压缩器，注册无参数定义的 `AgentCard`，用替身模型返回摘要。手动压缩返回 `compressed`，含提示词和工具定义的总 token 统计从 120086 降到 229。
- 本地测试实例重启后保留原测试会话，Web 页面和 WebSocket 握手成功。修复后的验证使用替身模型。
- 独立向压缩前、压缩后统计注入异常，两种场景都通过真实适配器和 Core 压缩器完成压缩并在磁盘生成快照，返回 `compressed` 与 `stats: null`。后端 16 项定向测试、Web 的 25 项斜杠命令测试和 TUI 无统计成功提示验证通过。

## 检视修订

InputGuard 在 `list_tool_info()` 不可用或抛错时回退到能力卡片。回退转换与 `/context`、`/compact` 共用同一处缺省参数归一化。两个统计失败日志按 120 字符行宽拆分。

普通命令和管理宿主入口均在压缩成功且有摘要时写入历史并发出完成事件。回归从真实历史文件读回压缩边界和摘要。可用的 Core 事件统计保留。TUI 只在压缩前后两个 token 数都可用时显示变化。

本分支后端定向测试通过 135 项，Web 斜杠命令通过 25 项，TUI 压缩命令通过 3 项。
