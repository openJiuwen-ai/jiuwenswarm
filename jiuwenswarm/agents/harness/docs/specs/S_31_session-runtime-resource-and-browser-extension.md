# S_31 会话级运行时资源抽象与云浏览器扩展

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_31 / session-runtime-resource-and-browser-extension |
| 关联模块（agent-core 仓） | `openjiuwen/core/foundation/runtime_resource/`（`protocol.py`、`registry.py`）、`openjiuwen/harness/subagents/browser_agent.py`、`openjiuwen/harness/tools/browser_move/playwright_runtime/`（`config.py`、`service_registry.py`、`browser_tools.py`、`service.py`、`runtime.py`、`browser_state_context_processor.py`）、`openjiuwen/harness/tools/browser_move/clients/stdio_client.py` |
| 关联模块（jiuwenswarm 仓） | `jiuwenswarm/resources/config.yaml`、`jiuwenswarm/agents/harness/common/browser_env.py`、`jiuwenswarm/server/runtime/runtime_resource_lifecycle.py`、`jiuwenswarm/server/app_agentserver.py`、`jiuwenswarm/server/handlers/session.py`、`jiuwenswarm/server/handlers/team.py`、`jiuwenswarm/agents/harness/team/team_manager.py`、`jiuwenswarm/server/runtime/agent_adapter/`（`interface.py`、`interface_deep.py`、`interface_code.py`、`deep/adapter_statics.py`）、`jiuwenswarm/agents/swarm/providers/code_subagents.py`、`jiuwenswarm/extensions/loader.py`、`jiuwenswarm/extensions/agentarts_browser/` |
| 最近一次修订日期 | 2026-12-17 |
| 关联 feature | `jiuwenswarm/server/docs/features/F_10_session-runtime-resource-lifecycle.md` |

## 范围 / 边界

本规约定义跨仓**会话级外部运行时资源协议**及基于该协议的**云浏览器扩展**契约：

- `agent-core` 通用资源租约抽象（`RuntimeResourceScope`、`RuntimeResourceLease`、`SessionRuntimeResourceProvider`、`RuntimeResourceNoticeEmitter`、`SessionRuntimeResourceRegistry`）
- `browser_move` 对外部 Provider 的租约接入、单次任务私有 `McpServerConfig` 与双隔离标识、真页面就绪校验、过期重建三方确认，以及云端写操作防重发策略（`read_only_once`）
- `jiuwenswarm` 宿主侧配置开关（`browser.resource_provider`）、多租户同源归属前缀推导、AgentServer 四类生命周期挂点与 `chat.system_notice` 宿主通知实现
- `jiuwenswarm/extensions/agentarts_browser/` 独立插件的注册/启用分离、配置优先级、受控临时 `--config` 凭据通道与 TLS 隔离边界

不管：

- 子代理通用创建汇聚点与分发通道细节 → [[S_11]] / [[S_12]] / [[S_14]]
- 本地驱动（`managed`/`remote`/`extension`）原有进程启动与热重载契约（关闭 `browser.resource_provider` 时保持不变）
- 二期规划能力（LiveView、人工接管交互、OBS Profile、文件桥接、跨节点分布式归属存储、FaaS 专属停服钩子）

## 不变量

- **N1（三层单向解耦与零厂商污染）**：`openjiuwen/core/foundation/runtime_resource/` 仅依赖 Python 标准库；`agent-core` 全仓及 `jiuwenswarm` 非插件基座不得出现云厂商标识（如 `agentarts`/`huaweicloud`）、新增厂商 CDP 字段或 `agent-core -> jiuwenswarm` 反向依赖。
- **N2（注册 ≠ 启用，故障 fail-closed）**：插件加载阶段仅注册 Provider 名称，禁止发起网络请求、校验配置或创建临时目录；仅当 `BROWSER_RESOURCE_PROVIDER` 或 `config.yaml` 的 `browser.resource_provider` 非空时启动对应 Provider。一旦启用，遇到未注册、凭据失效、配额满、人工接管或云端故障均直接 fail-closed 报错，严禁静默回退本机 Chrome。
- **N3（显式归属与多租户同源）**：`owner_scope` 与 `slot_key` 统一由宿主 `resolve_tenant_scope_namespace()` 推导（单租户为 `""`，企业多租户为 `tenant:{sha256(norm_root)[:16]}:ws:{workspace_key}`，缺 `tenant_root` fail-closed）；Team 按成员 `slot_key = {owner_scope}::{member_name}` 隔离，无名 `teammate` fail-closed；宿主已显式构造的 `owner_scope` 不得被通用会话上下文覆盖。
- **N4（单轮私有配置与双标识隔离）**：外部 Provider 模式下每轮任务从模板深拷贝私有 `McpServerConfig`，并通过 `derive_scoped_mcp_ids(slot_key, revision)` 同时隔离 `server_id` 与 `server_name`（注册时 `keyed=True`）；租约身份仅记录脱敏 `provider:{name}`，绝不落盘鉴权头或端点。
- **N5（真页面校验与三方确认防漏提示）**：仅 MCP 初始化成功不足以确认交付；须经真实页面检查（`call_tool_with_meta` 保留原始 `isError`、非空真实 tabs 且页面状态可读）并在存在 `recreated_notice` 时经 `RuntimeResourceNoticeEmitter.emit_notice` 同步落盘确认后，方可调用 `mark_ready(slot_key, use_id)` 清除该 `notice_id`；`finish_use` 仅归还使用权与删临时文件，不解绑、不回池、不清待提示。
- **N6（同槽位 FIFO 排队与 `use_id` 真 CAS）**：同槽位并发任务严格按显式 FIFO 队列串行，等待取消或准备异常均须清理状态并传递唤醒下一位；`mark_ready` 与 `finish_use` 必须按 `use_id` 校验 CAS，迟到/重复旧回调不得干扰新任务。
- **N7（云端写操作防静默重发与本地零回归）**：仅当外部租约私有 `McpServerConfig` 设置 `_browser_retry_policy = "read_only_once"` 时启用只读限重（只读工具及 `browser_tabs(action="list")` 允许超时重试 1 次；点击、填表、脚本及 `browser_tabs` 非 `list` 或缺省 `action` 严禁静默重发）。未设置该策略的本地客户端保持原行为，同进程混合客户端互不串扰。
- **N8（断连不杀云端，显式删除三步回收）**：客户端断连与 adapter 回收仅调用 `close_local_runtime_resources_for_session()` 关闭本地残留 MCP，严禁调用 `release_owner_scope_all`；显式删除普通/Team 会话调用 `release_runtime_resources_for_session()` 执行「标 `closing` 并失败等待者 → 关本地 MCP 并限时排空 → 并发停云端（覆盖已退出 Team 成员与迟到创建）」。
- **N9（凭据全链路零明文与 `os.environ` 零污染）**：云端凭据仅通过受控临时 `--config` JSON 文件（POSIX `0700`/`0600`、Windows 私有 SID ACL，写前校验失败即 fail-closed）按 `use_id` 传递，并在正常/失败/取消/停服全路径删除；TLS 证书/校验覆盖仅注入当轮 MCP 子进程私有 `Lease.env`（`NODE_EXTRA_CA_CERTS` 优先于 `NODE_TLS_REJECT_UNAUTHORIZED="0"`），严禁修改主进程 `os.environ`。
- **N10（Python 侧零 CDP 探活与 `960s` 冷却）**：`agentarts_browser` 仅通过 REST（`sessions-start`/`sessions-get`/`sessions-stop`）管理云会话，严禁从 Python 提前连接或探活 CDP WebSocket；创建请求超时/取消导致云端结果未知时转入 `unknown_inflight` 占额冷却 `960s`，且仅空白预热池适用 `780s` 提前换新阈值。

## 接口契约

- **`agent-core` 抽象层**（`openjiuwen/core/foundation/runtime_resource/`）：
  - `RuntimeResourceScope(owner_scope, slot_key)`、`RuntimeResourceLease`（frozen + 脱敏 `__repr__`）
  - 异常：`RuntimeResourceError`、`RuntimeResourceProviderNotFoundError`、`RuntimeResourceNonRetryableError`
  - `SessionRuntimeResourceProvider`：`start`、`acquire`、`mark_ready`、`finish_use`、`invalidate`、`release_owner_scope`、`shutdown`
  - `RuntimeResourceNoticeEmitter`：`emit_notice(owner_scope, slot_key, notice_id, message) -> bool`
  - `SessionRuntimeResourceRegistry`：`register`、`unregister`、`get`、`require`、`list_names`、`register_notice_emitter`、`get_notice_emitter`、`release_owner_scope_all`、`shutdown_all`、`clear`
- **`BrowserInstanceConfig`**（`openjiuwen/harness/tools/browser_move/playwright_runtime/config.py`）：新增 3 个通用字段 `resource_provider: str = ""`、`scope_namespace: str = ""`、`owner_scope: str = ""`。
- **`jiuwenswarm` 宿主协调入口**（`jiuwenswarm/server/runtime/runtime_resource_lifecycle.py`）：
  - `resolve_tenant_scope_namespace`、`build_session_resource_owner_scope`、`build_configured_browser_instance`
  - `start_configured_runtime_resources`、`close_local_runtime_resources_for_session`、`release_runtime_resources_for_session`、`shutdown_runtime_resources`
- **`agentarts_browser` 插件对外配置**：
  - 优先级：`AGENTARTS_BROWSER_*` > `browser.agentarts.*` > `extensions.agentarts.*` > 默认值
  - 3 必填：`endpoint`、`browser_name`、`api_key`；4 可选：`prewarm_count=0`、`max_sessions=-1`、`verify_ssl=True`、`ssl_cert=""`（另留联调安全阀 `AGENTARTS_BROWSER_AUTH_HEADER_PREFIX`，默认 `"Bearer "`）。

## 数据结构

- **宿主侧**：`_STARTED_PROVIDERS`（进程级启动幂等集合）、`_HostRuntimeResourceNoticeEmitter._emitted_notices`（按 `owner_scope` 维护已确认 `notice_id` 去重集，删会话/停服清理）。
- **插件侧**（`InMemorySessionStore`）：`bindings`、`prewarm_pool`、`inflight_creating`、`unknown_inflight`（`960s` 冷却）、`pending_reclaim`、`pending_notices`、`slot_revisions`、`owner_to_slots`、`closing_owners`、`use_temp_files`。

## 执行路径 / 装配关系

1. **启动**：`app_agentserver.py` 完成 `ExtensionManager.load_all_extensions()` 后单次调用 `start_configured_runtime_resources()`（`10.0s` 硬预算，超时或失败不阻塞启动，绝不挂 `AGENT_SERVER_STARTED` 事件，不在 Gateway 预热）。
2. **装配**：`browser_env.sync_browser_runtime_environment()` 见外部 Provider 非空时跳过本地驱动 `os.environ` 写操作；Deep（`interface_deep.py`）、Code（`interface_code.py`，保留 `factory_kwargs["settings"]`）与 Team（`code_subagents.py`）通过 `build_configured_browser_instance()` 装配 `BrowserInstanceConfig`，并经 [[S_11]] `create_subagent(..., parent_session_id=...)` 透传父会话身份。
3. **单轮任务**：`BrowserService.ensure_started()` → `acquire` → 深拷贝私有 `McpServerConfig` 并注入 `Lease.extra_args`/`Lease.env` 与 `read_only_once` → 建连并执行真页面就绪校验 → 若有过期重建提示则调宿主 `emit_notice` 同步落盘确认 → `mark_ready` → 执行结束 `finally` 关闭本轮 MCP 并 `finish_use` 删临时文件。
4. **断连 / 删除 / 停服**：断连走 `close_local_runtime_resources_for_session()`；显式删除普通会话（`handlers/session.py`）与 Team 会话（`team_manager.py`、`handlers/team.py`）走 `release_runtime_resources_for_session()`（`10.0s` 硬预算，超时不阻塞后续 `Runner.release`）；进程停服（`app_agentserver.py`）走 `shutdown_runtime_resources()`（`10.0s` 硬预算）。

## 边界 case 清单

- 仅 MCP 握手成功但 `browser_tabs` 返回 `isError=True` 或空 tabs → 拒绝 `mark_ready`；未交付实例至多受控换新 1 次（不产生虚假过期提示），已交付实例且云端仍存活时保留绑定不 `invalidate`。
- `sessions-get` 404 仅当明确会话不存在（`AgentArts.04020004` 或明确 session missing）判为过期；网关/路径 404 按瞬时错误处理，不误解绑。
- `ExtensionLoader._import_module` 必须传 `submodule_search_locations=[root_str]`，确保外置/内置相对导入插件在 Python 3.12+ 下无 `ImportWarning`。
- 强杀遗留临时目录：重启孤儿清扫仅删除具备合法 `.owner` 且 OS 明确证实进程已退出的 `p-*` 目录，其余一律保守跳过。

## 修改检查单

- [ ] 改动 `runtime_resource` 协议或 `BrowserInstanceConfig` → 检查是否引入任何厂商字段或破坏本地 `managed`/`remote`/`extension` 默认路径？
- [ ] 改动 `BrowserService` / `BrowserAgentRuntime` 外部路径 → 检查异常与取消路径是否仍保证 `finally` 关本地 MCP、`finish_use` 归还控制权，且未交付前绝不提前 `mark_ready`？
- [ ] 改动 `BrowserMoveStdioClient` 重试逻辑 → 检查云端写操作与 `browser_tabs` 非 `list` 是否严格最多发送 1 次，且与本地客户端互不影响？
- [ ] 改动 `interface_deep.py` / `interface_code.py` / `code_subagents.py` / `handlers/session.py` / `team_manager.py` → 检查多租户 `owner_scope` 是否仍同源一致，断连与删除边界是否未被混用？
- [ ] 改动 `agentarts_browser/` → 检查是否仍全相对导入、零 `os.environ` 写入、零 Python 侧 CDP 连接、凭据零明文泄漏？

## 与其它 spec 的关系

- 上游：[[S_11]]（`DeepAgent.create_subagent` `parent_session_id` 透传与汇聚点）
- 相邻：`jiuwenswarm/server/docs/features/F_10_session-runtime-resource-lifecycle.md`（M3/M4 决策与拒绝方案归档）
