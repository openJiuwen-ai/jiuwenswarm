# Release/0.2.11 Extension V2 后端迁移

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 | feature |
| 编号 / slug | `F_37 / release-0.2.11-backend-migration` |
| 所属模块 | `jiuwenswarm/extensions_v2/`、`jiuwenswarm/server/`、agent-core `core/single_agent`、`harness`、`agent_teams` |
| 设计依据 | 目标 `origin/releases/0.2.11` @ `9e1a52f6`；已确认决策 D16=C、D17=A、D18=A、D19=A |
| 关联 feature | [F_30 server.run_command](F_30_server-run-command.md)、[server F_10](../../../server/docs/features/F_10_extensions-server-run-command.md)、[server F_11](../../../server/docs/features/F_11_extension-v2-host-lifecycle-bridges.md) |
| 最近修订 | 2026-12-26 |
| 状态 | 分期回移，范围与依赖见下节 |

## 合入后范围（2026-12-26）

首期 D17、D19 反映当时分期。以下更新以 AgentServer、Team、Harness 为边界，排除 WebUI 与 Gateway。两仓须配套部署，合入 Core 后再更新 Swarm 的锁文件。

| 路径 | 可观察行为 |
|---|---|
| 会话 | 普通主会话绑定实际模型，按包激活实例执行 start。记录本进程运行，删除成功与正常停机各按代次认领。 |
| 历史 | 扩展备注和有订阅的主会话文本共用历史提交器。过滤记录、异根、Team 和子代理保持原路。 |
| 提示词与工具 | 请求准备应用 prompt.context。DeepAgent 绑定会话与成员，驱动 turn、prompt.compose、分区与指定启动注册。附件缓存感知订阅变更。 |
| Team | 监控事件桥随团队生命周期装卸。成员策略和检测器构建可查询各自的受限上下文。Leader 用量按调用配对。 |
| 管理 | 检查单包激活报告与实际效果。临时争用有限重试，停机撤销两条总线。 |

配套 Core 变更为已声明的插件成员增加 MemberRuntime 交接。宿主为已授权的投递提供 route_session_message。dev-stable 尚缺基线 SessionMessageService、持久邮箱与消费 Worker，不能把事件适配视为已上线跨会话发送。附件缓存只作用于实时模型窗口。未接入 release 的附件历史回放、历史管理 RPC、跨进程自动装配或自动启动恢复 sidecar。

## 首期目标与范围

按 D16=C 保持本地 `openjiuwen 0.1.16`，将 Extension V2 的主链路事件、查询、追加和 C2 子集从目标 release 回移到当前宿主，并保持插件可见的事件、Ops 和结果形状不变。

本轮范围：

- D17=A：`session.start`、`session.end`、`context.usage.updated`、`server.run_command`、`session.queries`、`session.append`。
- D19=A：`tool.check`、`prompt.attachment`、`agent.spawn`、`ops.team` 只读；沿用的 `tool.call` 不变。
- D12=C / D13=A：不引入 agent-gateway，不迁移 WebUI 扩展支持（后端运行时、前端及管理界面）。
- 明确不迁移：`session.attach/detach`、`session.send/receive`、`prompt.context`、`session.files`、`prompt.compose/section`、`turn.*`、`agent.register`，以及团队事件/团队策略与可靠性事件。

## 首期实现

### Agent-core 回移

- `tool.check`：`AbilityManager` 在宿主工具 rail 前触发准入事件；`PermissionInterruptRail` 提供事件 CORE 所需的 `execute_tool_check`。ask/resume 适配当前 0.1.16 的 `ctx.extra` 中断输入，不改变公开事件字段。
- `prompt.attachment`：本地 final-window 投影在渲染附件前触发事件；以附件语义签名缓存同一次变化的改写结果，避免每个模型调用重复触发。事件输入/输出契约不变。
- `agent.spawn`：`subagent_spawn` 复用公开 `agent.spawn` 事件链；本地 `create_options`、调用方身份和状态通知会话通过私有 trigger context 透传，不扩大公开输入。
- `ops.team`：新增 `openjiuwen/agent_teams/extensions` 只读资源和 `ops_build_handlers/team.py`；提供 `info`、`members`、`member`、`tasks`、`task`、`task_dependencies`、`messages`、`message`、`list`。补齐本地团队数据库的团队列表、成员计数、动态表存在性检查，以及 `MemberInfo.cli_agent`、`MessageInfo.meta`。
- 团队事件/策略/可靠性事件未回移，`policy_context`、`reliability_context` 不暴露；`ops.team` 的 `hide_dm` 可见性从当前团队配置读取。

### AgentServer 宿主事件

- `session.start`：`interface_deep` 在受信任的运行配置、工作目录和模型绑定后调用 extension manager 的 `SessionStartGate`；三个 chat.send 路径统一进入该入口，并在缺少绝对 cwd 或装配未就绪时安全跳过。
- `context.usage.updated`：`chat.usage_summary` 生成后发布本轮用量通知，携带 cwd、项目根、运行模型和宿主观测计数；通知失败不影响响应。
- `session.end`：仅在显式 `session.delete` 且不是 team 会话时发布，上下文带 session id 与项目根；通知使用 1.5 秒上界并吞掉扩展失败，不阻塞会话清理。
- `session.queries`：兼容层实现 cwd/root/model/repo/messages/turns/usage 七个查询；消息、轮次和用量从当前 history/metadata 读取；不回读或改写历史。
- `session.append`：兼容层实现扩展备注的准备、事件链与确定性提交；支持旧式 `{id, role, content}` 与结构化 `{id, message}`，使用 `_session_append` 做幂等/冲突判别，提交行保留 transcript 视图。
- `server.run_command`：命令上下文读取当前会话已绑定的 workspace snapshot、活动模型和规范化 session id；不回退到进程 cwd 或额外模型解析。

## 首期与 release 的差异

- `session.end` 的宿主触发点是显式 `session.delete`，不是目标 release 的 Runtime 会话代际结束；客户端断开、warm-pool 淘汰或普通页切换不会触发。
- `session.append` 已接通扩展入口（`ops.session.append`）；当前 0.1.16 的同步平台 history 写入入口没有全部改造成异步 `try_append_platform_history` 桥接。
- `session.queries` 由当前 host history/metadata 投影，目标 release 的 `history_message`、`history_context`、`model_selection_store` 等 Host 模块未整体迁移；依赖这些模块的 release 测试未纳入本迁移测试集。
- `prompt.attachment` 在本地 final-window 投影触发，并以缓存近似 release 的“附件变化时触发”；不移植目标 0.1.23 的持久化附件历史同步。
- `ops.team` 缺少依赖团队事件的 `policy_context`、`reliability_context`；团队事件类型与构建事件不在本轮范围。

## 首期取舍

- 不为 C2/团队/宿主事件升级到目标 `openjiuwen 0.1.23`：违反 D16=C。
- 不把目标 release 的 AgentServer session/history Host 模块整体复制进来：违反 D14 / D17=A 的当前模块约束。
- 不在 `cleanup_session_runtime` 上触发 `session.end`：该入口同时服务于客户端断开和 warm-pool 回收，会违反目标事件“临时断连不触发”的语义。
- 不将团队扩展事件一并启用：D19=A 只保留 `ops.team` 只读查询。

## 首期验证

**验证依赖与复现（2026-12-24 更新）**

- agent-core 代码依赖已进入 `dev-stable` @ `1f5cbe089a`，包含迁移 PR #4702、#4726、#4727、#4728、#4729 及文档 #4733、#4734；测试 PR #4730、#4731、#4732 仍开放。`openjiuwen.core.events` 与 `openjiuwen.core.extension` 在该目标上已可用。
- jiuwenswarm 侧依赖按 #13136 → #13138 → #13150 → #13139 → #13174 顺序合入；本 PR 的宿主桥接验证依赖 #13136–#13150 提供的模块与事件定义。
- 复现命令：在依赖齐备的合并分支上执行 `pytest tests/unit_tests/extensions_v2 -q`。在 agent-core 配套 PR 或前置 jiuwenswarm PR 尚未合入时，该目录会因缺少 `openjiuwen.core.events`、`extensions_v2.assembly` 等模块在收集阶段失败，不能直接在 dev-stable 裸基线上复现本节结果。

- Agent-core 定向回归（38 passed）：新 C2/团队测试，加 `test_tool_check_events`、`test_prompt_attachment_event`、`test_prompt_attachment_manager`、`test_agent_spawn_event`、`test_subagent_spawn_create_options`、`test_subagent_type_aliases`。
- jiuwenswarm 宿主桥接回归（10 passed）：`test_host_lifecycle_triggers`、`test_host_session_query_adapters`、`test_host_session_append_adapter`、`test_host_session_end_trigger`。
- `test_server_run_command_adapter.py`：75 passed；依赖当前分支没有的 release Host 模块（`history_context`、`RuntimeWorkspacePaths`、`model_selection_store` 等）的 6 个用例已从本迁移测试集移除。
- `test_kv_cache_root_session_product_entries.py -k session_delete`：2 个 team 删除用例通过；`test_handle_session_delete_initializes_persistent_checkpointer` 通过。
- 团队 Ops 装配脚本：`_register_team_ops(ExtensionEventBus())` 成功，日志输出 `team ops visibility: hide_dm=False`。团队事件仍按 D19=A 不注册。
- 完整 `tests/unit_tests/extensions_v2` 的最终结果以依赖齐备后的运行结果为准；在配套 agent-core 与前置宿主 PR 未合入时，该目录存在收集期 ImportError，本轮未将其冒充为通过。
- 按要求不进行 WebUI/前端 E2E；D13=A 下前端与验收界面不在范围。

## 未完成与后续

- 若后续要求 `session.end` 对齐 Runtime 代际语义，需要引入当前版本不存在的 Runtime run-end/委托协议。
- 若要求平台 history 写入也触发 `session.append`，需要把当前同步写入口批量改为异步桥接；本轮未做。
- 若要求完整 release Host 测试集通过，需要重新评估是否迁移 `query_views`、`session_history_ops`、`history_context`、`model_selection_store` 等模块；该方向与 D14/D17=A 冲突。
