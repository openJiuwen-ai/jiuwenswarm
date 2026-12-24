# Extensions V2 宿主生命周期与查询/追加桥接

## 元信息

| 项 | 内容 |
| --- | --- |
| 日期 | 2026-12-23 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`、`interface.py`、`jiuwenswarm/server/handlers/session.py`、`jiuwenswarm/server/runtime/commands/adapter_commands.py`、`jiuwenswarm/agents/harness/team/config_loader.py` |
| 状态 | 已实现；定向测试通过 |
| 测试基线 | 新增宿主桥接 10 项、示例 3 项通过；`test_server_run_command_adapter.py` 74 passed（依赖未迁移 release Host 模块的 6 个用例已从迁移测试集移除） |
| 关联规约 | [S_02 请求流水线与分发](../specs/S_02_request-pipeline-dispatch.md)、[S_03 运行时 Agent 管理](../specs/S_03_runtime-agent-management.md)；Extensions V2 [S_07 用量查询（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_07_session-usage-ops.md)、[S_08 查询事件（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md)、[S_09 session.start（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_09_session-start.md)、[S_10 session.end（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_10_session-end.md) |
| 关联 feature | Extensions V2 [F_37](../../../extensions_v2/docs/features/F_37_release-0.2.11-backend-migration.md)、本模块 [F_10](F_10_extensions-server-run-command.md) |
| 实现位置 | 见范围 |
| Refs | 无 |

## 背景

按 D17=A，在当前 AgentServer 模块上补齐 Extension V2 宿主事件入口，不整体迁移 release 的 session/query Host 模块。

## 决策与行为

- `session.start`：`interface_deep` 在运行配置、cwd 和模型绑定后调用 extension manager 的 `SessionStartGate`；当前三条 chat.send 入口共用该 helper。
- `context.usage.updated`：`chat.usage_summary` 事件发布时通知本轮用量；包含当前 cwd、项目根和活动模型快照。
- `session.end`：挂在显式 `session.delete` 的 main/agent 会话路径，使用兼容层的 `notify_session_end`。通知失败和超时只记录日志，不阻断会话删除。
- `session.queries`：兼容层基于当前 `session_history`/`session_metadata` 实现七个查询，并返回 release 约定的查询值。
- `session.append`：兼容层通过 `session.append` 事件链提交扩展备注和 `_session_append` 幂等标记；本轮未改造所有同步平台 history 写入入口。
- `server.run_command`：命令上下文从当前 adapter 的已绑定 workspace 快照、活动模型和规范化 session id 取值，不回退到进程 cwd 或额外模型解析。
- 团队 Ops：`config_loader` 增加 `resolve_team_hide_dm`，使 `ops.team` 只读命名空间能在当前 AgentServer 装配中注册；团队事件继续受 D19=A 限制。

## 拒绝的方案

- 不在 `cleanup_session_runtime` 上触发 `session.end`：客户端断开、warm-pool 回收也会经过该入口，会产生错误的结束通知。
- 不迁移 release 的 `history_context`、`model_selection_store`、`query_views` 等 Host 模块：与 D14 / D17=A 冲突。
- 不在本次改动中引入 `agent-gateway` 或 WebUI 桥接：D12=C / D13=A。

## 验证

- `tests/unit_tests/extensions_v2/test_host_lifecycle_triggers.py`：3 项通过。
- `tests/unit_tests/extensions_v2/test_host_session_query_adapters.py`：4 项通过。
- `tests/unit_tests/extensions_v2/test_host_session_append_adapter.py`：2 项通过（含公开 `ops.session.append` 与 `ops.session.messages` 路径）。
- `tests/unit_tests/extensions_v2/test_host_session_end_trigger.py`：1 项通过。
- `tests/unit_tests/extensions_v2/test_example_plugins.py`：3 项通过。
- `tests/unit_tests/test_kv_cache_root_session_product_entries.py -k session_delete`：2 项通过；`test_handle_session_delete_initializes_persistent_checkpointer` 通过。
- `tests/unit_tests/extensions_v2/test_server_run_command_adapter.py`：74 passed；依赖当前分支没有的 release Host 模块的 6 个用例已从迁移测试集移除。完整扩展测试集仍受目标 release 测试的未迁移依赖影响。

## 已知遗留

- `session.end` 当前是显式删除语义，不是 Runtime 会话代际结束语义；客户端断开/warm-pool 淘汰不会触发。
- 平台 history 写入入口尚未全部接入 `session.append` 异步桥接；当前只覆盖扩展 Ops 写入。
- 依赖未迁移的目标 Host 模块的 6 个 `server.run_command` 适配用例已从迁移测试集移除。
