# S_29 企业版会话授权模式与 cron 无人值守派生

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_29 / session-authorization-mode |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/permissions/config_loader.py`（模式存储、持久化、overlay 投影）、`jiuwenswarm/agents/harness/common/rails/permissions/permission_runtime.py`（full_access / cron 共用 ASK 分类与审计）、`jiuwenswarm/agents/harness/common/rails/permissions/permissions_config_rpc.py`（`permissions.session.authorization_mode.get/set`）、`jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py`（full_access / cron 宿主确认回调）、`jiuwenswarm/agents/harness/common/rails/subagent_permission_rail.py`（Skill 子 Agent 无人值守工具裁决） |
| 跨模块接缝 | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（请求执行期租户 sessions 根绑定）、`jiuwenswarm/gateway/channel_manager/web/app_web_handlers.py`（`_forward_permissions_to_agent` 身份三元组透传）、`jiuwenswarm/gateway/channel_manager/web/http_routes/mapped.py`（HTTP 路由）、`jiuwenswarm/channels/web/frontend/src/App.tsx` 与 `src/features/enterprisePermission/enterprisePermissionState.ts`（前端状态约束） |
| 最近一次修订日期 | 2026-12-14 |
| 关联 feature | [F_04_enterprise-session-permission-mode.md](../features/F_04_enterprise-session-permission-mode.md) |

## 范围 / 边界

本规约管 **企业版会话级授权模式（default / full_access）的存储、持久化、投影与 RPC 契约**，
以及 **企业定时任务（`cron_` 前缀会话）的无人值守派生**：

- 授权模式的内存态与持久化真值（会话目录 `permissions_authorization.json`）、解析时的 stat 复核与撤销语义；
- `full_access` / cron 的配置投影边界（保留真实 `tools` / `defaults` / guards，仅追加会话级补齐规则）与宿主确认回调的常规 ASK 豁免；
- RPC `permissions.session.authorization_mode.get / set` 的身份校验、返回值与失败语义；
- 企业版 `cron_` 会话及其子 Agent 的常规工具基线 ASK 单次放行、红线 ASK 的非交互拒绝与审计日志；
- 网关 WS handler 透传会话身份三元组的形状；前端"以后端为准 / 未知态 / 在途请求顺序守卫"的状态约束。

不管：

- agent_shield 引擎的判定序（`approval → rules → tool baseline → defaults → ASK`）、内置规则与各 guard 组件——上游 agent-security 仓；本规约只约束投影落在判定序的哪一层；
- 授权记忆三级（allow_once / session / persist）、auto_confirm 与 batch key、hosted confirm 三分类——[[S_16]]；
- `build_permission_rail` 的三级 rail 选择、通用 hosted 通道分流与场景豁免链——[[S_17]]；
- 网关 HTTP 路由表的通用注册机制（本规约只要求两条路由前后端一致）；
- 标准版行为：`is_enterprise()` 为假时本规约的全部路径退化为"无授权模式、cron 照常弹卡"。

## 不变量

- **N1（取值与版本门控）**：模式只取 `default | full_access`；非企业版 `set_session_authorization_mode` 抛 `ValueError`、`resolve_session_authorization_mode` 恒返回 `("default", "unset")`、`cron_` 会话不启用宿主常规 ASK 豁免。授权模式不写入 `_session_overlays`（技能 / 命令审批 overlay）；`merge_session_permissions_overlay` 只追加 N3 规则，真实 ASK 由宿主确认回调裁决。
- **N2（真实配置与常规 ASK 宿主豁免）**：`full_access` 与 cron 派生不得改写 `tools` / `defaults` / `approval_overrides` / 各 guard 配置；引擎按真实配置返回 ASK。`_request_permission_confirmation` 只对 `matched_rule` 为 `tools.*` 或 `tiered_policy:fallback(no_config)` 的常规基线 ASK 返回 `PermissionConfirmResponse(approved=True, auto_confirm=False, persist_allow=False, feedback="")`，即每次调用独立放行、不生成审批卡、不写授权记忆。`tools` 基线中的 `_FULL_ACCESS_PRESERVE_ASK_TOOLS`（mcp_exec_command / create_terminal / acp_chat / skill_acceleration_exec）仍进入审批。DENY 在引擎层直接拒绝，不进入宿主豁免。
- **N3（会话级补齐规则）**：`full_access` 与 cron 派生都通过 `_add_full_access_session_rules` 追加 `session_rm_delete`（`action=ask`、`severity=HIGH`，按 `id` 幂等，不覆盖管理员同 id 规则）。匹配任意带参数的 `rm`（`rm file` / `rm -f` / `rm -r` / `rm -rf build` 等；`rm` 可出现在空白或 `;&|()` 之后），使完全授权宿主不能把删除命令当作 `tools.bash` 常规基线单次放行。默认权限另由出厂 yaml `shell_ask_rm`（`rm *`）覆盖同一语义。合并时若残留旧 id `session_relative_recursive_delete`，先移除再写入本规则。
- **N4（持久化真值与原子写）**：持久化文件固定为会话目录下 `permissions_authorization.json`（`{"mode": "..."}`），只有 `full_access` 是有意义的持久化状态（`default` 占位、非法值、文件缺失、读取失败一律等价未授权）。写入必须是"临时文件 `flush` + `fsync` → `os.replace`（`PermissionError` 有界重试）→ POSIX 目录 `fsync`"，不得留下半写状态；仅在会话已存在时写入。
- **N5（失败回滚）**：`set_session_authorization_mode` 落盘失败时按磁盘真值回滚内存态并返回 `False`；RPC 必须返回 `INTERNAL_ERROR`，不得返回成功。
- **N6（解析每次 stat 复核）**：`resolve_session_authorization_mode` 每次都 stat 持久化文件并与上次观测的 `(st_mtime_ns, st_size)` 比对；状态变化（其它实例改写 / 删除）即以磁盘为准重新水合。返回 `(mode, source)`，`source ∈ {memory, metadata, unset}`：`memory` 为当前进程设置过或已水合的缓存命中，`metadata` 为本次从磁盘恢复，`unset` 为未设置（等价 `default`）。
- **N7（撤销语义）**：`clear_session_permissions_overlay(sid)` 必须同时删除该会话的持久化文件（否则下一次解析会从磁盘复活授权）；无参 `clear_session_permissions_overlay()` 只清内存、不触碰磁盘。删除失败时以磁盘真值回填内存态并告警。
- **N8（cron 派生不登记模式）**：企业版 `session_id.startswith("cron_")` 的会话在 `merge_session_permissions_overlay` 中只获得 N3 规则，并在宿主确认回调中获得与 `full_access` 相同的 N2 常规 ASK 豁免；不写入 `_session_authorization_modes`、不写 overlay；授权模式 RPC 对未显式设置过的 cron 会话返回 `("default", "unset")`。
- **N9（cron 红线 ASK 永不挂起，含子 Agent）**：企业版 `cron_` 会话在 `_request_permission_confirmation` 命中非 N2 豁免的 ASK 时返回 `None`（rail 以 `[PERMISSION_DENIED] ... (Hosted permission request failed)` 拒绝工具调用），不返回 `"interrupt"`、不写自动允许记忆，并记录审计日志 `[permission.unattended.reject] session_id= tool= matched_rule= reason= args=`。显式 rules / builtin / guards / shell 结构、`defaults.*`、未知来源、`_FULL_ACCESS_PRESERVE_ASK_TOOLS` 均不得豁免；即使 `matched_rule` 显示 `tools.*`，非空 `ask_accesses` 或 `risk_level=high` 仍是独立红线信号。通用子 Agent 在 hosted 父卡之前以 `resolve_subagent_permission_parent_session` 得到的父会话 ID 判定 cron，父会话为 cron 时绝不等待父卡；父会话非 cron 时不因通用 full_access 绕过父卡。独立 Skill 子 Agent 的 `SubagentPermissionRail._resolve_ask` 在登记 Future 审批前按 [[S_13]] 绑定的可信主会话 ID 执行同一规则：常规 ASK 返回 approve；红线 ASK 返回 `[PERMISSION_DENIED] 定时任务无人值守...` reject 并审计，不登记审批、不记重试指纹。两条路径都以 `permission_runtime.is_routine_session_ask` / `reject_unattended_ask` 共用 N2 判据与审计；非企业版 cron 子 Agent 保持原审批链。
- **N10（网关身份三元组形状）**：`_forward_permissions_to_agent` 透传的 metadata 固定为 `user_id` 顶层 + `group_id` / `bot_id` 在 `metadata.routing`（common 铁律），取连接级权威 `_web_routing`，不读 `params`；三元组全空时不带 metadata。
- **N11（前端以后端为准）**：已存在会话的档位显示必须来自 GET 响应；`performSessionRestore` 必须先同步目标会话 ref、`activeSessionId` 与权限未知态，再发起不 `await` 的 GET，权限请求不得阻塞视图切换或后续恢复队列。GET 失败或响应非法时进入"未知"态（显示"权限模式未知"+ 点击重试），不得静默显示为"默认权限"。在途 GET 与 set 失败回滚必须经顺序守卫（票据 + 会话比对）丢弃过期响应。新建会话只在当前偏好为 `full_access` 时调用 set，且必须在发送首条消息前完成；失败时 GET 回查并以服务端为准回填，仍失败则进入未知态。

- **N12（可信租户会话根贯穿 RPC 与执行）**：授权 RPC 与流式 / 非流式消息入口均须以 `TenantAgentPool.extract_ids(request)` 与 `resolve_tenant_sessions_dir(...)` 解析请求对应的会话根。归属校验、模式读取、设置与执行期 overlay 解析必须共用该根；`setup_permissions_session_scope(..., sessions_root=...)` 绑定到请求 Task 并成对 reset，嵌套持久化 scope 未传根时继承外层。`build_permission_rail` 通过 `PermissionRailBuildOptions.resolve_sessions_dir` 接收适配器所属租户根的回调，宿主 `_request_permission_confirmation` 必须显式将该根传入 `get_session_authorization_mode`；不得因工具子协程未继承 ContextVar 而回落默认租户。rail 跨请求复用，不得在 rail 实例或闭包中固化单次请求的 `session_id` / 会话根。显式租户根找不到目标会话即失败，不得回退默认目录或扫描其它租户。
- **N13（跨根缓存隔离）**：授权模式内存态与 stat 水合状态的键均为 `(规范化绝对 sessions_root, session_id)`；同名会话的授权不得跨根污染。RPC 的读 / 写共用同一个显式根。

## 接口契约

| 接口 | 契约 |
|---|---|
| `set_session_authorization_mode(session_id, mode, *, sessions_root=None) -> bool` | N1 / N4 / N5 / N12 / N13。非企业版或非法 mode 抛 `ValueError`；返回是否真正落盘 |
| `resolve_session_authorization_mode(session_id=None, *, sessions_root=None) -> tuple[str, str]` | N6 / N12 / N13。`session_id=None` 时取 `PERMISSIONS_SESSION_ID` 上下文；返回 `(mode, source)` |
| `get_session_authorization_mode(session_id=None, *, sessions_root=None) -> str` | 兼容包装，等价 `resolve(...)[0]` |
| `merge_session_permissions_overlay(base_config, session_id=None, *, sessions_root=None) -> dict` | 保留管理员真实基线；`full_access` 或企业版 `cron_` 会话追加 N3 规则，再合并 `_session_overlays[sid]`；同一输入重复调用不叠加规则（幂等） |
| `setup_permissions_session_scope(session_id, *, sessions_root=None)` / `reset_permissions_session_scope(token)` | 绑定 / 恢复会话 ID 与租户根两个 ContextVar；token 为二元组，嵌套未传根继承外层 |
| `clear_session_permissions_overlay(session_id=None)` | N7 / N12 / N13 |
| RPC `permissions.session.authorization_mode.get` | 入参 `session_id`；先做归属校验（`user_id` / `group_id` / `bot_id` 与会话元数据 `routing` 逐项比对，owner 与 requested 皆非空才比较，不一致 `FORBIDDEN`）；成功返回 `{mode, source}` |
| RPC `permissions.session.authorization_mode.set` | 入参 `session_id` + `mode ∈ {default, full_access}`；归属校验同上；成功返回 `{mode, persisted: true}`；落盘失败 `INTERNAL_ERROR`；非企业版 `FORBIDDEN`；会话不存在 `NOT_FOUND` |
| HTTP 映射 | `GET /permissions/session-authorization-mode?session_id=` 与 `POST /permissions/session-authorization-mode`（body `session_id` + `mode`）。前端 `webHttpClient.ts` ROUTES 与网关 `http_routes/mapped.py` 必须逐项一致，否则 http transport 下前端本地抛 `METHOD_NOT_FOUND`、请求根本不发 |
| `_request_permission_confirmation(req)`（企业版 full_access / cron 分支） | N2 / N9 / N12：优先显式传入适配器提供的可信租户根；常规基线 ASK 单次放行；交互 full_access 红线返回 `"interrupt"`；cron 红线审计后返回 `None`；cron 子 Agent 先于父卡裁决 |
| `permission_runtime.is_routine_session_ask(result, tool_name)` | N2 / N9：宿主与 Skill 子 Agent 共用常规基线判据；不修改真实权限结果、不写授权记忆 |
| `SubagentPermissionRail._resolve_ask(...)`（cron 分支） | N9：可信主会话为 cron 时，常规 ASK 直接 approve、红线 ASK reject + 审计；不调用审批注册表 |

## 数据结构

| 结构 | 位置 | 谁写谁读 | 生命周期 |
|---|---|---|---|
| `_session_authorization_modes: dict[(root, sid), mode]` | `config_loader.py` 进程内 | `set` / `resolve`（水合）写；`merge_session_permissions_overlay` 读 | 进程生命周期；按当前作用域的规范化根隔离；`clear(sid)` / `clear()` 清除 |
| `_session_authorization_hydrated: dict[(root, sid), (mtime_ns, size) \| None]` | `config_loader.py` 进程内 | `_track_session_authorization_sid` 写；`resolve` 读做 stat 比对 | 同上；按插入顺序淘汰，上限 `_MAX_TRACKED_SESSION_AUTHORIZATIONS = 4096` |
| `permissions_authorization.json` | 会话目录（与 `metadata.json` 同级） | AgentServer `set` 写、`clear(sid)` 删；`resolve` 读 | 随会话目录；只有 `full_access` 有意义 |
| `localStorage["jiuwenclaw-enterprise-permission:<user>:<group>:<bot>"]` | 浏览器 | 前端 set 成功 / 回填时写；仅作 **新建会话** 的默认值读 | 浏览器持久；不是已存在会话的状态来源 |
| `EnterprisePermissionRequestGate.epoch` | `App.tsx` 的 ref | 每次加载 / 设置前 `invalidate()`；响应后 `accept` / `isCurrent` | 组件生命周期 |

为什么独立文件而不写进 `metadata.json`：Gateway 与 AgentServer 是不同进程，`metadata.json` 有多条"读进程内缓存 → 整份回写"的路径，另一进程刚写入的字段会被旧缓存冲掉，甚至复活已撤销的 `full_access`。授权文件只由本模块读写，天然免疫这些回写路径。

## 执行路径全景

1. **P1 设置**：前端选择档位 → RPC `set` → 从请求身份解析租户会话根 → 同根归属校验 → `set_session_authorization_mode(..., sessions_root=...)`：内存态先写 → `_persist_session_authorization_mode`（同根确认会话存在 → 原子写文件）→ 失败则读磁盘真值回滚 → 记录文件 stat → 返回 bool → RPC 组包。
2. **P2 解析 / 恢复**：`merge_session_permissions_overlay` → `get_session_authorization_mode(sid, sessions_root=...)` → `resolve_session_authorization_mode`：按根隔离 stat 比对 → 命中缓存返回 `memory` / `unset`，否则读盘 → `metadata`（`full_access`）或 `unset`。
3. **P3 投影与宿主裁决**：`full_access` 或 `cron_` → `_add_full_access_session_rules` → 合并 `_session_overlays[sid]` → 引擎按真实配置评估；常规工具基线 ASK → `_request_permission_confirmation` 返回一次性批准；其它 ASK 在交互 full_access 下返回 `"interrupt"`，在 cron 下进入 P4。
4. **P4 无人值守拒绝**：工具调用 → agent_shield 判定红线 ASK → rail 调 host `_request_permission_confirmation` → cron 父会话优先于 hosted 父卡裁决：审计日志 + 返回 `None` → rail 以 `[PERMISSION_DENIED]` 拒绝。Skill 子 Agent 不经该 host，改由 `_resolve_ask` 在 registry.request 前返回同类非交互拒绝。
5. **P5 撤销**：会话删除 / 清理 → `clear_session_permissions_overlay(sid)` → 清内存 + 删持久化文件 + `_refresh_published_session_overlays(remove=True)`。
6. **P6 网关转发**：WS / HTTP 请求 → `_forward_permissions_to_agent`：`_ws_identity_scope(ws)` 取 group / bot → `apply_routing_metadata` 组 metadata → `AgentRequest` 转发。
7. **P7 前端状态**：进入会话（`performSessionRestore` 或 sessionId effect）→ 同步目标会话与未知态 → 后台 `loadEnterprisePermissionForSession`：`invalidate()` → GET → `accept` 守卫 → `parseEnterprisePermissionMode` → 更新或未知态，恢复函数不等待 GET；切换档位 → `setEnterprisePermissionForSession`：乐观更新 → set → 失败且仍为当前轮 → 回滚 + 提示；新建会话 → `applyPermissionToNewSession`。

## 异常分支与退出路径

| 异常 | 行为 | 违反后果 |
|---|---|---|
| 落盘失败（会话不存在 / 目录不可写 / replace 持续失败） | 内存态回滚为磁盘真值，`set` 返回 `False`，RPC `INTERNAL_ERROR` | 若返回成功：前端显示与当前进程判定不一致，重启后状态丢失 |
| 持久化文件读取失败 / 内容非法 | 视为未授权（`default`），warning 日志 | 若抛异常：权限解析整体失败 |
| `clear(sid)` 删文件失败 | warning + 以磁盘真值回填内存态 | 若静默清内存：下一次解析复活授权 |
| 其它实例改写 / 删除文件 | 下一次 `resolve` 发现 stat 变化 → 重新水合 | 若只水合一次：多实例间状态漂移 |
| 非企业版调用 set | `ValueError`；RPC 层已先返回 `FORBIDDEN` | — |
| 归属校验不一致 | `FORBIDDEN`，不改任何状态 | 若跳过：同 user 跨 group / bot 可改他人会话 |
| 前端 GET 失败 / 响应非法 | 未知态 + 提示 + 点击重试；ref 回到本地偏好（仅作新建会话默认值） | 若显示默认：UI 与后端实际判定不一致 |
| 前端 set 失败 | 仅当票据未被更新且会话未切换时回滚到 previous + 提示 | 若静默：前端显示完全授权、后端仍按默认执行 |
| 新建会话 set 失败 | GET 回查；仍失败 → 未知态 + 提示 | 同上 |

## 边界 case 清单

| 场景 | 现行为 | 风险 | 测试覆盖 |
|---|---|---|---|
| `tools.bash: ask` 配置下 full_access | 引擎保持真实 ASK；宿主仅对 `tools.bash` 基线单次批准，常规命令免弹卡 | 改写配置会丢失真实命中来源 | `test_full_access_mode.py::TestFullAccessMode` + `test_full_access_integration.py::test_full_access_with_shipped_yaml_rules_keeps_promises` |
| `tools.bash: deny` / `allow` | 原样保留；DENY 不进入宿主豁免 | — | 同上 |
| `_FULL_ACCESS_PRESERVE_ASK_TOOLS` 工具 | 即使命中 `tools.*` 也保持审批 | 可执行任意命令的工具不得被会话级放宽 | `test_interrupt_helpers.py::test_session_authorization_hook_preserves_full_access_redlines` |
| `matched_rule=tools.read_file` 且 `ask_accesses` 非空 / `risk_level=high` | 不因基线标签豁免；full_access 仍审批，cron 拒绝 | 同级 ASK 合并吞掉守卫来源 | `test_interrupt_helpers.py::test_session_authorization_hook_preserves_full_access_redlines` |
| 零规则配置 + 单条带参数 `rm`（`rm file` / `rm -f` / `rm -r` / `rm -rf build`，含多目标 / `--` / `2>&1` / 绝对路径） | 会话级 `session_rm_delete` 命中 ASK | 完全授权下删除命令被宿主单次放行 | `test_full_access_integration.py::test_full_access_session_rule_covers_any_rm_delete` |
| 零规则配置 + 复合 / 变量 `rm`（`&&` / 换行 / `$VAR`） | 最终 ASK；`matched_rule` 可为 `session_rm_delete` 或 `shell_structure:*`（tree-sitter 版本敏感） | 本地误报解析器标签 | `test_full_access_integration.py::test_full_access_rm_compound_commands_still_ask` |
| `echo 'rm …'`、裸 `rm`、`rmdir` | 会话级规则不命中 | 误伤无关命令 | `test_full_access_integration.py::test_full_access_session_rule_does_not_over_match` |
| 残留旧 id `session_relative_recursive_delete` | 合并时移除并写入 `session_rm_delete` | 窄规则挡住任意 `rm` | `test_full_access_integration.py::test_full_access_upgrades_legacy_session_rm_rule_id` |
| 会话仅存在于非默认租户目录 | 同根完成归属校验、设置和读取；不得因默认目录无会话而失败 | 页面完全授权切换 500 | `TestTenantSessionAuthorizationRoot::test_rpc_reads_and_persists_under_request_tenant` |
| 不同租户根存在同名会话 | 按 `(root, sid)` 分别缓存和读写，状态互不影响 | 跨租户授权污染 | `TestTenantSessionAuthorizationRoot::test_same_session_isolated_by_tenant_root` |
| Pod 重启 / 漂移后 | `resolve` 从会话目录恢复 `full_access`，`source=metadata` | 授权丢失 | `TestSessionAuthorizationModePersistence` |
| 其它实例撤销授权 | 下一次 `resolve` stat 变化 → 重新水合为 `unset` | 多实例漂移 | `test_resolve_detects_revocation_written_by_other_instance` / `test_resolve_detects_file_removed_by_other_instance` |
| 其它实例授予授权 | 下一次 `resolve` 重新水合为 `full_access` | 同上 | `test_resolve_detects_grant_written_by_other_instance` |
| `clear(sid)` | 内存 + 持久化文件一并撤销 | 授权复活 | `test_clear_overlay_revokes_persisted_mode` |
| `clear()`（全部） | 只清内存 | 误删持久化真值 | `test_clear_all_keeps_persisted_modes` |
| 企业版 `cron_` 会话命中常规 `tools.*` ASK | 单次放行，不弹卡、不记忆 | 普通命令使定时任务永久挂起 | `test_interrupt_helpers.py::test_session_authorization_hook_grants_routine_baseline_once` |
| 企业版 `cron_` 会话命中红线 ASK | 审计日志 + 返回 `None`（非交互拒绝） | 任务永久挂起 | `test_interrupt_helpers.py::test_session_authorization_hook_rejects_cron_redline_without_interrupt` |
| 标准版 `cron_` 会话命中 ASK | 仍返回 `"interrupt"` | 行为变更 | `test_interrupt_helpers.py::test_request_permission_confirmation_cron_unattended_reject_is_enterprise_only` |
| 企业版 cron 通用子 Agent 命中常规 / 红线 ASK | 父会话 cron 身份先于 hosted 父卡；常规单次放行，红线审计 + `None` | 子会话 ID 掩盖 cron 身份，子任务等待无人应答父卡 | `test_interrupt_helpers.py::test_session_authorization_hook_cron_subagent_never_waits_for_parent_card` |
| 企业版 cron Skill 子 Agent 命中常规 / 红线 ASK | Future 登记前常规 approve / 红线 reject + 审计 | 独立 rail 绕过宿主分支 | `test_subagent_permission_no_nested_rail.py::test_cron_subagent_permission_bypasses_future_approval` |
| 非 cron 父会话或标准版 cron 子 Agent | 继续走 hosted / Future 审批 | 普通会话授权被自动放行 | 同两文件的 interactive / personal 回归 | |
| 网关只透传 `user_id` | 已改为三元组透传 | 同 user 跨 group / bot 越权 | `test_app_web_handlers.py::test_permissions_session_mode_forwards_session_and_identity` |
| http transport 路由不一致 | 前后端路由比对用例拦截 | 功能整体静默失效 | `TestSessionAuthorizationModeHttpRoutes` |
| 前端在途 GET 晚于 set 返回、旧会话响应晚到 | 顺序守卫丢弃 | 选择器显示错档 | `tests/enterprisePermissionState.test.mjs` |
| `performSessionRestore` 的权限 GET 未完成 | 目标会话 ref / `activeSessionId` 与未知态已同步，后台 GET 不阻塞恢复队列 | 会话主路径被慢请求串行阻塞 | `tests/enterprisePermissionState.test.mjs`（恢复路径顺序约束） |

## 修改检查单

改 `config_loader.py` / `permissions_config_rpc.py` / `interrupt_helpers.py` 的授权模式或 cron 分支前：

- [ ] `tools` / `defaults` / `approval_overrides` / guards 未被派生配置改写；引擎能看到真实 ASK 来源（N2）？
- [ ] 宿主仅豁免 `tools.*` / shell 无配置 fallback 的常规基线 ASK，且 `auto_confirm=False`、`persist_allow=False`；`_FULL_ACCESS_PRESERVE_ASK_TOOLS` 不在豁免内（N2）？
- [ ] `full_access` 与 cron 派生仍共用同一宿主裁决与会话级规则（N2 / N3 / N8）？
- [ ] 授权模式未被写入 `_session_overlays` 或 `metadata.json`（N1 / 数据结构）？
- [ ] 落盘仍走原子写，失败仍回滚并返回 `False`，RPC 仍返回 `INTERNAL_ERROR`（N4 / N5）？
- [ ] `resolve` 仍每次 stat 复核，`source` 三值语义未变（N6）？
- [ ] `clear(sid)` 仍删除持久化文件，`clear()` 仍不触碰磁盘（N7）？
- [ ] 企业版 cron 的常规基线 ASK 单次放行，红线 ASK 不返回 `"interrupt"`、不写自动允许记忆，标准版行为未变（N2 / N9）？
- [ ] `matched_rule` 为 `tools.*` 时仍检查 `ask_accesses` / `risk_level`，不吞掉守卫红线（N9）？
- [ ] cron 子 Agent 的通用父卡和 Skill Future 两条路径都在登记审批前裁决；标准版和非 cron 交互父会话不受影响（N9）？
- [ ] 网关三元组仍取自 `_web_routing` 且形状为 `user_id` 顶层 + routing（N10）？
- [ ] 前端新增的进入会话路径是否都经过 `loadEnterprisePermissionForSession`，或显式置 `enterprisePermissionLoadedForRef`（N11）？
- [ ] RPC 归属校验、授权读取 / 设置及流式 / 非流式执行 scope 是否都使用请求对应的可信租户 sessions 根，且显式根下无会话时不回退默认目录（N12）？
- [ ] 宿主确认回调是否优先显式消费适配器的可信租户根；工具协程没有继承 ContextVar 时是否仍只查该根，不读默认或其它租户（N12）？
- [ ] 内存模式与 stat 跟踪是否均含规范化绝对根，跨根同名会话不串授权（N13）？
- [ ] 新增 / 改名 RPC 方法时，前端 ROUTES 与网关 mapped 是否同步（接口契约）？

## 与其它 spec 的关系

- 上游：[[S_16]]（agent-core 侧 `PermissionInterruptRail` 判定序与授权记忆）——本规约的投影结果作为该判定序的输入；判定序本身不在本仓修改。[[S_16]] 的"关联模块（jiuwenswarm 仓）"为无本体文件，会话授权模式是 jiuwenswarm 侧新增的独立契约，因此另立本 spec 而不修订 [[S_16]]。
- 装配：[[S_17]]（`build_permission_rail` 三级 rail 选择、hosted 通道分流）——`_request_permission_confirmation` 的 full_access / cron 裁决位于该文件；常规 ASK 返回一次性批准，交互 full_access 红线沿原通道审批，cron 红线改为非交互拒绝，cron 子 Agent 不得进入无人应答父卡。
- 子 Agent：[[S_13]]（可信主会话 ID / 执行期权限裁决）——cron Skill 子 Agent 在 `_resolve_ask` 登记 Future 前复用本规约 N2 / N9；不把通用 full_access 代入独立 Skill 子 Agent。
- 跨模块：`jiuwenswarm/common/AGENTS.md`（身份三元组铁律：`user_id` 顶层、`group_id` / `bot_id` 在 `metadata.routing`）；`jiuwenswarm/gateway/docs/`（接口说明：改 RPC 方法名或路径时同步修订）。
- 特性缘由与拒绝的方案：[F_04](../features/F_04_enterprise-session-permission-mode.md)。
