# Extensions V2 宿主生命周期与查询/追加桥接

## 元信息

| 项 | 内容 |
| --- | --- |
| 日期 | 2026-12-24 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`、`interface.py`、`jiuwenswarm/server/handlers/session.py`、`jiuwenswarm/server/runtime/commands/adapter_commands.py`、`jiuwenswarm/agents/harness/team/config_loader.py` |
| 状态 | 已实现；定向测试通过 |
| 测试基线 | 新增宿主桥接 10 项通过；`test_server_run_command_adapter.py` 75 passed（依赖未迁移 release Host 模块的 6 个用例已从迁移测试集移除） |
| 关联规约 | [S_02 请求流水线与分发](../specs/S_02_request-pipeline-dispatch.md)、[S_03 运行时 Agent 管理](../specs/S_03_runtime-agent-management.md)；Extensions V2 [S_07 用量查询（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_07_session-usage-ops.md)、[S_08 查询事件（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md)、[S_09 session.start（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_09_session-start.md)、[S_10 session.end（0.2.11 基线）](https://gitcode.com/openJiuwen/jiuwenswarm/blob/9e1a52f60d4db1ed94befba1dec35b1c597b51db/jiuwenswarm/extensions_v2/docs/specs/S_10_session-end.md) |
| 关联 feature | Extensions V2 [F_37](../../../extensions_v2/docs/features/F_37_release-0.2.11-backend-migration.md)、本模块 [F_10](F_10_extensions-server-run-command.md) |
| 实现位置 | 见范围 |
| Refs | 无 |

## 背景

按 D17=A，在当前 AgentServer 模块上补齐 Extension V2 宿主事件入口，不整体迁移 release 的 session/query Host 模块。

## 决策与行为

- `session.start`：`interface_deep` 在运行配置、cwd 和模型绑定后调用 extension manager 的 `SessionStartGate`；以普通主会话实际应用的模型为准。Auto-Harness 不在此处提前触发。
- `context.usage.updated`：`chat.usage_summary` 事件发布时通知本轮用量；包含当前 cwd、项目根和活动模型快照。
- `session.end`：主会话代次在删除成功后或宿主停机时由 extension_runs 认领一次。通知失败和超时只记录日志，不阻断会话删除。
- `session.queries`：兼容层基于当前 `session_history`/`session_metadata` 实现七个查询，并返回 release 约定的查询值。
- `session.append`：兼容层通过 `session.append` 事件链提交扩展备注和 `_session_append` 幂等标记；本轮未改造所有同步平台 history 写入入口。
- `server.run_command`：命令上下文从当前 adapter 的已绑定 workspace 快照、活动模型和规范化 session id 取值，不回退到进程 cwd 或额外模型解析。
- 团队 Ops：`config_loader` 增加 `resolve_team_hide_dm`，使 `ops.team` 只读命名空间能在当前 AgentServer 装配中注册；Team 监控、策略与可靠性使用本进程 Runner 总线。

## 拒绝的方案

- 不在 `cleanup_session_runtime` 上触发 `session.end`：客户端断开、warm-pool 回收也会经过该入口，会产生错误的结束通知。
- 不迁移 release 的 `history_context`、`model_selection_store`、`query_views` 等 Host 模块：与 D14 / D17=A 冲突。
- 不在本次改动中引入 `agent-gateway` 或 WebUI 桥接：D12=C / D13=A。

## 首期验证

- `tests/unit_tests/extensions_v2/test_host_lifecycle_triggers.py`：3 项通过。
- `tests/unit_tests/extensions_v2/test_host_session_query_adapters.py`：4 项通过。
- `tests/unit_tests/extensions_v2/test_host_session_append_adapter.py`：2 项通过（含公开 `ops.session.append` 与 `ops.session.messages` 路径）。
- `tests/unit_tests/extensions_v2/test_host_session_end_trigger.py`：1 项通过。
- `tests/unit_tests/test_kv_cache_root_session_product_entries.py -k session_delete`：2 项通过；`test_handle_session_delete_initializes_persistent_checkpointer` 通过。
- `tests/unit_tests/extensions_v2/test_server_run_command_adapter.py`：75 passed；依赖当前分支没有的 release Host 模块的 6 个用例已从迁移测试集移除。

## 合入后的修复与范围（2026-12-26）

- 常规主会话在实际执行前运行 prompt.context。注册活动代次时保存目录，删除离线存档不发 session.end。正常停机先结束活动代次，再撤销 Runner 两条总线。
- context.usage.updated 在当前请求中取得生效模型与最近的窗口。只读元数据递归转为独立查询结果。Leader 按调用身份匹配私有计数，成员用量不混入。
- session.append 支持扩展备注及已存在的主会话用户文本和 chat.final。跨根目录、子代理、Team、同步后台、增量缓冲和首条尚无元数据的消息保持原写入路径。
- server.run_command 进入执行链后发生 ImportError 时保留原失败。仅处理初始化前的可选依赖，禁止重入原生执行。
- 共享安装范围暂时繁忙时，分别等待 0.5 秒、2 秒，以新总线重试。永久配置错误仍直接停用扩展。未增加恢复 sidecar 的自动启动器。
- 新增测试在 tests/unit_tests/extensions_v2，包含真实事件内嵌查询、并发写入、生命周期和命令错误路径。原先依赖 release 专有 Host 模块的测试仍不计入验证。
