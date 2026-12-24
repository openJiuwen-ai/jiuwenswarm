# AgentServer 与 Harness 示例插件及事件接入

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 | feature |
| 编号 / slug | `F_36 / agentserver-harness-examples` |
| 所属模块 | `jiuwenswarm/extensions_v2/examples/`、`jiuwenswarm/server/runtime/commands/`、agent-core `core/single_agent` |
| 设计依据 | [内置事件开发模板（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/designs/builtin-event-development-guide.md)、[系统插件包开发指南（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/designs/system-plugin-package-guide.md)、[内置事件开发指南](https://gitcode.com/openJiuwen/agent-core/blob/develop/openjiuwen/core/events/docs/designs/events-extension-development-guide.md) |
| 关联 feature | [F_05 平台事件（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/features/F_05_platform-events.md)、[F_30 `server.run_command`](F_30_server-run-command.md)；server [F_10 宿主斜杠命令接入](../../../server/docs/features/F_10_extensions-server-run-command.md)；agent-core [F_19 `tool.call` ReAct 边界](https://gitcode.com/openJiuwen/agent-core/blob/develop/openjiuwen/core/events/docs/features/F_19_tool-call-react-boundary.md) |
| 最近修订 | 2026-12-21 |
| 状态 | 已实现；单测与前端任务实测通过 |

## 目标

提供两个可直接安装、可在前端对话中观察效果的示例包，分别验证两层扩展入口：

- **AgentServer 宿主层**：扩展通过 `server.run_command` 参与宿主斜杠命令，无需修改宿主命令表。
- **Harness 层**：扩展通过 agent-core 的 `tool.call` 参与 AgentLoop 工具批处理，不需要 WebUI 声明。

## 示例包

### AgentServer 命令示例

目录：[examples/agent_server_command_demo](../../examples/agent_server_command_demo)。

- 包 ID：`example.agentserver-command`，域：`agentserver`。
- 事件：`server.run_command`，匹配 `{"command": "plugin-ping"}`，USER Handler。
- 行为：短路原生命令路径，返回 `[AgentServer插件] pong <args>`。
- 前端验证：新建任务后发送 `/plugin-ping hello`，对话出现 `[AgentServer插件] pong hello`。

### Harness 工具结果增强示例

目录：[examples/harness_tool_enrich_demo](../../examples/harness_tool_enrich_demo)。

- 包 ID：`example.harness-tool-enrich`，域：`agentserver`。
- 事件：`tool.call`，匹配所有工具调用，USER Handler。
- 行为：先调用 `next_handler` 执行真实工具，再通过 `ops.package.name()` 读取包名、通过 `ops.store.get/set` 记录包级批处理次数，最后把包含包名和次数的 Ops 横幅前置到 `read_file`、`list_files`、`glob` 的结果文本；其他工具结果保持不变。Ops 失败时回退到原始结果。
- 前端验证：新建任务并让 Agent 调用 `read_file`，最终回答复述工具结果第一行时显示 Ops 横幅，随后继续显示真实文件内容。

两个包都不声明 `ui`，分别验证宿主事件短路和 Harness 事件中的 `next_handler` 继续、Ops 调用与结果改写，不依赖 WebUI 渲染。

## 宿主与核心接入

- AgentServer 在 `JiuWenSwarmDeepAdapter._handle_slash_command` 外增加 `run_adapter_slash_command` 包装，按 `server.run_command` 合同触发事件；无 V2 总线、无匹配插件或属于既有保留命令时保持原路径。细节见 [server F_10](../../../server/docs/features/F_10_extensions-server-run-command.md)。
- agent-core 在 `ReActAgent._execute_tool_call` 上用 `react_tool_call_scope` 标记批处理所属的 `AbilityManager`；共享的 `EventfulAbilityManager` 在 `Runner` 已发布总线时触发一次 `tool.call`。继续、改写和短路结果由现有 CORE 与 `apply_tool_call_outputs` 处理。细节见 agent-core [F_19](https://gitcode.com/openJiuwen/agent-core/blob/develop/openjiuwen/core/events/docs/features/F_19_tool-call-react-boundary.md)。

## 验证

- `tests/unit_tests/extensions_v2/test_example_plugins.py`：安装两个示例包，验证 `/plugin-ping` 短路与未处理命令回退、`tool.call` 中真实工具只执行一次且结果前缀包含包级计数横幅、连续两次批处理计数递增，以及 `EventfulAbilityManager` 在 ReAct scope 内触发事件（3 项通过）。
- 前端 E2E：执行 `uv run jiuwenswarm-start dev`，访问 `http://localhost:5173` 新建任务。AgentServer 命令示例返回固定回执；Harness 示例的最终回答复述工具结果第一行时显示 `[Harness插件] 已使用 ops 记录第 N 次工具批处理（package=example.harness-tool-enrich）`，工具正文仍来自真实 `read_file` 结果。

## 边界与后续

- 本特性只接入 `server.run_command` 与 `tool.call`。后续 [F_37](F_37_release-0.2.11-backend-migration.md) 已按 D17=A 接入 `session.start`、`session.end`、`context.usage.updated`、`session.queries`、`session.append`；`prompt.compose`、`turn.*`、`agent.register`、`prompt.context` 等事件仍未接入真实主链路。
- 迁移方案 C1-8 的逐 Handler 超时、嵌套上限与宿主侧总超时尚未实现；当前示例依赖 EventBus 现有失败处理。
- Harness 示例只增强只读工具的结果文本，真实工具仍通过 `next_handler` 执行；包级存储计数会随着工具批处理持续递增，验证完成后可按需禁用示例包。
- 当前分支前端没有迁移 `features/webui`，示例通过既有对话界面和事件回执验证；WebUI 槽位与渲染端点未在本特性中验证。
