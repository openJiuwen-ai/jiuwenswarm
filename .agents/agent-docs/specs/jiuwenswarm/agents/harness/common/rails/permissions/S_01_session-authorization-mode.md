---
id: S_01_session-authorization-mode
title: 企业版会话授权模式与定时任务无人值守派生
type: S
author: wudawei
author_email: wudawei6@h-partners.com
modules:
  - jiuwenswarm/agents/harness/common/rails
  - jiuwenswarm/server
  - jiuwenswarm/extensions/runtime_management_extension
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/session_authorization.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permission_runtime.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permission_compose.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permissions_config_rpc.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/server/handlers/permissions.py
  - jiuwenswarm/server/management/authorization.py
  - jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/features/enterprisePermission/enterprisePermissionState.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
---

# 企业版会话授权模式与定时任务无人值守派生

最近一次修订：2026-12-14。特性缘由与实现偏差见
[F_20261205_1846_enterprise-session-permission-mode](../../../../../../../features/F_20261205_1846_enterprise-session-permission-mode.md)。
移植自源仓 jiuwenswarm 提交 `185c8af62a30c7b71d`（源仓规约 S_29），本仓编号沿用 `permissions` 模块内自 S_01 起编的既有习惯。

## 范围 / 边界

本规约管 **企业版会话级授权模式（default / full_access）的存储、持久化、投影与 RPC 契约**，
以及 **企业定时任务（`cron_*` / `__cron___*` 会话）的无人值守派生**：

- 授权模式的内存态与持久化真值（会话目录 `permissions_authorization.json`）、解析时的 stat 复核与撤销语义；
- 企业版会话对权限合成结果的投影边界（保留真实 `tools` / `defaults` / guards；所有企业版会话追加
  会话级 ``rm`` ASK 规则）与 `full_access` / 定时任务宿主确认回调的常规 ASK 豁免；
- RPC `permissions.session.authorization_mode.get / set` 的身份校验、返回值与失败语义，以及企业版 HTTP 路由映射；
- 企业版定时任务会话命中 ASK 时的常规单次放行、红线非交互拒绝与审计日志；
- 前端"以后端为准 / 未知态 / 在途请求顺序守卫"的状态约束。

不管：

- 权限引擎的判定序、内置规则与各 guard 组件——上游 agent-security 仓；本规约只约束投影落在哪一层、宿主如何分类 ASK；
- 授权记忆（allow_once / session / persist）、auto_confirm 与 hosted confirm 分类；
- `build_permission_rail` 的 rail 选择与 hosted 通道分流；
- 网关转发：外部 `agent-gateway` 包的 WS 身份三元组透传与 HTTP 路由表（本仓只要求前端 ROUTES 与 `pod_rest_map.REST_ROUTES` 一致）；
- 标准版行为：`is_enterprise()` 为假时本规约的全部路径退化为"无授权模式、定时任务照常弹卡"。

## 不变量

- **N1（取值与版本门控）**：模式只取 `default | full_access`；非企业版 `set_session_authorization_mode` 抛 `ValueError`、
  `resolve_session_authorization_mode` 恒返回 `("default", "unset")`、`should_relax_tools_for_session` 与
  `should_append_enterprise_session_rules` 恒为假。授权模式不写入权限合成配置的任何 overlay 结构；
  会话级 ``rm`` 规则由 `_apply_session_authorization_relaxation` 在**所有**企业版会话追加，宿主确认回调的常规 ASK
  豁免仍仅由 `should_relax_tools_for_session`（`full_access` / cron）启用。
- **N2（真实配置与常规 ASK 宿主豁免）**：`full_access` 与定时任务派生**不得改写** `tools` / `defaults` /
  `approval_overrides` / 各 guard 配置；引擎按真实配置返回 ASK。`_request_permission_confirmation` 仅当
  `permission_runtime.is_routine_session_ask(result, tool_name)` 为真时返回
  `PermissionConfirmResponse(approved=True, auto_confirm=False, persist_allow=False, feedback="")`，即每次调用独立放行、
  不生成审批卡、不写授权记忆。`_FULL_ACCESS_PRESERVE_ASK_TOOLS`（mcp_exec_command / create_terminal / acp_chat /
  skill_acceleration_exec）即使命中 `tools.*` 仍进入审批。DENY 在引擎层直接拒绝，不进入宿主豁免。
- **N3（会话级 rm ASK 规则）**：凡 `should_append_enterprise_session_rules(session_id)` 为真（企业版且
  `session_id` 可解析，含 `default` / `full_access` / cron）都通过 `_add_enterprise_session_rules` 追加
  `session_rm_delete`（`action=ask`、`severity=HIGH`，按 `id` 幂等，不覆盖管理员同 id 规则）。
  覆盖任何带目标的 `rm`（单纯 `rm xxx`、`-f` / `-r` / `-rf`、多目标、`--` 结束选项、`$VAR`、尾部重定向、
  复合命令前缀如 `sudo rm` / `cd x && rm`）；裸 `rm`（无目标）不命中。规则 `tools` 为 category `["shell"]`：
  本仓引擎按 `categories.shell` 展开，写具体工具名不会命中。命中后 `matched_rule` 属显式 rules，
  `is_routine_session_ask` 为假，因此 full_access 下也必须弹窗确认。
- **N4（持久化真值与原子写）**：持久化文件固定为会话目录下 `permissions_authorization.json`（`{"mode": "..."}`），
  只有 `full_access` 是有意义的持久化状态（`default` 占位、非法值、文件缺失、读取失败一律等价未授权）。
  写入必须是"临时文件 `flush` + `fsync` → `os.replace`（`PermissionError` 有界重试）→ POSIX 目录 `fsync`"，
  不得留下半写状态；仅在会话目录已存在时写入，`session_id` 含路径分隔符 / `..` / NUL 或会话目录为符号链接时拒绝。
- **N5（失败回滚）**：`set_session_authorization_mode` 落盘失败时按磁盘真值回滚内存态并返回 `False`；
  RPC 必须返回 `INTERNAL_ERROR`，不得返回成功。
- **N6（解析每次 stat 复核）**：`resolve_session_authorization_mode` 每次都 stat 持久化文件并与上次观测的
  `(st_mtime_ns, st_size)` 比对；状态变化（其它实例改写 / 删除 / 会话目录归档迁移）即以磁盘为准重新水合。
  返回 `(mode, source)`，`source ∈ {memory, metadata, unset}`：`memory` 为当前进程设置过或已水合的缓存命中，
  `metadata` 为本次从磁盘恢复，`unset` 为未设置（等价 `default`）。本仓无上下文变量回退：`session_id` 为空恒返回 `unset`。
- **N7（撤销语义）**：`clear_session_authorization_modes(sid)` 必须同时删除该会话的持久化文件（否则下一次解析会从磁盘
  复活授权）；无参调用只清内存、不触碰磁盘。删除失败时以磁盘真值回填内存态并告警。本仓会话删除 / 归档为目录整体移动，
  授权文件随目录迁移，不依赖该入口也能保持一致；该入口当前无生产调用方。
- **N8（定时任务派生不登记模式）**：企业版 `is_cron_execution_session(session_id)` 为真的会话（`cron_*` 与
  `__cron___*`）获得与 `full_access` 相同的 N2 宿主豁免；N3 规则本就覆盖所有企业版会话（含 cron），
  但不写入 `_session_authorization_modes`、不写文件；授权模式 RPC 对未显式设置过的定时任务会话返回
  `("default", "unset")`。
- **N9（常规 ASK 单次放行 / cron 红线永不挂起）**：企业版 `full_access` 或定时任务会话在 `_request_permission_confirmation`
  命中 ASK 时先按 N2 分类：常规基线 ASK 单次放行；非豁免 ASK 在交互 `full_access` 下返回 `"interrupt"`，
  在 cron 无人值守下返回 `None`（rail 以 `[PERMISSION_DENIED] ... (Hosted permission request failed)` 拒绝工具调用），
  不返回 `"interrupt"`、不写自动允许记忆，并记录审计日志
  `[permission.unattended.reject] session_id= tool= matched_rule= reason= args=`。
  显式 rules / builtin / guards / shell 结构、`defaults.*`、未知来源、`_FULL_ACCESS_PRESERVE_ASK_TOOLS` 均不得豁免；
  即使 `matched_rule` 显示 `tools.*`，非空 `ask_accesses`、非空 `external_paths`、`risk_level=high` 或
  `matched_rule` 含 `|`（同级 ASK 合并）仍是独立红线信号。`is_cron` 的红线交给既有 A4P 分支：
  有效 cron intent token 仍可放行，否则 `_reject_cron_unattended` 在企业版审计 + `None`，标准版沿用
  `[A4P_CRON_SCOPE_DENIED]` 回包。本仓无 hosted 父卡路径；子 Agent 的 cron 身份由宿主请求会话（`host_session_id`）经 `is_cron_execution_session` 识别，不依赖工具协程自身的 session_id。
- **N10（归属校验形状）**：RPC 归属校验以 `web_routing_identity(request.metadata)` 取 requested 身份
  （`user_id` 顶层、`group_id` / `bot_id` 在 `metadata.routing`，见 `common/request_identity.py`），
  owner 取会话元数据 `routing`（回退顶层同名字段）；owner 与 requested 皆非空才比较，不一致 `FORBIDDEN`。
  校验只读：`get_session_metadata(session_id, enable_writeback=False)`，不得触发元数据推断写盘；
  缺失会话返回 `{}`（不是 `None`），以空 dict / 无 `session_id` 判 `NOT_FOUND`。
- **N11（前端以后端为准）**：已存在会话的档位显示必须来自 GET 响应；GET 失败或响应非法时进入"未知"态
  （显示"权限模式未知"+ 点击重试），不得静默显示为"默认权限"。在途 GET 与 set 失败回滚必须经顺序守卫
  （票据 + 会话比对）丢弃过期响应。新建会话页的展示与随后写入只采用本地偏好（localStorage），
  不得继承上一会话 GET 写入的内存态——进入 `full_access` 既有会话不会回写偏好；若偏好仍是 `default`，
  点「新建」必须回到 `default`。新建会话只在当前偏好为 `full_access` 时调用 set，且必须在发送首条消息前完成；
  失败时 GET 回查并以服务端为准回填，仍失败则进入未知态。企业版档位集合固定为 `default` / `full_access`
  （不含开源版 `automatic`），所有会话（含团队模式）均展示选择器。

## 接口契约

| 接口 | 契约 |
|---|---|
| `set_session_authorization_mode(session_id, mode) -> bool` | N1 / N4 / N5。非企业版或非法 mode 抛 `ValueError`；返回是否真正落盘。`default` 等价撤销 |
| `resolve_session_authorization_mode(session_id=None) -> tuple[str, str]` | N6。返回 `(mode, source)`；`session_id` 为空返回 `("default", "unset")` |
| `get_session_authorization_mode(session_id=None) -> str` | 兼容包装，等价 `resolve(...)[0]` |
| `should_relax_tools_for_session(session_id) -> bool` | N8。企业版且（显式 `full_access` 或定时任务会话）为真；名称沿用历史，语义为"启用宿主常规 ASK 豁免" |
| `should_append_enterprise_session_rules(session_id) -> bool` | N3。企业版且 `session_id` 可解析即为真（含 default）；与宿主豁免解耦 |
| `clear_session_authorization_modes(session_id=None)` | N7 |
| `permission_compose._apply_session_authorization_relaxation(config, session_id)` | N2 / N3。在 `compose_host_effective_permissions` 的 `tools` 合并后调用；非企业版直接返回；只追加 `session_rm_delete`，不改写配置 |
| `permission_runtime.is_routine_session_ask(result, tool_name) -> bool` | N2 / N9。常规基线 ASK 判据：`tools.*` / `default` / `tiered_policy:fallback(no_config)` / 全常规子命令的 `tiered_policy:shell_subcommands:`；红线信号与未知来源一律 `False` |
| `permission_runtime.reject_unattended_ask(*, session_id, tool_name, tool_args, result, audit_logger)` | N9。审计日志格式固定；参数摘要截断 200 字符，不可序列化记 `<unserializable>` |
| RPC `permissions.session.authorization_mode.get` | 入参 `session_id`（信封或 `params`）；校验顺序：非企业 `FORBIDDEN` → 缺 `session_id` `BAD_REQUEST` → 会话不存在 `NOT_FOUND` → 归属不一致 `FORBIDDEN`；成功返回 `{mode, source}` |
| RPC `permissions.session.authorization_mode.set` | 入参 `session_id` + `mode ∈ {default, full_access}`；归属校验同上；非字符串或非法 `mode` `BAD_REQUEST`；成功 `{mode, persisted: true}`；落盘失败 `INTERNAL_ERROR`。两个方法均经 `handle_permissions_config` 分发且不触发配置重载 |
| HTTP 映射 | `GET /permissions/session-authorization-mode?session_id=` 与 `POST /permissions/session-authorization-mode`（body `session_id` + `mode`）。前端 `webHttpClient.ts` ROUTES 与 `pod_rest_map.REST_ROUTES` 必须逐项一致 |
| `_request_permission_confirmation(req, ...)`（企业版分支） | N2 / N9。常规 ASK 单次放行；交互 full_access 红线返回 `"interrupt"`；cron 红线交 A4P 分支或审计后 `None` |

错误 payload 形状统一为 `{"error": message, "code": code}`。

## 数据结构

| 结构 | 位置 | 谁写谁读 | 生命周期 |
|---|---|---|---|
| `_session_authorization_modes: dict[sid, mode]` | `session_authorization.py` 进程内 | `set` / `resolve`（水合）写；`should_relax_tools_for_session` 读 | 进程生命周期；`clear(sid)` / `clear()` 清除 |
| `_session_authorization_hydrated: dict[sid, (mtime_ns, size) \| None]` | `session_authorization.py` 进程内 | `_track_session_authorization_sid` 写；`resolve` 读做 stat 比对 | 同上；按插入顺序淘汰，上限 `_MAX_TRACKED_SESSION_AUTHORIZATIONS = 4096` |
| `permissions_authorization.json` | 会话目录（与 `metadata.json` 同级） | AgentServer `set` 写、`clear(sid)` 删；`resolve` 读 | 随会话目录（归档 / 取消归档随目录移动）；只有 `full_access` 有意义 |
| `_ENTERPRISE_SESSION_RULES` | `session_authorization.py` 常量 | `_add_enterprise_session_rules` 读 | 进程生命周期 |
| `localStorage["jiuwenclaw-enterprise-permission:<user>:<group>:<bot>"]` | 浏览器 | 前端 set 成功 / 回填时写；仅作 **新建会话** 的默认值读 | 浏览器持久；不是已存在会话的状态来源 |
| `EnterprisePermissionRequestGate.epoch` | `App.tsx` 的 ref | 每次加载 / 设置前 `invalidate()`；响应后 `accept` / `isCurrent` | 组件生命周期 |

为什么独立文件而不写进 `metadata.json`：Gateway 与 AgentServer 是不同进程，`metadata.json` 有多条"读进程内缓存 → 整份回写"
的路径，另一进程刚写入的字段会被旧缓存冲掉，甚至复活已撤销的 `full_access`。授权文件只由本模块读写，天然免疫这些回写路径。

## 执行路径全景

1. **P1 设置**：前端选择档位 → RPC `set` → 归属校验 → `set_session_authorization_mode`：内存态先写 →
   `_persist_session_authorization_mode`（确认会话存在 → 原子写文件）→ 失败则读磁盘真值回滚 → 记录文件 stat → 返回 bool → RPC 组包。
2. **P2 解析 / 恢复**：宿主豁免路径经 `should_relax_tools_for_session` → `resolve_session_authorization_mode`：
   stat 比对 → 命中缓存返回 `memory` / `unset`，否则读盘 → `metadata`（`full_access`）或 `unset`。
3. **P3 投影**：`compose_host_effective_permissions` → `_apply_session_authorization_relaxation` →
   `should_append_enterprise_session_rules` 为真（任意企业版会话）→ `_add_enterprise_session_rules`
   （只追加 `session_rm_delete`）→ 返回合成配置；`tools` / `defaults` / guards 保持管理员真实值。
4. **P4 宿主裁决**：工具调用 → 引擎按真实配置判定 ASK → rail 调 host `_request_permission_confirmation` →
   hosted 父卡路径 → 企业版分支：`is_routine_session_ask` 为真 → 单次批准；否则交互 `full_access` 返回 `"interrupt"`，
   cron 进入 P5。
5. **P5 无人值守拒绝**：cron 红线 → A4P 分支（有效 token 可放行）→ `_reject_cron_unattended`：企业版审计 + 返回 `None`
   → rail 以 `[PERMISSION_DENIED]` 拒绝；标准版返回 `[A4P_CRON_SCOPE_DENIED]`。
6. **P6 撤销**：`clear_session_authorization_modes(sid)` → 清内存 + 删持久化文件；会话归档 / 取消归档由目录移动天然保持一致。
7. **P7 前端状态**：进入会话（`performSessionRestore` 或 sessionId effect）→ `loadEnterprisePermissionForSession`：
   `invalidate()` → GET → `accept` 守卫 → `parseEnterprisePermissionMode` → 更新或未知态；切换档位 →
   `setEnterprisePermissionForSession`：乐观更新 → set → 失败且仍为当前轮 → 回滚 + 提示；新建会话 → `applyPermissionToNewSession`。

## 异常分支与退出路径

| 异常 | 行为 | 违反后果 |
|---|---|---|
| 落盘失败（会话不存在 / 目录不可写 / replace 持续失败） | 内存态回滚为磁盘真值，`set` 返回 `False`，RPC `INTERNAL_ERROR` | 若返回成功：前端显示与当前进程判定不一致，重启后状态丢失 |
| 持久化文件读取失败 / 内容非法 | 视为未授权（`default`），warning 日志 | 若抛异常：权限解析整体失败 |
| `clear(sid)` 删文件失败 | warning + 以磁盘真值回填内存态 | 若静默清内存：下一次解析复活授权 |
| 其它实例改写 / 删除文件 | 下一次 `resolve` 发现 stat 变化 → 重新水合 | 若只水合一次：多实例间状态漂移 |
| 非企业版调用 set | `ValueError`；RPC 层已先返回 `FORBIDDEN` | — |
| 归属校验不一致 | `FORBIDDEN`，不改任何状态 | 若跳过：同 user 跨 group / bot 可改他人会话 |
| `mode` 非字符串 | RPC `BAD_REQUEST`（不进入集合成员判断） | 若放行：`TypeError` 伪装成 `INTERNAL_ERROR` |
| 常规 ASK 的 `matched_rule` 含 `\|` / `external_paths` 非空 | 不豁免，保留确认 | 若豁免：守卫红线被基线标签吞掉 |
| cron 红线无有效 A4P token | 企业版审计 + `None`；标准版 `[A4P_CRON_SCOPE_DENIED]` | 若返回 `"interrupt"`：任务永久挂起 |
| 前端 GET 失败 / 响应非法 | 未知态 + 提示 + 点击重试；ref 回到本地偏好（仅作新建会话默认值） | 若显示默认：UI 与后端实际判定不一致 |
| 前端 set 失败 | 仅当票据未被更新且会话未切换时回滚到 previous + 提示 | 若静默：前端显示完全授权、后端仍按默认执行 |
| 新建会话 set 失败 | GET 回查；仍失败 → 未知态 + 提示 | 同上 |

## 边界 case 清单

| 场景 | 现行为 | 风险 | 测试覆盖 |
|---|---|---|---|
| `tools.bash: ask` 配置下 full_access | 引擎保持真实 ASK；宿主仅对 `tools.bash` 基线单次批准，常规命令免弹卡 | 改写配置会丢失真实命中来源 | `test_full_access_integration.py` + `test_interrupt_helpers.py` |
| `tools.bash: deny` / `allow` | 原样保留；DENY 不进入宿主豁免 | — | `test_full_access_integration.py` |
| `_FULL_ACCESS_PRESERVE_ASK_TOOLS` 工具 | 即使命中 `tools.*` 也保持审批 | 可执行任意命令的工具不得被会话级放宽 | `test_interrupt_helpers.py` |
| `matched_rule=tools.read_file` 且 `external_paths` 非空 / 含 `\|` | 不因基线标签豁免；full_access 仍审批，cron 拒绝 | 同级 ASK 合并吞掉守卫来源 | `test_permission_runtime.py` |
| 零规则配置 + `rm -rf build`（含多目标 / `--` / `$VAR` / `2>&1` / 复合命令） | 会话级规则命中 ASK | 裸相对目标递归删除直通 | `test_full_access_integration.py` |
| `rm -rf /tmp/x`、`rm -rf ~/x`、`rm -rf *` | 内置规则 ASK；会话级规则不重复命中 | — | `test_full_access_integration.py` |
| `rm -r build`（仅 `-r`） | 与内置规则同口径，不在覆盖内（沿用上游边界） | 递归删除不确认 | 无 |
| Pod 重启 / 漂移后 | `resolve` 从会话目录恢复 `full_access`，`source=metadata` | 授权丢失 | `TestSessionAuthorizationModePersistence` |
| 其它实例撤销 / 授予授权 | 下一次 `resolve` stat 变化 → 重新水合 | 多实例漂移 | `test_resolve_detects_*_by_other_instance` |
| `clear(sid)` / `clear()` | 前者内存 + 文件一并撤销；后者只清内存 | 授权复活 / 误删真值 | `test_clear_overlay_revokes_persisted_mode` / `test_clear_all_keeps_persisted_modes` |
| 企业版定时任务会话命中常规 ASK | 单次放行，不弹卡、不记忆 | 普通命令使定时任务永久挂起 | `test_interrupt_helpers.py` |
| 企业版定时任务会话命中红线 ASK | 审计日志 + 返回 `None` | 任务永久挂起 | `test_interrupt_helpers.py` |
| 标准版定时任务会话命中 ASK | 仍返回 `"interrupt"` | 行为变更 | `test_interrupt_helpers.py` |
| 前后端 HTTP 路由不一致 | 路由双向比对用例拦截 | 功能整体静默失效 | `TestSessionAuthorizationModeHttpRoutes` |
| 前端在途 GET 晚于 set 返回、旧会话响应晚到 | 顺序守卫丢弃 | 选择器显示错档 | `tests/enterprisePermissionState.test.mjs` |

## 修改检查单

改 `session_authorization.py` / `permission_runtime.py` / `permission_compose.py` / `permissions_config_rpc.py` /
`interrupt_helpers.py` 的授权模式或定时任务分支前：

- [ ] `tools` / `defaults` / `approval_overrides` / guards 未被派生配置改写；引擎能看到真实 ASK 来源（N2）？
- [ ] 宿主仅豁免 `tools.*` / `default` / shell 无配置 fallback / 全常规子命令的复合命令，且
      `auto_confirm=False`、`persist_allow=False`；`_FULL_ACCESS_PRESERVE_ASK_TOOLS` 不在豁免内（N2）？
- [ ] `matched_rule` 含 `|`、`external_paths` / `ask_accesses` 非空、`risk_level=high` 时仍保留确认（N2 / N9）？
- [ ] `full_access` 与定时任务派生仍共用同一宿主裁决与会话级规则（N2 / N3 / N8）？
- [ ] 授权模式未被写入 `metadata.json` 或权限合成配置的 overlay 结构（N1 / 数据结构）？
- [ ] 落盘仍走原子写，失败仍回滚并返回 `False`，RPC 仍返回 `INTERNAL_ERROR`（N4 / N5）？
- [ ] `resolve` 仍每次 stat 复核，`source` 三值语义未变（N6）？
- [ ] `clear(sid)` 仍删除持久化文件，`clear()` 仍不触碰磁盘（N7）？
- [ ] 企业版 cron 的常规基线 ASK 单次放行，红线 ASK 不返回 `"interrupt"`、不写自动允许记忆，标准版行为未变（N9）？
- [ ] RPC 归属校验仍取 `web_routing_identity(request.metadata)` 且只读元数据（N10）？
- [ ] 前端新增的进入会话路径是否都经过 `loadEnterprisePermissionForSession`（N11）？
- [ ] 新增 / 改名 RPC 方法时，`server/dispatch.py`、`_METHODS_WITHOUT_RELOAD`、`methods_without_reload`、前端 ROUTES 与 `pod_rest_map.REST_ROUTES` 是否同步（接口契约）？

## 与其它模块的关系

- 身份三元组形状由 `jiuwenswarm/common/request_identity.py`（`web_routing_identity` / `apply_routing_metadata`）定义，本规约只消费不改写。
- `_request_permission_confirmation` 的企业版分支位于 `rails/interrupt/interrupt_helpers.py`，只改常规 ASK 的返回值与
  cron 红线的拒绝方式，不改 rail 选择与 hosted 通道分流。
- `permission_runtime.py` 是宿主与（未来可能引入的）子 Agent 审批入口共用的判据与审计实现；本仓当前只有宿主路径调用。
- 网关转发（外部 `agent-gateway` 包）不在本仓：WS 需透传完整身份三元组、HTTP 路由表需登记两条路由，否则 N10 的 group / bot 校验被跳过或 http 模式下功能不可用。
- 特性缘由、实现偏差与拒绝的方案：[F_20261205_1846_enterprise-session-permission-mode](../../../../../../../features/F_20261205_1846_enterprise-session-permission-mode.md)。
