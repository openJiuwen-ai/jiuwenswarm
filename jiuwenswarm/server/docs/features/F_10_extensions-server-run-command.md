# AgentServer 斜杠命令接入 Extensions V2

| 项 | 内容 |
| --- | --- |
| 日期 | 2026-12-23 |
| 范围 | `jiuwenswarm/server/runtime/commands/adapter_commands.py`、`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py` |
| 状态 | 已实现；单测和前端 `/plugin-ping` 实测通过；后续宿主事件桥接见 F_11 |
| 测试基线 | `tests/unit_tests/extensions_v2/test_example_plugins.py` 3 项通过；`test_server_run_command_adapter.py` 74 passed（依赖未迁移 release Host 模块的 6 个用例已从迁移测试集移除） |
| 关联规约 | [S_02 请求流水线与分发](../specs/S_02_request-pipeline-dispatch.md)；Extensions V2 [F_30 `server.run_command`](../../../extensions_v2/docs/features/F_30_server-run-command.md)、[S_17 `server.run_command`（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md) |
| 实现位置 | `jiuwenswarm/server/runtime/commands/adapter_commands.py`、`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py` |
| 示例包 | `jiuwenswarm/extensions_v2/examples/agent_server_command_demo/` |
| Refs | 无 |

## 背景

AgentServer 原先只由 `JiuWenSwarmDeepAdapter._handle_slash_command` 处理 TUI `/goal` 与演进类命令，Extensions V2 的 `server.run_command` 事件已经定义但没有真实宿主入口。因此 V2 包无法在对话中注册自定义斜杠命令，也无法验证 AgentServer 宿主层的事件链。

## 决策与行为

- `_handle_slash_command` 保留为宿主入口，内部委托 `run_adapter_slash_command` 围绕原生命令路径分发。
- V2 装配未就绪、命令文本无法解析，或 `/goal`（非 TUI）与 Web 带参数的 `/plan`、`/fork` 时，直接走原生命令实现，避免改变既有语义。
- 其余命令解析命令名和参数，构造仅由服务端事实得到的 `SessionContext`，通过 `dispatch_server_run_command` 触发 `server.run_command`。原生命令实现作为 CORE 的回调；插件短路时返回 `text` 结果，未短路时保留原生命令返回值不变。
- 命令来源根据 `channel_id` 映射为 `CommandOrigin`；隐藏用户上下文由 `append_command_context` 通过现有 Session/ContextEngine 写入，不可用时明确报错。
- 示例包注册 `/plugin-ping`，前端发送 `/plugin-ping hello` 时返回 `[AgentServer插件] pong hello`。

## 边界与限制

- 本特性仍只负责 `server.run_command` 入口。后续 D17=A 已接入 `session.start`、`session.end`、`context.usage.updated`、`session.queries`、`session.append`，见 [F_11](F_11_extension-v2-host-lifecycle-bridges.md)。`prompt.context`、`session.attach/detach`、`session.send/receive`、`session.files` 仍不支持。
- `SessionContext` 已能带入当前会话已绑定的 workspace 快照、活动模型和规范化 session id；release 的完整 history/query Host 模块未迁移，模型信息仍以当前宿主事实为准。
- 命令参数和输出仍受 `server.run_command` 现有校验约束；插件不能用文本替换撤销面板、审批、goal 或 follow-up 结果。

## 拒绝的方案

- 不改写 `handlers/commands.py` 的固定命令集合：这样无法让扩展包在不改宿主代码的情况下注册新命令。
- 不在命令回调里直接调用 `EventBus.trigger` 而不复用 `dispatch_server_run_command`：会丢失参数重写、原生结果校验和隐藏上下文的单次消费语义。
- 不把 `/goal`（Web）和带参数的 `/plan`、`/fork` 交给扩展链：这些文本在原产品中不是宿主命令，保持原样可避免行为回归。

## 验证

- `tests/unit_tests/extensions_v2/test_example_plugins.py` 覆盖示例包安装、自定义命令短路、未处理命令回退到原生路径。
- 运行 `uv run jiuwenswarm-start dev` 后，在 `http://localhost:5173` 新建任务并发送 `/plugin-ping hello`，前端得到插件固定回执。

## 已知遗留

- D17=A 仍不包含 `prompt.context`、`session.attach/detach`、`session.send/receive`、`session.files` 与团队事件；`session.end` 当前挂在显式删除路径，平台 history 写入尚未全部接入 `session.append`。
- `SessionContext` 的完整历史、查询和模型元数据依赖未迁移的 release Host 模块；相关目标测试未纳入本迁移测试集。
- 依赖 release Host 模块的 6 个 `server.run_command` 适配用例已从迁移测试集移除，详见 F_11。
