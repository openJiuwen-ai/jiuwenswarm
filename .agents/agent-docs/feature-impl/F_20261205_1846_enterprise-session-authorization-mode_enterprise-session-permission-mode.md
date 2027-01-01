---
id: F_20261205_1846_enterprise-session-permission-mode
title: 企业版会话权限模式：默认权限 / 完全授权
type: F
author: wudawei
author_email: wudawei6@h-partners.com
designs: [D-20261230-1526-enterprise-session-authorization-mode]
modules: [agent-harness, agent-server, web-ui]
files:
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/agents/harness/common/rails/permissions/session_authorization.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permission_runtime.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permission_compose.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permissions_config_rpc.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/server/dispatch.py
  - jiuwenswarm/server/handlers/permissions.py
  - jiuwenswarm/server/management/authorization.py
  - jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/config/chatConfig.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/PermissionWarningDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css
  - jiuwenswarm/channels/web/frontend/src/features/enterprisePermission/enterprisePermissionState.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/package.json
  - tests/unit_tests/agents/harness/common/rails/permissions/test_session_authorization.py
  - tests/unit_tests/agents/harness/common/rails/permissions/test_permission_runtime.py
  - tests/unit_tests/agents/harness/common/rails/permissions/test_full_access_integration.py
  - tests/unit_tests/agentserver/test_interrupt_helpers.py
  - tests/unit_tests/server/test_handler_dispatch_agents.py
---

# 企业版会话权限模式：默认权限 / 完全授权

## 依据与范围

本特性移植自源仓 `D:\work\OpenJiuwen\jiuwenswarm` 提交 `185c8af62a30c7b71d`
（`fix: 企业版会话页增加「默认权限 / 完全授权」两个模式`，源仓特性文档 F_04 / 规约 S_29）。
该提交在早期提交 `f3a38c7d8b216d37af0a` 的基础上修正了「完全授权」的实现口径：
**不再改写 `tools` / `defaults` / guards，只追加会话级补齐规则；常规工具基线 ASK 由宿主确认回调单次放行，
红线保留确认（cron 无人值守则非交互拒绝）**。本仓按该口径落地。
移植到 develop 的依据、范围与取舍见本仓设计
[D-20261230-1526-enterprise-session-authorization-mode](../designs/active/D_20261230_1526_enterprise-session-authorization-mode/design.md)，
当前有效契约见本仓规约 `S_01_session-authorization-mode`
（`specs/jiuwenswarm/agents/harness/common/rails/permissions/`）。

范围：

- 后端：`common/schema/message.py`（两个 `ReqMethod`）、harness `rails/permissions/`
  （授权模式存储 / 持久化、宿主 ASK 分类与审计、合成投影、RPC 分发）、
  `rails/interrupt/interrupt_helpers.py`（企业版常规 ASK 放行与 cron 无人值守拒绝）、
  `server/dispatch.py` + `server/handlers/permissions.py` + `server/management/authorization.py`
  （方法注册与免 reload 白名单）、`extensions/runtime_management_extension/pod_rest_map.py`
  （企业版 HTTP 路由映射）。
- 前端：`App.tsx`（状态 / 门控 / 提示）、`ChatPanel`（透传与选择器）、`InputArea.tsx`、
  `PermissionWarningDialog.tsx`、`config/chatConfig.tsx`、`features/enterprisePermission/`
  （在途请求顺序守卫）、`services/webHttpClient.ts`（ROUTES）、zh / en 文案。
- 测试：`tests/unit_tests/agents/harness/common/rails/permissions/test_session_authorization.py`、
  `test_permission_runtime.py`、`test_full_access_integration.py`、
  `tests/unit_tests/agentserver/test_interrupt_helpers.py`、
  `tests/unit_tests/server/test_handler_dispatch_agents.py`、前端 `tests/enterprisePermissionState.test.mjs`。

不在范围：网关（Gateway）侧转发。源仓改动的 `gateway/channel_manager/web/app_web_handlers.py`
（身份三元组透传）与 `http_routes/mapped.py`（HTTP 路由）位于外部 `agent-gateway` 包，本仓无对应源码，
由 agent-gateway 仓的配套 MR 交付（见文末「2026-12-30 变基到最新 develop」）。

## 动机

企业版用户在长会话中反复确认常规工具（bash / write_file 等）的权限卡，体验割裂；同一会话内存在
"本次会话内常规操作免确认、红线操作仍确认"的合理诉求。同时企业定时任务（`cron_*` / `__cron___*` 前缀会话）
运行期间无人值守：若照常弹出审批卡，首个需要确认的工具就会让任务**永久挂起**。

早期移植（`f3a38c7d`）通过把 `tools` 的 `ask` 基线改写为 `allow` 来实现"免确认"，但这会让引擎丢失真实的
ASK 命中来源：管理员显式 `rules`、内置高危命令、敏感路径守卫与普通 `tools.bash` 在配置层无法区分，
红线与常规操作一起被放宽。`185c8af` 改为保留真实配置、只在宿主确认回调按 `matched_rule` 分类，
既能让常规操作免弹卡，又不会吞掉任何红线信号。

## 实际实现与决策

### 1. 会话授权模式（default / full_access）的存储与持久化

源仓把实现放进 `config_loader.py`；本仓权限配置由 `permission_compose.py` 在每次判定时动态合成，
没有等价的 overlay 合并入口，因此落地为独立模块 `rails/permissions/session_authorization.py`：

- 进程内字典 `_session_authorization_modes` + 会话目录独立文件 `permissions_authorization.json` 双写，
  供 AgentServer 重启 / Pod 漂移后恢复。不写入 `metadata.json`：该文件有多条"读进程内缓存 → 整份回写"的
  跨进程路径，独立文件可免疫旧缓存冲掉授权态或复活已撤销的 `full_access`。
- 落盘为原子写：临时文件 `flush` + `fsync` → `os.replace`（Windows / NFS 瞬时占用的 `PermissionError`
  有界重试 6 次）→ POSIX 目录 `fsync`；仅会话目录已存在时写入，`session_id` 含路径分隔符 / `..` /
  符号链接目录一律拒绝。
- `set_session_authorization_mode(session_id, mode) -> bool`：`full_access` 写内存并落盘；`default` 等价
  撤销（弹内存 + 删文件）。落盘失败时以磁盘真值回滚内存态并返回 `False`，RPC 以 `INTERNAL_ERROR` 失败，
  避免"前端显示默认、当前进程仍按完全授权执行"。非企业版或非法 mode 抛 `ValueError`（RPC 层已先返回 `FORBIDDEN`）。
- `resolve_session_authorization_mode(session_id) -> (mode, source)`，`source ∈ {memory, metadata, unset}`，
  供前端区分"未设置"与"已恢复"。每次解析先 stat 持久化文件比对 `(st_mtime_ns, st_size)`：其它实例改写 / 删除后，
  下一次解析即以磁盘为准重新水合。已跟踪会话按插入顺序淘汰，上限 4096。
- `clear_session_authorization_modes(session_id=None)`：指定会话时同时删除持久化文件（撤销），
  无参只清内存。本仓该入口暂未接入会话生命周期（见"实现偏差"）。

### 2. full_access 的投影边界：保留真实配置，只追加补齐规则

`permission_compose.compose_host_effective_permissions` 在 `tools` 合并完成后调用
`_apply_session_authorization_relaxation`：`should_append_enterprise_session_rules(session_id)` 为真
（任意企业版会话，含 `default` / `full_access` / cron）时，**只**调用 `_add_enterprise_session_rules`
追加会话级 ``rm`` ASK 规则。`tools` / `allow_tools` / `ask_tools` / `deny_tools` / `defaults` /
`approval_overrides` / 管理员 `rules` / 各 guard 配置全部按管理员真实配置原样进入引擎，不做任何改写。

因此引擎仍会按真实命中来源返回 ASK（如 `tools.bash`、`tiered_policy:fallback(no_config)`），由宿主确认回调
按 `matched_rule` 分类处理（见 §5）。`_FULL_ACCESS_PRESERVE_ASK_TOOLS`（mcp_exec_command /
create_terminal / acp_chat / skill_acceleration_exec，可执行任意命令或驱动外部 Agent）由
`permission_runtime.is_routine_session_ask` 直接排除，即使命中 `tools.*` 也不豁免。

函数名 `should_relax_tools_for_session` 仅门控宿主常规 ASK 豁免（`full_access` / cron）；
`_apply_session_authorization_relaxation` 改为按 `should_append_enterprise_session_rules` 追加规则，
与豁免解耦——企业版 `default` 也必须对 ``rm`` 弹窗。

### 3. 会话级规则：任何带目标的 rm（含单纯 rm xxx）

2026-12-14 修订：产品要求企业版 **default 与 full_access** 对单纯 `rm xxx` 也弹窗。原先
`session_relative_recursive_delete` 只覆盖裸相对路径的递归 / 强制删除，且仅在 full_access / cron
追加——`full_access` 下单纯 `rm file.txt` 会落在 `tools.bash` 常规 ASK 被宿主单次放行。

现改为 `_add_enterprise_session_rules` 追加 `session_rm_delete`（`action=ask`、`severity=HIGH`，
按 `id` 幂等，不覆盖管理员同 id 规则），对所有企业版会话生效：

- 引擎按 `categories.shell` 展开 category 名，规则 `tools` 写 `["shell"]`；写具体工具名（bash 等）不会命中。
- 覆盖任何带目标的 `rm`（单纯 `rm xxx`、`-f` / `-r` / `-rf`、多目标、`--`、`$VAR`、尾部重定向、复合命令）；
- `rm` 可出现在空白或 `;&|()` 之后（`sudo rm`、`cd x && rm` 同样命中，代价是 `echo rm file` 这类未加引号
  的文本也会多问一次——宁可多问，不可漏问）；裸 `rm`（无目标）不命中；
- 命中后属显式 rules，`is_routine_session_ask` 为假 → full_access 也弹窗；不 deny，交互会话仍可确认，
  定时任务无人值守由 §5 的非交互拒绝分支处理。

### 4. RPC 与传输

- 新增 `ReqMethod.PERMISSIONS_SESSION_AUTHORIZATION_MODE_GET / SET`
  （`permissions.session.authorization_mode.get / set`），`server/dispatch.py` 注册到既有
  `handle_permissions_config`，并加入 `_METHODS_WITHOUT_RELOAD`（授权模式是会话级运行态，不触发管理员配置重载）；
  `server/management/authorization.py` 的 `methods_without_reload` 同步放行。
- 分发入口 `permissions_config_rpc._dispatch_session_authorization_mode` 的校验顺序：非企业版 `FORBIDDEN` →
  `session_id` 缺失 `BAD_REQUEST` → `get_session_metadata(session_id, enable_writeback=False)` 为空
  （真实缺失返回 `{}`，不是 `None`；以空 dict / 无 `session_id` 判定）`NOT_FOUND`
  （只读，不触发元数据推断写盘）→ 归属校验：`web_routing_identity(request.metadata)` 得到的 `user_id` /
  `group_id` / `bot_id` 与会话元数据 `routing`（回退顶层同名字段）逐项比对，owner 与 requested 皆非空且不一致 `FORBIDDEN`
  → GET 返回 `{mode, source}`；SET 校验 `mode` 后返回 `{mode, persisted: true}`，落盘失败 `INTERNAL_ERROR`。
  错误 payload 为 `{"error": message, "code": code}`。
- 企业版 HTTP transport：前端 `webHttpClient.ts` ROUTES 与 `extensions/runtime_management_extension/pod_rest_map.py`
  的 `REST_ROUTES` 均登记 `GET` / `POST /permissions/session-authorization-mode`，测试用正则解析前端源码做双向比对，
  防止路由不一致导致 http 模式下前端本地抛 `METHOD_NOT_FOUND`、请求根本不发。

### 5. 宿主确认回调：常规 ASK 单次放行 / cron 红线非交互拒绝（企业版）

新增 `permissions/permission_runtime.py`，提供两个与源仓同名的纯函数：

- `is_routine_session_ask(result, tool_name)`：判定引擎返回的 ASK 是否为"常规工具基线"。接受
  `tools.*`、`default`、`tiered_policy:fallback(no_config)`，以及每个子命令都命中常规基线的
  `tiered_policy:shell_subcommands:<cmd>=><rule>+...` 复合命令；`matched_rule` 为空、含 `|`（同级 ASK 合并）、
  `external_paths` 非空、`ask_accesses` 非空、`risk_level=high`、`_FULL_ACCESS_PRESERVE_ASK_TOOLS`、
  显式 `rules` / builtin / `defaults.*` / 未知来源一律返回 False（fail-closed）。本仓 `PermissionResult`
  暂无 `ask_accesses` / `risk_level` 字段，按 duck typing 读取，上游补字段后自动生效。
- `reject_unattended_ask(...)`：输出审计日志
  `[permission.unattended.reject] session_id=%s tool=%s matched_rule=%s reason=%s args=%s`；参数摘要
  `json.dumps(..., ensure_ascii=False)[:200]`，不可序列化记 `<unserializable>`。

`_request_permission_confirmation` 在企业版下的分支顺序：

- `unattended = is_cron or is_cron_execution_session(session_id) or is_cron_execution_session(host_session_id)`，
  `full_access = get_session_authorization_mode(host_session_id or session_id) == "full_access"`；
- `unattended or full_access` 且 `is_routine_session_ask` → 返回
  `PermissionConfirmResponse(approved=True, auto_confirm=False, persist_allow=False, feedback="")`：
  每次调用独立放行、不生成审批卡、不写授权记忆；
- `unattended and not is_cron` 的红线 → `reject_unattended_ask` + 返回 `None`（rail 以
  `[PERMISSION_DENIED] ... (Hosted permission request failed)` 拒绝）；
- `is_cron` 的红线交给下方既有 A4P 分支：有效 cron intent token 仍可放行，否则
  `_reject_cron_unattended` 在企业版审计 + `None`，标准版沿用 `[A4P_CRON_SCOPE_DENIED]` 回包。
- 交互会话 `full_access` 的红线继续沿原通道返回 `"interrupt"`，用户仍可确认。

**标准版隔离**：`is_enterprise()` 为假时不进入该分支，定时任务会话保持原有 `"interrupt"` / A4P 行为。

### 6. 定时任务无人值守派生（企业版）

- **判定来源**：`common.cron_session.is_cron_execution_session`（`cron_*` 与 `__cron___*`），与仓库既有判定同源；不新增 ContextVar。
- **常规工具放行**：`should_relax_tools_for_session` 对企业版定时任务会话启用与 `full_access` 相同的宿主豁免；
  会话级 ``rm`` 规则由 `should_append_enterprise_session_rules` 覆盖所有企业版会话，
  不登记会话授权模式、不写文件——授权模式 RPC 对这类会话仍按 `default` 处理。
- **红线非交互拒绝**：见 §5；审计日志对应实际被拦的调用，`matched_rule` 为空时审计为 `None`。
  本仓无 hosted 父卡路径；子 Agent 的 cron 身份由宿主请求会话（`host_session_id`）经 `is_cron_execution_session` 识别，不依赖工具协程自身的 session_id。
- **标准版隔离**：`is_enterprise()` 为假时定时任务会话保持原有 `"interrupt"` 行为。

### 7. 前端

- `chatConfig.tsx` 新增 `ENTERPRISE_PERMISSION_OPTIONS`：过滤开源版独有的 `automatic`（智能审批）档，只保留
  `default` / `full_access`，并改用企业版文案键（"默认权限" / "会话级全量授权"）。
- `InputArea.tsx`：企业版在所有会话（含团队模式）展示会话授权模式选择器，开源版沿用"团队模式不展示"的既有行为；
  企业版档位不按 mode 过滤。`localStorage` 按用户 / 群组 / 机器人隔离保存上次选择，**只作为新建会话的默认值**。
  `enterNewConversation` 通过 `resolveEnterprisePermissionForNewConversation(偏好, 内存态)` 复位 UI：只取偏好，
  不继承上一会话 GET 写入的服务端模式（进入 `full_access` 既有会话不会回写偏好）。
- **以后端为准**：切换会话（`performSessionRestore`）与 sessionId effect 兜底路径都先拉取 GET；拉取完成前与失败时
  显示"权限模式未知"，点击选择器即重试，不再静默显示为"默认权限"。
- **在途请求顺序守卫**（`features/enterprisePermission/enterprisePermissionState.ts`，纯逻辑可单测）：每轮加载 / 设置前
  `invalidate()` 取票据，响应返回后校验"票据未被更新一轮作废 ∧ 响应所属会话仍是当前会话"，否则丢弃。
- **设置失败兜底**：切换档位先乐观更新，set 失败且回滚仍有效时恢复 previous 并提示；新建会话只在当前偏好为
  `full_access` 时调用 set（`default` 不写占位文件），且在发送首条消息前完成；失败时 GET 回查以服务端为准回填。
- `PermissionWarningDialog` 新增 `enterprise` 属性：企业版展示"会话级全量授权"文案与仍会拦截的高危操作清单
  （`chat.config.permission.enterpriseWarning.*`），开源版文案不变。zh / en 文案同变更集交付。

## 源仓 S_29 不变量对照

| 源仓 | 本仓落地 | 说明 |
|---|---|---|
| N1 取值与版本门控 | 等价（本仓 N1） | 非企业版 set 抛错、resolve 恒 `unset`、不启用宿主豁免 |
| N2 真实配置与常规 ASK 宿主豁免 | 等价（本仓 N2） | 不改写 `tools` / `defaults` / guards；宿主按 `matched_rule` 单次放行 |
| N3 会话级补齐规则 | 等价（本仓 N3） | 规则 `tools` 用 category `["shell"]`，因本仓引擎按 category 展开 |
| N4 持久化真值与原子写 | 等价（本仓 N4） | — |
| N5 失败回滚 | 等价（本仓 N5） | — |
| N6 解析每次 stat 复核 | 等价（本仓 N6） | — |
| N7 撤销语义 | 等价（本仓 N7） | 入口名 `clear_session_authorization_modes` |
| N8 cron 派生不登记模式 | 等价（本仓 N8） | 本仓 cron 判定额外覆盖 `__cron___*` 前缀 |
| N9 cron 红线永不挂起（含子 Agent） | **部分实现**（本仓 N9） | 宿主路径等价；本仓无 `subagent_permission_rail.py`（Skill 子 Agent 独立 rail），该路径不适用 |
| N10 网关身份三元组形状 | **由网关现有转发保证** | 外部 `agent-gateway` 包；其转发入口统一附带连接级路由身份，配套 MR 只登记方法与路由 |
| N11 前端以后端为准 | 等价（本仓 N11） | — |
| N12 可信租户会话根贯穿 RPC 与执行 | **不适用** | 本仓无 `TenantAgentPool` / `resolve_tenant_sessions_dir`；会话根统一由 `get_agent_sessions_dir()` 解析，无跨租户根参数 |
| N13 跨根缓存隔离 | **不适用** | 同上；本仓内存态键为 `session_id` |

## 与源仓的实现偏差

| 项 | 源仓 | 本仓 | 原因 |
|---|---|---|---|
| 授权模式实现位置 | `permissions/config_loader.py` | 独立模块 `permissions/session_authorization.py` | 本仓无 config_loader 的 overlay 合并入口 |
| 投影接入点 | `merge_session_permissions_overlay` | `permission_compose.compose_host_effective_permissions` → `_apply_session_authorization_relaxation`（tools 合并后） | 本仓权限配置在合成链路中动态生成 |
| ASK 分类依据 | `PermissionResult` 自带 `ask_accesses` / `risk_level`；仅接受 `tools.*` / `fallback(no_config)` | 无这两个字段，按 duck typing 读取；额外接受 `default` 与 `tiered_policy:shell_subcommands:` 复合命令 | 本仓引擎的 `matched_rule` 形态与 agent_shield 不同，需覆盖本仓实际返回值 |
| 风险信号兜底 | `ask_accesses` / `risk_level` | 另检查 `external_paths` 非空与 `matched_rule` 含 ` \| `（同级 ASK 合并） | 本仓 `PermissionResult` 有 `external_paths`；合并来源会掩盖守卫 |
| 会话级规则 `tools` | 具体工具名 | `["shell"]`（category） | 本仓引擎按 `categories.shell` 展开，写工具名不命中 |
| 撤销入口 | `clear_session_permissions_overlay(sid)` 由会话清理链路调用 | `clear_session_authorization_modes(sid)` 已提供但**未接入**会话生命周期 | 本仓会话删除 / 归档走 `SessionArchiveService` 目录整体移动（`os.replace`），授权文件随目录迁移：归档期间解析为 `unset`，取消归档后 stat 变化重新水合恢复；内存缓存以会话 ID 为键、上限 4096 淘汰 |
| 无 `PERMISSIONS_SESSION_ID` 上下文回退 | `resolve(session_id=None)` 取上下文变量 | 返回 `("default", "unset")` | 本仓合成链路始终显式传入 `session_id` |
| 非字符串 `mode` | 集合成员判断抛 `TypeError` → `INTERNAL_ERROR` | 先做 `isinstance(mode, str)` 收口 → `BAD_REQUEST` | 健壮性修正，不让类型错误伪装成服务端故障 |
| Skill 子 Agent rail | `subagent_permission_rail.py` 在 Future 登记前裁决 cron 常规 / 红线 | **未移植** | 本仓无该 rail；cron 子 Agent 仍走宿主确认回调路径 |
| 租户会话根 | `sessions_root` 贯穿 RPC 与执行（N12 / N13） | **未移植** | 本仓无租户池与多租户会话根概念，单根解析 |
| 前端档位集合 | 二档选择器 | 过滤 `automatic`；企业版团队模式也展示选择器 | 本仓开源版存在第三档且团队模式原不展示 |
| 网关转发 | `_forward_permissions_to_agent` 三元组透传 + `http_routes/mapped.py` | **由 agent-gateway 仓的配套 MR 交付** | 位于外部 `agent-gateway` 包，本仓无源码 |
| harness / docs `AGENTS.md` 规约索引 | 更新 S_01~S_29 索引 | 不适用 | 本仓无 `agents/harness/AGENTS.md` 与 `harness/docs/specs/`，规约统一放 `.agents/agent-docs/specs/` |

## 沿用的设计取舍（拒绝的方案）

| 方案 | 拒绝原因 |
|---|---|
| 改写 `tools` 的 ask 基线（`f3a38c7d` 旧方案） | 引擎丢失真实 ASK 命中来源，管理员 `rules` / 内置高危 / guard 与常规 `tools.bash` 无法区分，红线被一并放宽；`185c8af` 已废弃 |
| `defaults: {"*": "allow"}` 投影 | tool baseline 优先于 defaults，`tools.bash: ask` 配置形态下对 bash 完全无效 |
| 把授权模式写进 `metadata.json` | 跨进程"读缓存 → 整份回写"路径会冲掉或复活授权态 |
| 定时任务用 `metadata.cron` 绑定新的权限 ContextVar | 需改运行时上下文 token 与收尾 reset，且 harness 层需反向依赖 server.runtime；`cron_` 前缀已是既有无人值守判定 |
| 定时任务命中 ASK 时返回 `"interrupt"` | 无人应答审批卡，任务永久挂起 |
| 宿主豁免所有 `tools.*` ASK | `_FULL_ACCESS_PRESERVE_ASK_TOOLS` 可执行任意命令，必须保留确认 |
| 会话级规则锚定命令结尾 | `rm -rf build dist`、`rm -rf build 2>&1` 等尾部形态会漏判 |
| 非企业版会话 GET 失败时回落显示"默认权限" | 后端可能仍是完全授权，UI 与实际判定不一致；改为未知态 + 提示 + 重试 |
| 新建会话无论偏好都写 set | `default` 等价未设置，改为仅 `full_access` 写入 |

## 遗留事项

| 项 | 说明 |
|---|---|
| 网关转发（agent-gateway 配套 MR） | 两个方法的北向路由、南向映射与转发登记在 agent-gateway 仓提交。网关现有转发入口已统一附带连接级路由身份（`user_id` 顶层、`group_id` / `bot_id` 在 `metadata.routing`），无需单独透传。网关 MR 合入并更新本仓钉版之前，企业版 HTTP 页面读取不到授权模式，也无法切换 |
| Skill 子 Agent rail 未移植 | 本仓无 `subagent_permission_rail.py`；若后续引入独立 Skill 子 Agent 审批 rail，需在 Future 登记前复用 `permission_runtime.is_routine_session_ask` / `reject_unattended_ask` 裁决 cron |
| 租户会话根未移植 | 本仓无租户池；若后续引入多租户会话根，需按 `(root, session_id)` 隔离内存态并让 RPC 与执行期共用同一根 |
| 撤销入口未接线 | `clear_session_authorization_modes(sid)` 当前无生产调用方；现有归档 / 取消归档语义已能保证一致性（见偏差表），若后续引入"彻底删除会话目录"或会话 ID 复用，需在删除链路接入该入口 |
| 红线边界文档 | 官方"完全授权仍会确认的操作"清单需按真实边界核对：内置规则覆盖面、HighRiskCommand 组件无内置模式、DeletionGuard 仅在软删除开启且达批量阈值时生效、`rm -r build`（仅 `-r`）与上游内置规则同口径不在覆盖内 |
| 多实例实时一致性 | stat 复核在下一次权限解析时生效，不做跨进程通知 |
| 前端交互测试 | 响应解析与顺序守卫有 `node --test` 单测；`App.tsx` 的 effect / 回滚交互依赖 `tsc` 与人工验证 |

## 验证

本机（Windows，Python 3.13）pytest 需设置 `JIUWENSWARM_DATA_LAYOUT=legacy` 以跳过数据根布局迁移（本机无符号链接权限）。

- `tests/unit_tests/agents/harness/common/rails/permissions/test_session_authorization.py`：
  合成投影（不改写 `tools` / allow / ask / deny、仅追加规则、规则 `tools == ["shell"]`、非企业版忽略授权文件、
  缓存上限淘汰、路径安全）；持久化（独立文件、重启水合、`metadata.json` 回写免疫、非法 / 损坏文件、落盘失败回滚、
  会话不存在、`clear` 单会话撤销 / 整体保留磁盘、多实例感知、fsync、并发）；HTTP 路由
  （`REST_ROUTES` / `declared_http_routes()` / 前端 ROUTES 正则双向比对）；RPC（E2A 信封真实链路、归属不一致 /
  三元组匹配 / 非法 mode / 会话不存在 / 非企业 / 落盘失败）；handler（不 reload、失败不 reload）。
- `tests/unit_tests/agents/harness/common/rails/permissions/test_permission_runtime.py`：常规 / 复合 / `default` /
  `fallback(no_config)` 判定；红线（rules / builtin / defaults / `|` / preserve / None）；guard / risk 信号；
  None result；审计摘要与 `<unserializable>`。
- `tests/unit_tests/agents/harness/common/rails/permissions/test_full_access_integration.py`：真实
  `PermissionEngine` 下的端到端断言——`tools` 未放宽、规则 `["shell"]` 命中 `session_rm_delete`（含单纯
  `rm xxx`）、default 同样追加规则、常规 `npm test` 为 ASK 且可单次放行、`mcp_exec_command` 仍 ask、
  管理员 deny 规则仍 DENY、compose 不改输入。
- `tests/unit_tests/agentserver/test_interrupt_helpers.py`：常规 ASK 单次放行（full_access / cron ×
  `tools.bash` / `tools.write_file` / fallback）、full_access 红线仍 interrupt、cron 红线 `None` + 审计、
  default 模式仍 interrupt；定时任务无人值守拒绝（两种前缀）、标准版隔离、交互会话仍弹卡。
- `tests/unit_tests/server/test_handler_dispatch_agents.py`：两个新方法进入权限方法集合。
- 前端：`npm run test:enterprise-permission-state`（响应解析与在途请求顺序守卫）、`npm run test:i18n-locales`、
  `tsc --noEmit -p tsconfig.json` 全量类型检查。

结果（2026-12-14，`session_rm_delete` 修订后本机）：

- 定向：`test_full_access_integration.py` **24 passed**；
  `test_session_authorization.py` + `test_permission_runtime.py` **81 passed**
  （含 `rm file.txt` / default 与 full_access 均追加规则 / 切回 default 仍保留规则）。

结果（2026-12-10，本机）：

- 定向：`test_session_authorization.py` + `test_permission_runtime.py` + `test_full_access_integration.py` +
  `test_interrupt_helpers.py` 合计 **208 passed / 1 skipped**（符号链接目录用例按设计在无权限环境跳过）；
  `test_a4p_cron_permission.py` + `test_a4p_cron_rail_registration.py` + `test_handler_dispatch_agents.py`
  合计 **87 passed**。
- 前端：`test:enterprise-permission-state` **8/8**（含「新建会话只用本地偏好、不继承上一会话服务端模式」）、
  `test:i18n-locales` **7/7**。
- 回归（最终代码）：`tests/unit_tests/agentserver/permissions` + `tests/unit_tests/agents/harness/common/rails/permissions`
  合计 **2175 passed / 30 skipped**；另有 45 failed / 31 errors，全部位于本次未修改的文件
  （`test_shared_remember_chain.py` 27、`test_permission_storage_transaction.py` 18、`test_path_guard_exemptions.py` 14、
  `test_code_smart_f01.py` 7、`test_reviewer_local_audit.py` 5、`test_native_path_alignment.py` 2、
  `test_auto_reviewer.py` / `test_reviewer_locations.py` / `test_tool_decision_facts.py` 各 1）。失败 / 错误用例集合与
  `git archive HEAD` 导出的干净树在同一环境、同一命令下的结果逐用例一致（76/76），原因均为环境限制：沙箱禁止写
  `%LOCALAPPDATA%\WorkSwarm`（`PermissionError`）、无符号链接权限（WinError 1314）、PowerShell 解析内置 `rg` 路径失败、
  Windows 路径分隔符与 POSIX 断言不一致。
- 扩大范围回归（改写注释之前的一轮，另含 `test_cron_skip_permission_interrupt_rail.py`、`test_agentserver_cli_commands.py`、
  `test_expert_http_edition.py`、`test_pod_rest_map.py`、`test_permission_catalog.py`）：失败 / 错误集合与干净树同样逐用例一致
  （85/85）。之后仅改写注释与 docstring，并由上面的最终代码回归覆盖。本次改动未引入回归。

## 2026-12-30 变基到最新 develop

原 MR !12168 的提交 `356d81a416` 基于 2026-12-17 的 develop。本次把它变基到 `da1bee8acb`（保留原作者署名），
并做了以下适配：

- 冲突解决：
  - `interrupt_helpers.py`：develop 已把 A4P 预授权分支限定为 `ACTION_SCOPE_POLICY` 内的工具，
    并把「定时任务不进入交互审批」的检查移到该分支之外。变基后保留 develop 的分支结构，
    企业版的常规 ASK 放行与定时任务拒绝逻辑位于其前，三处定时任务拒绝改用 `_reject_cron_unattended`。
  - `App.tsx`：develop 在新建会话时向 `resetNewConversationRuntime` 传入 `moaModelEnabled`；
    保留该参数，并接上企业版授权模式的复位。
  - `InputArea.tsx`：保留 develop 新增的团队档位回退值 `firstTeamPermission`。
  - `tests/unit_tests/runtime/test_runtime_service.py`：原 MR 只调整了等待超时，
    develop 之后已把同一用例改得更稳定，本文件采用 develop 的版本。
- 变基后的修正：
  - `App.tsx` 中 `Permission` 类型 develop 已经导入，去掉了原 MR 的重复导入。
  - 个人版在 PTC 模式下只展示「完全访问权限」，这条规则被原 MR 的选择器改写覆盖，已恢复。
- 文档：按 develop 现行约定把本记录移到 `feature-impl/`，补充设计
  [D-20261230-1526-enterprise-session-authorization-mode](../designs/active/D_20261230_1526_enterprise-session-authorization-mode/design.md)；
  索引只登记本记录与规约 `S_01_session-authorization-mode` 自身的条目。
- 租户会话根（更正上表「不适用 / 未移植」的表述）：最新 develop 的 `get_agent_sessions_dir()`
  按请求绑定的租户解析会话目录，授权文件随之落在对应租户的目录下。内存态仍以 `session_id` 为键，
  但每次解析都会与该目录下授权文件的状态比对，不一致时重新读取，所以不同租户的同名会话不会共用授权。
  这依赖工具执行任务继承请求的租户上下文，与本仓既有会话读写的前提相同。

验证（2026-12-30，Windows、Python 3.11.4，develop `da1bee8acb` 加本次改动）：

- 定向：`test_session_authorization.py` 55 通过；`test_full_access_integration.py`、
  `test_permission_runtime.py` 与 `test_interrupt_helpers.py` 合计 162 通过；
  `test_handler_dispatch_agents.py`、`test_moa_reference_stream.py` 与 `test_permission_compose_p1.py` 合计 86 通过。
- 回归：`tests/unit_tests/agentserver/permissions`、`tests/unit_tests/gateway`、
  `tests/unit_tests/agents/harness/common/rails` 与 `tests/unit_tests/server` 共 8519 通过，
  另有 125 项失败、19 项错误。在相同环境下对干净的 develop 重跑这些失败所在的文件，
  失败与错误逐用例一致；有两项在并行运行时偶发失败，单独重跑后在两侧均通过。原因都是本机环境限制。
- 前端：`tsc --noEmit` 通过；`test:enterprise-permission-state` 8 通过，
  `test:permission-profiles` 4 通过，`test:i18n-locales` 10 通过；
  `test:input-area-permission-merge` 190 通过、2 失败，这 2 项在干净的 develop 上同样失败。
- 未执行：企业版多租户与网关链路的页面联调。本机无法运行该链路，需要在测试环境验证
  「经网关切换档位后，首条消息按所选模式执行」。
