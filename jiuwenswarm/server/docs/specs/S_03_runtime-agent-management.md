# Runtime Agent 管理

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_03 / runtime-agent-management |
| 关联模块 | jiuwenswarm/server/runtime/{agent_manager.py, tenant_agent_pool.py, agent_warm_pool.py, agent_adapter/, a2ui/, debug_trace/, session/, skill/, workspace/, agent_config_service.py, prewarm.py, proactive_adapter.py, team_binding_store.py, team_entity_store.py, team_snapshot_refresh.py} |
| 最近一次修订日期 | 2026-12-29 |
| 关联 feature | F_08_checkpointer-jsonl-backend.md、[F_11 默认会话的首轮准备](../features/F_11_chat-startup.md)、[F_13 AgentArts Memory 会话状态外置](../features/F_13_agentarts-memory-checkpointer.md) |

## 范围 / 边界

默认 OfficeClaw 流式对话可在请求前钩子期间只读检查路径。钩子通过且租户、存储配置仍匹配后，
才重新解析迁移来源、迁移和预读 JSONL。团队请求跳过提前建连与预读，缺省模式按租户会话记录核对。
普通预取失败时记录告警，交由适配器按原流程校验、迁移和恢复。已确认的迁移异常必须阻止分发。
请求取消、前置钩子拒绝、正式恢复失败仍向调用方传播。
临时会话和交互任务使用适配器绑定的检查点。会话适配器输出终帧前关闭未移交的 MCP 预取连接。
若 JSONL 实例启用后才检测到旧 SQLite 库，且迁移策略未关闭，共享实例和会话适配器均拒绝复用
该根目录，待重启后执行迁移。缓存命中只检查已发现的冲突，不重复探测磁盘。

### 本规约管什么

- AgentManager（单租户）与 TenantAgentPool（企业多租户）两种形态的边界：默认 AgentServer 进程内只构造裸 AgentManager（workspace_key="default"）；企业版 `TenantAgentPool.get_instance()` 按 TenantContext → per-tenant AgentManager 池。
- AgentWarmPool：按 `WarmKey(channel, project, work_mode)` 维度缓存已创建的 agent 实例；`sync()` 按期望 key 集合重建；排除 `acp` / `a2a` 通道。
- prewarm.py 启动预热：`warmup_import_and_checkpointer()`（阶段 0/0.5/1/2，阶段 0.5 在后台预热 tiktoken 词表）与 `warmup_deep_agent_query()`（阶段 3，独立 fire-and-forget，mock_model 默认 True）。
- agent_adapter 三路：`interface_deep`（默认原生 DeepAgent）/ `interface_code` / `interface_flash`；`AgentWebSocketServer._resolve_adapter` 按 req_method / channel 选。
- A2UI 协议（Agentic UI）：runtime/a2ui/protocol.py 定义 + runtime/stream.py + runtime/formatter.py + runtime/response_finalization.py + runtime/finalizer.py。
- debug_trace：/debug 模式调试追踪（stream_logger + directives + subagent_capture + task_tool_patch）。
- session/ 域：session_manager（任务队列 + 优先级 + 一次性 session 判定）+ session_history + session_metadata + project_store + git_diff_watcher + kv_cache_affinity + permission_interrupt_cancel / permission_response_ledger + work_mode。
- skill/ 域：skill_manager + source_registry + artifact_security + enterprise_state_lock + skilldev 自演进流水线（init → plan → generate → desc_optimize → test_design → test_run → evaluate → improve → package → validate）。
- workspace/ 域：fs_quota_guard + policy_reload + usage_reconciler。
- AgentWebSocketServer 在企业版冷加载期间调用的 `reload_task_memory_config_from_gateway_db` / `reload_memory_config_from_gateway_db` / `reload_logging_levels` / `reload_audit_log_config_from_db` / `reload_permissions_from_gateway_db` / `reload_quota_policies_from_gateway_db` 序列。

### 本规约**不**管什么

| 子主题 | 归属 spec |
|---|---|
| HANDLERS 注册表 / 默认路径 fallback / Sink 契约 | [[S_02]] request-pipeline-dispatch |
| sandbox auto-start 条件链、JiuwenBoxRunner | [[S_04]] sandbox-lifecycle |
| im_connector Plugin、im_hosting 托管 | [[S_05]] im-channel-integration |

## 不变量

- PermissionManager 的 Agent 基线 key 不承载会话 overlay。请求准备阶段发布独立会话
  完整配置；Skill 激活/撤销的存储写入完成后发布/移除派生 key，工具读侧只选择 key。
  未发布的会话或 Skill key 必须失败，禁止回退 default 或补登记空配置。取消/工具异常
  也必须恢复出站 ContextVar。会话删除和 Agent 释放时移除所拥有的派生配置。
  个人版和企业版均按 Agent 实例显式拥有独立注册 key；原租户业务 key 保留为路由维度，
  不同实例不能覆盖/删除对方配置。SDK 不传 key 时的 default 语义不变。
  权限 before_tool_call 的配置/路由/存储异常必须在回调边界转成无 cause 的 AbortError；
  AsyncCallbackFramework 会吞掉普通异常，故 KeyError 本身不构成执行拒绝。已有 HITL
  AbortError 继续按原协议传播；scene hook 异常同样中止，不能忽略 owner 限制后继续。
  请求和后台子 Agent 使用引用计数保留会话 key，最后一个使用者在 finally 中释放；
  仅空闲会话可按全局上限/LRU 回收。在途 key 不参与容量淘汰；发布失败中止请求，不能
  记日志后使用旧策略。会话结束仅回收编译配置，overlay/Grant 在下次请求写入阶段重建。
  同一会话在释放后再次发布使用新代次，旧 key/旧释放回调不能影响新一轮；遗漏 uninit
  的实例在垃圾回收时只清理自身拥有的 key。发布发生在 pending reload 后，绑定当前实例。
  企业版持久化从审批上下文绑定会话，使用所属实例基线合成并定向刷新会话 key；
  缺会话时返回失败并记录日志，禁止回退为覆盖租户基线或 default。

1. **AgentWarmPool 排除 acp/a2a**：WarmKey.channel ∈ {acp, a2a} 的请求不走预热池，每次按需创建（外部 agent control plane 自身管理生命周期）。
2. **prewarm 阶段 3 独立 fire-and-forget**：阶段 3（临时 DeepAgent + query mock 默认 True）不被阶段 1/2 的兜底 await 阻塞，避免首请求被 LLM 真实调用阻塞。
3. **TenantAgentPool 仅企业版启用**：非 enterprise 进程内 `AgentWebSocketServer._agent_manager` 是裸 AgentManager，workspace_key="default"；tenant_pool 属性为 None。
4. **agent_adapter 三路正交**：interface_deep（默认）/ interface_code（编码模式）/ interface_flash（轻量）；`_resolve_adapter` 按 req_method / channel / 配置选，**新增接口必须确认归哪一路**，不要让三路重叠。
5. **A2UI / A2A / ACP 三条出站通道正交**：A2UI（面向 UI 的结构化 agent 输出）、A2A（agent-to-agent 协议）、ACP（外部 agent control plane）互不替代。
6. **debug_trace 只在 /debug 模式生效**：非 debug 或 include_subagent_flow=False 时走原始 invoke，零回归。
7. **session/ 只管会话生命周期**：不碰 agent 装配（归 agent_manager）、不碰 sandbox 启动（归 AgentWebSocketServer.start()）、不碰 IM 托管（归 im/）。跨域调用必须显式过门面。
8. **skilldev 流水线 11 阶段顺序固定**：init → plan → generate → desc_optimize → test_design → test_run → evaluate → improve → package → validate。pipeline.py 是编排真源，不要在 service.py 里硬改顺序。
9. **AgentManager 单进程单默认实例**：非 enterprise 进程内至多一个裸 AgentManager（由 AgentWebSocketServer 构造），不要在其他模块私自 AgentManager()。
10. **企业版冷加载 best-effort**：每个 `reload_*_from_gateway_db` 调用失败只记 warning，不阻断 AgentServer 启动——用户配置 PVC 缺表或缺字段不应让进程起不来。
11. **code.normal/plan 首建与重载共享工具懒加载策略**：首次创建的 None/空白 sub_mode 默认 normal；后续 `create_instance(sub_mode=None)` 沿用保存的 profile，并把有效 sub_mode 传入 rail 装配及后续 session 子 adapter，显式 normal/空白可切回 normal。首建按入参规范化后的 sub_mode 排队并显式传给 builder，配置热重载未传该参数时使用 `_session_instance_sub_mode`；仅 normal/plan 装配 `ProgressiveToolRail`。code.team 对齐普通 team，首建和完整/部分重载均不新增该 rail；历史误挂实例在 configure 成功后注销。单 agent 复用 `react.tool_lazy_load` 的开关、模型白名单及请求级 MCP allowlist，配置缺省重载保持既有 rail；编码记忆、LSP、模式切换与计划审批工具保持 eager，最终可见性仍受模式、技能门控及 `disabled_tools` 约束。一次 code 挂载仅记录一条带 `[JiuwenSwarmCodeAdapter]` 和规范化 sub_mode 的适配器日志。普通 agent/team 的装配、日志及重载策略不因此改变。
12. **Flash 身份文件与内置记忆**：请求准备须保留并装配当前工作区的身份上下文，同时遵守禁用工具与渐进式工具可见范围；不同工作区不能共享身份内容。上下文组件读取禁用工具配置异常时记录警告并回退为空列表，与普通 agent 对齐，不改变实际工具禁用组件的校验。开启内置记忆时，完整 embedding 配置照常使用；配置缺失时不得因此丢失整个记忆工具，按 SDK 的无 embedding 接口进入关键词检索路径。当前 SDK 的索引重开仍有已知缺陷，不能据此认定该检索跨重开可用。
13. **Checkpointer 后端可配置与多租户目录隔离**：进程级共享入口（`checkpoint_db.ensure_persistent_checkpointer`）与租户/工作区级入口（`interface_deep.JiuWenSwarmDeepAdapter.set_checkpoint`）统一调用 `checkpoint_db.get_configured_checkpoint_type` / `build_checkpointer_conf` / `attach_enterprise_db_client_if_needed` / `create_or_reuse_checkpointer`，禁止再硬编码 `PersistenceCheckpointerProvider` 或 `type="persistence"`。后端大类优先级固定为 `CHECKPOINT_TYPE` > `config.yaml:checkpointer.type` > `"persistence"`，入口仅接受受支持类型白名单（`persistence` / `jsonl` / `in_memory` / `agentarts-memory`），非法类型与非法配置参数（`ValueError`）直接 fail-fast 向上抛出、不回退到共享 checkpointer；`CHECKPOINT_DB_TYPE` 与之正交，仅在 `type=="persistence"` 内部生效，对其他后端不生效。`agentarts-memory` 是会话状态的唯一持久层，`set_checkpoint` 初始化失败时须将异常向上传播，禁止回退到进程级共享默认 checkpointer。`type=="jsonl"` 装配侧严禁主动注入 `db_type` / `db_path` / `db_client`，`checkpointer.conf` 其余键原样透传，由 `JsonlCheckpointerOptions.from_conf()` 按 6 键白名单（`root` / `max_segment_bytes` / `max_segment_events` / `fsync` / `max_open_handles` / `idle_timeout_seconds`）做严格校验并对未知键 fail-fast 抛 `ValueError`；未设覆盖根路径时直接落入调用入口的 `.checkpoint` 目录，严禁二次拼接 `.checkpoint`；配置全局 `CHECKPOINT_JSONL_ROOT`（或 `checkpointer.conf.root`）时，共享入口落 `<root>`，存在独立工作区的多租户入口自动追加 `<service_id>/<agent_id>` 子目录。针对 `type=="jsonl"`，`create_or_reuse_checkpointer` 在当前进程内按规范化目录 `root.resolve()` 复用唯一 `JsonlCheckpointer` 实例（按 `root` 做 single-flight 并发去重，复用命中但非 `root` 参数不一致时记 warning），避免共享入口与 Adapter 入口同指一目录时触发 `SessionLockConflictError`；不同目录的多租户入口仍保持独立实例且不覆盖进程全局默认。`config.yaml` 模板须保留 `checkpointer: { type: persistence, conf: {}, migration: {} }`，防止启动清理删除用户覆盖配置。

14. **SQLite 到 JSONL 的启动恢复**：旧库按共享或租户原有的 persistence 基础目录解析为 `checkpoint.db`，并独立解析生效的 JSONL 根目录。共享入口与租户入口都须等待该目标根目录的迁移检查完成后再发布 checkpointer。配置优先级为 `CHECKPOINT_MIGRATION_MODE` > `checkpointer.migration.mode` > `startup`。`off` 关闭导入，`verify` 检查并生成报告，`startup` 校验后发布可迁移的会话。根锁等待由 `CHECKPOINT_MIGRATION_LOCK_TIMEOUT_SECONDS` > `checkpointer.migration.lock_timeout_seconds` > 30 秒控制。超时与整库迁移错误使对应 checkpointer 未就绪，租户不转用共享实例。已有日志以会话为提交单位，按实体补齐旧轮次，保留目标当前状态。会话级冲突保留现有数据并报告。发布凭据、报告、备份和删除墓碑位于目标根目录的 `.migration/` 下。正常关闭先停止请求入口并收尾在途写入，再由自有 SQLite checkpointer 执行 PASSIVE checkpoint 后 dispose。相关故障见 [B_16](../bugfix/B_16_sqlite-to-jsonl-context-recovery.md)。

15. **模型超时**。直接 error 与 controller 的 task_failed.metadata 均经 `build_chat_error_event` 转换。保留原错误字符串，通过 `error_details.error_code` 传递 Core 框架错误码，按 stage 输出 `llm_first_chunk_timeout`、`llm_idle_chunk_timeout` 或 `llm_request_timeout`。error_details 只透传允许的诊断字段。缺少本次调用的上下文占用率时返回 null。详见 B_17 和 harness S_07。

## 接口契约

### chat.error 结构化错误

`server/utils/stream_utils.py:build_chat_error_event(source, message, *, default_code=None)`
是模型异常与通用执行错误的归一化入口。wire 载荷保留 `event_type="chat.error"`、
用户可读的 `error`，存在有效分型时携带字符串 `code`；诊断信息放在受限的
`error_details`，不将整个结构化 payload 转成用户错误文案。

- 结构化字段依次读取 `code`、`error_code`、`finish_reason`，忽略空值和占位字符串；
  兼容 `soft_stop_recovery_exhausted` 及白名单 `error_type`。
- 异常对象沿 `cause` / `__cause__` 防环遍历，读取字符串码、`details.code/error_code`、
  HTTP 413；`MemoryError` 与白名单 guard 类型提供兼容分型。整数框架状态码不改写为字符串。
- `error_details.stage` 为 `first_chunk`、`idle_chunk`、`request` 时，统一使用
  `llm_<stage>_timeout`，允许覆盖通用生产者码，诊断字段仅按构造器白名单透传。
- 没有结构化分型时依次识别图片审核、请求过大、本地内存、空响应、重复输出，最后才用
  `default_code`。通用错误出口使用 `default_internal_error_code(message)`：正文含
  `Error code: 401` 且没有具体分型时不补码，保留下游原有认证分类。
- `extract_chat_error_message` 依次取 `error`、`message`、标量 `output`、默认文案，
  不直接序列化整个字典。unary RPC 的错误仍为 RPC payload，不附加 `event_type`；
  COMMAND_GOAL 未处理及异常出口分别携带 `goal_command_unhandled`、`goal_command_error`。

#### 错误码产生位置与消费边界

下表登记本次补齐的出口及兼容分型；已有具体上游字符串码继续透传。

| 产生位置 | code |
|---|---|
| `interface.py` | `goal_command_unhandled`、`goal_command_error`、`stateless_rpc_error`、`team_plan_approval_invalid`、`turn_stalled`、通用 `internal_error` |
| `interface_deep.py` | `invalid_request`、`mcp_registry_error`、`model_not_configured`、`rsi_harness_selection_failed`、`stale_cron_permission_resume`、`DEEPRESEARCH_CHECKPOINT_UNCERTAIN`、通用 `internal_error` |
| `deep/stream_parse.py`、`utils/stream_utils.py` | `execution_error`、通用 `internal_error`；优先保留上游码及词法细分 |
| `team_helpers.py` | `team_runtime_inactive`、`team_create_failed`、`team_internal_error`、`team_interact_failed`、`team_member_error`；斜杠错误优先 `code/error_code`，否则 `team_slash_command_failed` |
| `skill_turbo/executor.py` | `skill_turbo_plan_code_invalid`、`skill_turbo_plan_code_load_failed`、`skill_turbo_execution_timeout`、`skill_turbo_execution_error`、`skill_turbo_node_error` |
| `handlers/session.py` | `session_history_not_found` |
| `gateway/channel_manager/channel_manager.py` | `cron_delivery_failed` |
| `agents/harness/common/auto_harness/service.py` | `auto_harness_task_running`、`auto_harness_activate_failed`、`auto_harness_interaction_missing`、`auto_harness_interaction_id_missing` |
| harness context-overflow / retry rails | `context_overflow_circuit_break`、`llm_first_chunk_timeout`、`llm_idle_chunk_timeout`、`llm_request_timeout`、`model_repeated_output`、`llm_retry_exhausted` |
| 统一构造器兼容与词法分型 | `image_url_unsafe`、`request_too_large`、`local_memory_exhausted`、`model_empty_response`、`model_repeated_output`；`TurnStalled` → `turn_stalled`、`context_overflow_circuit_break` → 同名码 |

这些字符串是后端传输契约，不表示每个客户端已有专用文案。RelayClaw 的逐码映射在本仓
没有验证证据，状态为待消费方核对；本改动不宣称同步完成下游映射。裸 401 保持既有分类入口。
相关根因与验证见 [B_21](../bugfix/B_21_chat-error-structured-codes.md)。

修改错误出口时，同时核对 dict / typed / response、controller task_failed / answer error、
adapter 顶层异常 / run_failure、unary / streaming，并覆盖具体码优先、裸 401、通用默认码场景。

### AgentManager（简化）

```python
class AgentWebSocketServer:
    def __init__(self, *, user_workspace_dir: str | None = None,
                 workspace_key: str = "default"): ...
    # 按 req_method / channel / config 选 agent_adapter 接口
    def _resolve_adapter(self, ...) -> InterfaceBase: ...
    # 预热池支持
    agent_warm_pool: AgentWarmPool | None
    # SkillManager 单例持有
    skill_manager: SkillManager
```

### AgentWarmPool

```python
@dataclass(frozen=True)
class WarmKey:
    channel: str
    project: str | None
    work_mode: str | None

class AgentWarmPool:
    def sync(self, expected_keys: list[WarmKey]) -> None:
        # 按期望 key 集合重建预热池
        # 排除 channel ∈ {acp, a2a}
```

### prewarm

```python
async def warmup_import_and_checkpointer() -> None: ...   # 阶段 1+2（阻塞 listen 前必须 await）
async def warmup_deep_agent_query(query, channel_id, mode, timeout_s, mock_model=True) -> None: ...
```

### agent_adapter 接口三路

```python
# 基类（jiuwenswarm.server.runtime.agent_adapter.interface）
class AgentAdapterBase:
    async def invoke(self, ctx, request) -> None: ...
    async def invoke_stream(self, ctx, request) -> AsyncIterator: ...

# 三路实现
interface_deep  # 默认原生 DeepAgent（default）
interface_code  # 编码模式
interface_flash # 轻量模式
```

### A2UI 协议

```python
# 核心结构（runtime/a2ui/protocol.py）
class A2UIMessage:
    type: str
    content: Any
    metadata: dict[str, Any] | None

# runtime 层处理链
response_finalization → stream_guard → validator → a2ui 输出
```

A2UI v0.8 终稿校验按消息顺序维护各 surface 的组件定义，包括同一回复的多个协议块。
`Text.usageHint` 的值若与同一 surface 内任意组件 id 相同，终稿进入既有修复流程。
修复时为冲突组件换用唯一 id，并同步更新引用，保留原 `usageHint` 的排版语义。

## 执行路径 / 装配关系

### P1：Agent 装配（默认路径 fallback 里的 _handle_stream / _handle_unary）

```
dispatch_parsed_request → 未命中 HANDLERS
  → _handle_stream(ctx, request) / _handle_unary
    → AgentWebSocketServer._resolve_adapter(req_method, channel, config)
      → interface_deep / interface_code / interface_flash（选一路）
    → adapter.invoke(ctx, request) → openjiuwen Runner.invoke
      → AgentWarmPool 复用（warm_key 存在 → 复用；不存在 → 创建新 agent）
      → 流式 → A2UI runtime 链（response_finalization → stream_guard → validator）
      → debug_trace（/debug 模式下 task_tool_patch 捕获 subagent 流）
      → ctx.sink.send_wire（E2A wire 编码）
```

### P2：AgentWarmPool.sync（预热池同步）

```
AgentWebSocketServer / AgentManager 启动时
  → AgentWarmPool.sync(expected_keys)
     → 计算期望 WarmKey 集合（排除 acp/a2a）
     → 存在且 config 指纹未变 → 复用（只刷新活跃时间）
     → 不存在 → 创建新 agent 实例（AgentManager 底层调）
     → 存在但 config 指纹变 → 销毁旧实例 + 创建新实例
```

### P3：skilldev 自演进流水线

```
SkillDevPipeline.run(context)
  → stages/base.py 统一接口（init / generate / desc_optimize / ...）
  → 11 阶段固定顺序编排
  → 每阶段输入/输出 state_utils.py 统一管理
  → store.py 持久化中间态
  → workspace.py 技能构建工作区
  → 完成 → artifact_security.py 校验 + SourceRegistry 注册
```

### P4：企业版冷加载序列（AgentWebSocketServer 构造后、start 前）

```
TaskMemoryConfig:   reload_task_memory_config_from_gateway_db
MemoryConfig:       reload_memory_config_from_gateway_db
LoggingLevels:      reload_logging_levels
AuditLog:           reload_audit_log_config_from_db(service=SERVICE_AGENTSERVER)
Permissions:        reload_permissions_from_gateway_db
WorkspaceQuota:     reload_quota_policies_from_gateway_db(force=True)
UsageReconciler:    start_usage_reconciler()（启动周期回收）
```

## 修改检查单

- **新增 agent_adapter 接口** → 确认归哪一路（deep/code/flash）→ AgentWebSocketServer._resolve_adapter 里加分支 → 默认路径 fallback 里跑双接口一致性测试。
- **改 code 工具装配或懒加载策略** → 验证首次模型调用已过滤大量 MCP schema、编码工具仍可见、deferred 工具可搜索调用；确认关闭开关、模型白名单、禁用工具及热重载替换行为。
- **改 Flash 身份上下文或内置记忆装配** → 检查首次与连续请求、重载、工作区隔离和工具可见性；分别验证完整及缺失 embedding 配置下的记忆工具行为。
- **改 AgentWarmPool WarmKey 结构** → 同步 sync() 里的重建条件 → 排除 acp/a2a 分支不被意外打破 → 跑预热池一致性测试。
- **改 prewarm 阶段** → 确认阶段 3 仍是独立 fire-and-forget，不被阶段 1/2 兜底 await 阻塞 → mock_model 默认 True 不消耗 token。
- **改 Checkpointer 装配或配置解析** → 确认 `checkpoint_db.ensure_persistent_checkpointer` 与 `interface_deep.set_checkpoint` 共用公共解析/构造与 `create_or_reuse_checkpointer` 入口 → 核对 `CHECKPOINT_TYPE` 与 `CHECKPOINT_DB_TYPE` 正交、不出现 `.checkpoint/.checkpoint` 嵌套、多租户全局根路径追加 `<service_id>/<agent_id>`、`type=="jsonl"` 同进程同目录复用不自撞锁 → 跑 `test_checkpoint_singleton.py`、`test_flash_checkpoint_startup.py`、`test_checkpoint_jsonl_wiring.py` 与 `test_checkpoint_agentarts_wiring.py`，其中 `agentarts-memory` 用例须覆盖初始化失败向上传播。
- **增删 skilldev 阶段** → pipeline.py 编排顺序同步 → service.py 的 stage 实例化清单同步 → 阶段 base.py 接口签名不变。
- **改企业版冷加载顺序** → 每个 reload 调用失败只记 warning → 不阻断 AgentServer 启动（best-effort）→ PVC 缺表场景下进程仍能起来。
- **改 A2UI 协议** → runtime/a2ui/protocol.py 同步 → runtime 三层处理链（response_finalization / stream_guard / validator）同步 → 前端消费方不崩。

## 与其它 spec 的关系

- [[S_02]] 默认路径 fallback（_handle_stream / _handle_unary）是 AgentManager 的调用入口
- [[S_04]] sandbox 由 AgentWebSocketServer.start() 按条件 auto-start，runtime 不碰

### Todo 增量提交边界

DeepResearch 的宿主上下文在直接、定时及延迟工具调用中传递内部 `todo_owner_required`：Flash 为 True，普通/Code 为 False，独立于取得工具是否成功。启动与回写规则见 agents/harness 的 S_06；不增加线上请求字段。

暂停、恢复和既有清单修改复用 SDK 同对象事务，在最新清单上应用原业务意图，不能整表覆盖并发提交。Flash 中断取消复用已装配的 Todo 修改引擎及其会话检查。旧工作保留捕获的 plan_id，冲突不能换绑新计划。历史恢复读取同一权威文件：默认legacy保持原字段、generation/串行展示；成功读取合法空表时发送空数组。显式versioned发送匹配的todo_meta与合法空表。读取失败不发送清空事件。不改变请求取消、HITL状态机或沙箱隔离策略。

历史 Todo 读取取得会话适配器后，成功、提前返回、异常及取消均在 finally 调用既有空闲回收入口。回收沿用 TTL、批次上限、活跃会话、审批、子代理和会话锁保护，不在每次读取后强制销毁当前会话。

`session.create`确认新Flash会话后，在现有元数据登记内部`todo_initialized`标记。SDK调用宿主
`snapshot_guard`：缺失文件先检查初始化依据，首次可能提交前登记已使用；有效
旧文件的只读不写元数据。首次提交记录使用跨进程文件锁和原子发布；异步元数据写入及
绑定回滚保留最新记录。公开会话读取不返回该内部字段。已登记初始化后文件丢失时拒绝
重建；改变沙箱实例或显式 new/rebuild 不能绕过。为保持现有 Relay／外部直接 chat 接入，
用户确认缺少标记时允许首次使用，并在可能提交前登记 True，不要求先调用 session.create。
未知旧会话若此前已丢失 Todo 文件，仍可能被当作首次使用；本轮不承诺这类对象的防误重建。
不新增客户端字段、迁移清单或自动恢复流程。
