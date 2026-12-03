# S_27 企业版会话授权模式与 cron 无人值守派生

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_27 / session-authorization-mode |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/permissions/config_loader.py`（模式存储、持久化、overlay 投影）、`jiuwenswarm/agents/harness/common/rails/permissions/permissions_config_rpc.py`（`permissions.session.authorization_mode.get/set`）、`jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py`（cron 无人值守非交互拒绝） |
| 跨模块接缝 | `jiuwenswarm/gateway/channel_manager/web/app_web_handlers.py`（`_forward_permissions_to_agent` 身份三元组透传）、`jiuwenswarm/gateway/channel_manager/web/http_routes/mapped.py`（HTTP 路由）、`jiuwenswarm/channels/web/frontend/src/App.tsx` 与 `src/features/enterprisePermission/enterprisePermissionState.ts`（前端状态约束） |
| 最近一次修订日期 | 2026-12-05 |
| 关联 feature | [F_04_enterprise-session-permission-mode.md](../features/F_04_enterprise-session-permission-mode.md) |

## 范围 / 边界

本规约管 **企业版会话级授权模式（default / full_access）的存储、持久化、投影与 RPC 契约**，
以及 **企业定时任务（`cron_` 前缀会话）的无人值守派生**：

- 授权模式的内存态与持久化真值（会话目录 `permissions_authorization.json`）、解析时的 stat 复核与撤销语义；
- `full_access` / cron 派生对权限配置的投影边界（只放宽 `tools` 的 ask 基线 + 会话级补齐规则）；
- RPC `permissions.session.authorization_mode.get / set` 的身份校验、返回值与失败语义；
- 企业版 `cron_` 会话命中 ASK 时的非交互拒绝与审计日志；
- 网关 WS handler 透传会话身份三元组的形状；前端"以后端为准 / 未知态 / 在途请求顺序守卫"的状态约束。

不管：

- agent_shield 引擎的判定序（`approval → rules → tool baseline → defaults → ASK`）、内置规则与各 guard 组件——上游 agent-security 仓；本规约只约束投影落在判定序的哪一层；
- 授权记忆三级（allow_once / session / persist）、auto_confirm 与 batch key、hosted confirm 三分类——[[S_16]]；
- `build_permission_rail` 的三级 rail 选择、hosted 通道分流与场景豁免链——[[S_17]]；
- 网关 HTTP 路由表的通用注册机制（本规约只要求两条路由前后端一致）；
- 标准版行为：`is_enterprise()` 为假时本规约的全部路径退化为"无授权模式、cron 照常弹卡"。

## 不变量

- **N1（取值与版本门控）**：模式只取 `default | full_access`；非企业版 `set_session_authorization_mode` 抛 `ValueError`、`resolve_session_authorization_mode` 恒返回 `("default", "unset")`、`cron_` 会话不派生放宽。授权模式不写入 `_session_overlays`（技能 / 命令审批 overlay），只影响 `merge_session_permissions_overlay` 的投影结果。
- **N2（投影只放宽 tools 的 ask 基线）**：`full_access` 与 cron 派生都只调用 `_relax_tools_for_full_access`——`tools` 中 `ask`（含 `{"*": "ask"}` 写法）→ `allow`；`allow` / `deny` 原样保留；`_FULL_ACCESS_PRESERVE_ASK_TOOLS`（mcp_exec_command / create_terminal / acp_chat / skill_acceleration_exec）保持 `ask`；`defaults` / `rules` / `approval_overrides` / 各 guard 配置不改写。
- **N3（会话级补齐规则）**：`full_access` 与 cron 派生都通过 `_add_full_access_session_rules` 追加 `session_relative_recursive_delete`（`action=ask`、`severity=HIGH`，按 `id` 幂等，不覆盖管理员同 id 规则）。它只补内置 `shell_fs_recursive_or_forced_delete` 的缺口——裸相对目标的递归 / 强制删除（`rm -rf build`、多目标、`--` 结束选项、`$VAR` 目标、`2>&1` 等尾部重定向）；标志语法与边界与内置规则同口径（短标志需同时含 r 与 f，或 `--recursive` / `--force`；`rm` 允许出现在空白或 `;&|()` 之后）。
- **N4（持久化真值与原子写）**：持久化文件固定为会话目录下 `permissions_authorization.json`（`{"mode": "..."}`），只有 `full_access` 是有意义的持久化状态（`default` 占位、非法值、文件缺失、读取失败一律等价未授权）。写入必须是"临时文件 `flush` + `fsync` → `os.replace`（`PermissionError` 有界重试）→ POSIX 目录 `fsync`"，不得留下半写状态；仅在会话已存在时写入。
- **N5（失败回滚）**：`set_session_authorization_mode` 落盘失败时按磁盘真值回滚内存态并返回 `False`；RPC 必须返回 `INTERNAL_ERROR`，不得返回成功。
- **N6（解析每次 stat 复核）**：`resolve_session_authorization_mode` 每次都 stat 持久化文件并与上次观测的 `(st_mtime_ns, st_size)` 比对；状态变化（其它实例改写 / 删除）即以磁盘为准重新水合。返回 `(mode, source)`，`source ∈ {memory, metadata, unset}`：`memory` 为当前进程设置过或已水合的缓存命中，`metadata` 为本次从磁盘恢复，`unset` 为未设置（等价 `default`）。
- **N7（撤销语义）**：`clear_session_permissions_overlay(sid)` 必须同时删除该会话的持久化文件（否则下一次解析会从磁盘复活授权）；无参 `clear_session_permissions_overlay()` 只清内存、不触碰磁盘。删除失败时以磁盘真值回填内存态并告警。
- **N8（cron 派生不登记模式）**：企业版 `session_id.startswith("cron_")` 的会话在 `merge_session_permissions_overlay` 中获得与 `full_access` 相同的 N2 / N3 投影，但不写入 `_session_authorization_modes`、不写 overlay；授权模式 RPC 对未显式设置过的 cron 会话返回 `("default", "unset")`。
- **N9（cron 命中 ASK 永不挂起）**：企业版 `cron_` 会话在 `_request_permission_confirmation` 命中 ASK 时返回 `None`（rail 以 `[PERMISSION_DENIED] ... (Hosted permission request failed)` 拒绝工具调用），不返回 `"interrupt"`、不写自动允许记忆，并记录审计日志 `[permission.unattended.reject] session_id= tool= matched_rule= reason= args=`。Hosted 子代理父卡路径（`parent_session is not None`）在该分支之前处理，不受影响。
- **N10（网关身份三元组形状）**：`_forward_permissions_to_agent` 透传的 metadata 固定为 `user_id` 顶层 + `group_id` / `bot_id` 在 `metadata.routing`（common 铁律），取连接级权威 `_web_routing`，不读 `params`；三元组全空时不带 metadata。
- **N11（前端以后端为准）**：已存在会话的档位显示必须来自 GET 响应；GET 失败或响应非法时进入"未知"态（显示"权限模式未知"+ 点击重试），不得静默显示为"默认权限"。在途 GET 与 set 失败回滚必须经顺序守卫（票据 + 会话比对）丢弃过期响应。新建会话只在当前偏好为 `full_access` 时调用 set，且必须在发送首条消息前完成；失败时 GET 回查并以服务端为准回填，仍失败则进入未知态。

## 接口契约

| 接口 | 契约 |
|---|---|
| `set_session_authorization_mode(session_id, mode) -> bool` | N1 / N4 / N5。非企业版或非法 mode 抛 `ValueError`；返回是否真正落盘 |
| `resolve_session_authorization_mode(session_id=None) -> tuple[str, str]` | N6。`session_id=None` 时取 `PERMISSIONS_SESSION_ID` 上下文；返回 `(mode, source)` |
| `get_session_authorization_mode(session_id=None) -> str` | 兼容包装，等价 `resolve(...)[0]` |
| `merge_session_permissions_overlay(base_config, session_id=None) -> dict` | `full_access` 或企业版 `cron_` 会话 → N2 + N3 投影，再合并 `_session_overlays[sid]`；同一输入重复调用不叠加规则（幂等） |
| `clear_session_permissions_overlay(session_id=None)` | N7 |
| RPC `permissions.session.authorization_mode.get` | 入参 `session_id`；先做归属校验（`user_id` / `group_id` / `bot_id` 与会话元数据 `routing` 逐项比对，owner 与 requested 皆非空才比较，不一致 `FORBIDDEN`）；成功返回 `{mode, source}` |
| RPC `permissions.session.authorization_mode.set` | 入参 `session_id` + `mode ∈ {default, full_access}`；归属校验同上；成功返回 `{mode, persisted: true}`；落盘失败 `INTERNAL_ERROR`；非企业版 `FORBIDDEN`；会话不存在 `NOT_FOUND` |
| HTTP 映射 | `GET /permissions/session-authorization-mode?session_id=` 与 `POST /permissions/session-authorization-mode`（body `session_id` + `mode`）。前端 `webHttpClient.ts` ROUTES 与网关 `http_routes/mapped.py` 必须逐项一致，否则 http transport 下前端本地抛 `METHOD_NOT_FOUND`、请求根本不发 |
| `_request_permission_confirmation(req, ...)`（企业版 cron 分支） | N9 |

## 数据结构

| 结构 | 位置 | 谁写谁读 | 生命周期 |
|---|---|---|---|
| `_session_authorization_modes: dict[sid, mode]` | `config_loader.py` 进程内 | `set` / `resolve`（水合）写；`merge_session_permissions_overlay` 读 | 进程生命周期；`clear(sid)` / `clear()` 清除 |
| `_session_authorization_hydrated: dict[sid, (mtime_ns, size) \| None]` | `config_loader.py` 进程内 | `_track_session_authorization_sid` 写；`resolve` 读做 stat 比对 | 同上；按插入顺序淘汰，上限 `_MAX_TRACKED_SESSION_AUTHORIZATIONS = 4096` |
| `permissions_authorization.json` | 会话目录（与 `metadata.json` 同级） | AgentServer `set` 写、`clear(sid)` 删；`resolve` 读 | 随会话目录；只有 `full_access` 有意义 |
| `localStorage["jiuwenclaw-enterprise-permission:<user>:<group>:<bot>"]` | 浏览器 | 前端 set 成功 / 回填时写；仅作 **新建会话** 的默认值读 | 浏览器持久；不是已存在会话的状态来源 |
| `EnterprisePermissionRequestGate.epoch` | `App.tsx` 的 ref | 每次加载 / 设置前 `invalidate()`；响应后 `accept` / `isCurrent` | 组件生命周期 |

为什么独立文件而不写进 `metadata.json`：Gateway 与 AgentServer 是不同进程，`metadata.json` 有多条"读进程内缓存 → 整份回写"的路径，另一进程刚写入的字段会被旧缓存冲掉，甚至复活已撤销的 `full_access`。授权文件只由本模块读写，天然免疫这些回写路径。

## 执行路径全景

1. **P1 设置**：前端选择档位 → RPC `set` → 归属校验 → `set_session_authorization_mode`：内存态先写 → `_persist_session_authorization_mode`（确认会话存在 → 原子写文件）→ 失败则读磁盘真值回滚 → 记录文件 stat → 返回 bool → RPC 组包。
2. **P2 解析 / 恢复**：`merge_session_permissions_overlay` → `get_session_authorization_mode(sid)` → `resolve_session_authorization_mode`：stat 比对 → 命中缓存返回 `memory` / `unset`，否则读盘 → `metadata`（`full_access`）或 `unset`。
3. **P3 投影**：`full_access` 或 `cron_` → `_relax_tools_for_full_access` → `_add_full_access_session_rules` → 合并 `_session_overlays[sid]` → 返回引擎配置。
4. **P4 无人值守拒绝**：工具调用 → agent_shield 判定 ASK → rail 调 host `_request_permission_confirmation` → hosted 父卡路径 → 企业版 `cron_` 分支：审计日志 + 返回 `None` → rail 以 `[PERMISSION_DENIED]` 拒绝。
5. **P5 撤销**：会话删除 / 清理 → `clear_session_permissions_overlay(sid)` → 清内存 + 删持久化文件 + `_refresh_published_session_overlays(remove=True)`。
6. **P6 网关转发**：WS / HTTP 请求 → `_forward_permissions_to_agent`：`_ws_identity_scope(ws)` 取 group / bot → `apply_routing_metadata` 组 metadata → `AgentRequest` 转发。
7. **P7 前端状态**：进入会话（`performSessionRestore` 或 sessionId effect）→ `loadEnterprisePermissionForSession`：`invalidate()` → GET → `accept` 守卫 → `parseEnterprisePermissionMode` → 更新或未知态；切换档位 → `setEnterprisePermissionForSession`：乐观更新 → set → 失败且仍为当前轮 → 回滚 + 提示；新建会话 → `applyPermissionToNewSession`。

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
| `tools.bash: ask` 配置下 full_access | bash 基线放宽为 allow，常规命令免确认 | 放宽面扩大 | `test_full_access_mode.py::TestFullAccessMode` |
| `tools.bash: deny` / `allow` | 原样保留 | — | 同上 |
| `_FULL_ACCESS_PRESERVE_ASK_TOOLS` 工具 | 保持 ask | 可执行任意命令的工具不得被会话级放宽 | 同上 |
| 零规则配置 + `rm -rf build`（含多目标 / `--` / `$VAR` / `2>&1` / 复合命令） | 会话级规则命中 ASK | 裸相对目标递归删除直通 | `test_full_access_integration.py::test_full_access_session_rule_covers_bare_relative_recursive_delete` |
| `rm -rf /tmp/x`、`rm -rf ~/x`、`rm -rf *` | 内置规则 ASK；会话级规则不重复命中 | — | `test_full_access_integration.py::test_full_access_session_rule_does_not_over_match` |
| `rm -r build`（仅 `-r`） | 与内置规则同口径，不在覆盖内（沿用上游边界） | 递归删除不确认 | 无 |
| Pod 重启 / 漂移后 | `resolve` 从会话目录恢复 `full_access`，`source=metadata` | 授权丢失 | `TestSessionAuthorizationModePersistence` |
| 其它实例撤销授权 | 下一次 `resolve` stat 变化 → 重新水合为 `unset` | 多实例漂移 | `test_resolve_detects_revocation_written_by_other_instance` / `test_resolve_detects_file_removed_by_other_instance` |
| 其它实例授予授权 | 下一次 `resolve` 重新水合为 `full_access` | 同上 | `test_resolve_detects_grant_written_by_other_instance` |
| `clear(sid)` | 内存 + 持久化文件一并撤销 | 授权复活 | `test_clear_overlay_revokes_persisted_mode` |
| `clear()`（全部） | 只清内存 | 误删持久化真值 | `test_clear_all_keeps_persisted_modes` |
| 企业版 `cron_` 会话命中 ASK | 审计日志 + 返回 `None`（非交互拒绝） | 任务永久挂起 | `test_interrupt_helpers.py::test_request_permission_confirmation_rejects_cron_unattended_without_interrupt` |
| 标准版 `cron_` 会话命中 ASK | 仍返回 `"interrupt"` | 行为变更 | `test_request_permission_confirmation_cron_unattended_reject_is_enterprise_only` |
| 网关只透传 `user_id` | 已改为三元组透传 | 同 user 跨 group / bot 越权 | `test_app_web_handlers.py::test_permissions_session_mode_forwards_session_and_identity` |
| http transport 路由不一致 | 前后端路由比对用例拦截 | 功能整体静默失效 | `TestSessionAuthorizationModeHttpRoutes` |
| 前端在途 GET 晚于 set 返回、旧会话响应晚到 | 顺序守卫丢弃 | 选择器显示错档 | `tests/enterprisePermissionState.test.mjs` |

## 修改检查单

改 `config_loader.py` / `permissions_config_rpc.py` / `interrupt_helpers.py` 的授权模式或 cron 分支前：

- [ ] 投影仍只放宽 `tools` 的 ask 基线，`deny` / `_FULL_ACCESS_PRESERVE_ASK_TOOLS` / `defaults` / `rules` / guards 未被改写（N2）？
- [ ] `full_access` 与 cron 派生仍共用同一投影与会话级规则（N3 / N8）？
- [ ] 授权模式未被写入 `_session_overlays` 或 `metadata.json`（N1 / 数据结构）？
- [ ] 落盘仍走原子写，失败仍回滚并返回 `False`，RPC 仍返回 `INTERNAL_ERROR`（N4 / N5）？
- [ ] `resolve` 仍每次 stat 复核，`source` 三值语义未变（N6）？
- [ ] `clear(sid)` 仍删除持久化文件，`clear()` 仍不触碰磁盘（N7）？
- [ ] 企业版 cron 的 ASK 仍不返回 `"interrupt"`、不写自动允许记忆，标准版行为未变（N9）？
- [ ] 网关三元组仍取自 `_web_routing` 且形状为 `user_id` 顶层 + routing（N10）？
- [ ] 前端新增的进入会话路径是否都经过 `loadEnterprisePermissionForSession`，或显式置 `enterprisePermissionLoadedForRef`（N11）？
- [ ] 新增 / 改名 RPC 方法时，前端 ROUTES 与网关 mapped 是否同步（接口契约）？

## 与其它 spec 的关系

- 上游：[[S_16]]（agent-core 侧 `PermissionInterruptRail` 判定序与授权记忆）——本规约的投影结果作为该判定序的输入；判定序本身不在本仓修改。[[S_16]] 的"关联模块（jiuwenswarm 仓）"为无本体文件，会话授权模式是 jiuwenswarm 侧新增的独立契约，因此另立本 spec 而不修订 [[S_16]]。
- 装配：[[S_17]]（`build_permission_rail` 三级 rail 选择、hosted 通道分流）——`_request_permission_confirmation` 的 cron 分支位于该文件，但只改企业版 `cron_` 会话的返回值。
- 跨模块：`jiuwenswarm/common/AGENTS.md`（身份三元组铁律：`user_id` 顶层、`group_id` / `bot_id` 在 `metadata.routing`）；`jiuwenswarm/gateway/docs/`（接口说明：改 RPC 方法名或路径时同步修订）。
- 特性缘由与拒绝的方案：[F_04](../features/F_04_enterprise-session-permission-mode.md)。
