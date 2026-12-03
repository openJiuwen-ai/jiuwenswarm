# F_04 企业版会话权限模式：默认权限 / 完全授权

## 元信息

| 项 | 值 |
|---|---|
| 类型 | feature |
| 编号 / slug | F_04 / enterprise-session-permission-mode |
| 日期 | 2026-12-05 |
| 范围 | `jiuwenswarm/agents/harness/common/rails/permissions/`（授权模式存储 / 持久化 / overlay 投影 / RPC）、`common/rails/interrupt/interrupt_helpers.py`（cron 无人值守拒绝）、gateway `app_web_handlers.py`（身份三元组透传）、web 前端（`App.tsx` / `ChatPanel` / `InputArea` / i18n） |
| 关联 spec | [[S_27]]（本特性建立的契约：会话授权模式与 cron 无人值守派生） |
| 关联仓 | agent-security（零改动）、agent-core（零改动） |
| 前序 | F_02（总开关关闭时 always_on 组件仍判定）、F_03（team 链路恒装配） |
| 测试基线 | 见文末"验证" |

## 动机

企业版用户在长会话中反复确认常规工具（bash / write_file 等）的权限卡，体验割裂；
而同一会话内确实存在"本次会话内常规操作免确认、红线操作仍确认"的合理诉求。
同时，企业定时任务（`cron_` 前缀会话）运行期间无人值守：若照常弹出审批卡，
首个需要确认的工具就会让任务**永久挂起**（客户现场实际痛点）。

本特性首版合入后，按 PR !11673 的检视意见（HTTP 链路、tools 基线、持久化、cron 无人值守、
测试盲区）做了一轮修复，决策与拒绝的方案合并记录在本文。

## 设计

### 1. 会话授权模式（default / full_access）

- 存储于 `config_loader.py`：内存字典 + 会话目录独立文件
  `permissions_authorization.json` 双写，供 AgentServer 重启 / Pod 漂移后恢复。
  不写入 `metadata.json`——该文件有多条"读进程内缓存→整份回写"的跨进程路径，
  独立文件可免疫旧缓存冲掉授权态或复活已撤销的 `full_access`。
- 落盘为原子写：临时文件 `flush` + `fsync` → `os.replace`（Windows / NFS 瞬时占用的
  `PermissionError` 有界重试 6 次）→ POSIX 目录 `fsync`；仅会话已存在时写入。
- `set_session_authorization_mode` 返回是否成功持久化；失败时按落盘结果回滚内存态，
  RPC 以 `INTERNAL_ERROR` 失败，避免"前端显示默认、当前进程仍按完全授权执行"。
- `resolve_session_authorization_mode` 返回 `(mode, source)`，`source` 取
  `memory | metadata | unset`，供前端区分"未设置"与"已恢复"。每次解析先 stat 持久化
  文件比对 `(st_mtime_ns, st_size)`：其它实例改写 / 删除后，下一次解析即以磁盘为准
  重新水合，不让本进程的水合缓存永远沿用陈旧状态。
- `clear_session_permissions_overlay(sid)` 同时删除持久化文件（撤销），无参整体清理只清内存。

### 2. full_access 的投影边界

`merge_session_permissions_overlay` 仅放宽 `tools` 中 `ask` 级别的常规工具基线
（`ask` → `allow`，支持 `"ask"` 与 `{"*": "ask"}` 两种写法）：

- `allow` / `deny` 原样保留；
- `_FULL_ACCESS_PRESERVE_ASK_TOOLS`（mcp_exec_command / create_terminal / acp_chat /
  skill_acceleration_exec——可执行任意命令或驱动外部 Agent）保持 `ask`；
- `defaults` / `rules` / `approval_overrides` / 各 guard 配置一律不改写；
  引擎内各安全组件独立评估并取最严结果。

选择"投影 tools 基线"而非 `defaults: {"*": "allow"}`：agent_shield 判定序为
`approval → rules → tool baseline → defaults → ASK`，`defaults` 放行会被
`tools` 表项压回 ASK；直接放宽 tool baseline 才能覆盖 `tools.bash: ask` 的常见配置形态。

### 3. 会话级补齐规则：裸相对路径递归删除

放宽 bash 基线后，内置 `shell_fs_recursive_or_forced_delete` 只覆盖绝对路径 / 通配符 /
`~` / `$HOME` / `.` 前缀形态，`rm -rf build` 这类裸相对目标会直通放行。`full_access` 与
cron 派生都通过 `_add_full_access_session_rules` 追加 `session_relative_recursive_delete`
（`action=ask`，按 id 幂等，不覆盖管理员同 id 规则）：

- 覆盖 `rm` + 递归 / 强制标志 + 至少一个不以 `/`、`\`、`~`、`*` 开头的目标；
  允许 `--` 结束选项、多个目标、`$VAR` 目标、`2>&1` 等尾部重定向与复合命令
  （引擎按子命令候选分别判定）；
- 边界与标志语法同内置规则：`rm` 可出现在空白或 `;&|()` 之后（`sudo rm`、
  `cd x && rm` 同样命中，代价是 `echo rm -rf build` 这类未加引号的文本也会多问一次——
  宁可多问，不可漏问）；短标志需同时含 r 与 f，或 `--recursive` / `--force`；
- 不 deny：交互会话仍可由用户确认；cron 无人值守则由 §5 的非交互拒绝分支处理。

### 4. RPC 与传输

- `permissions.session.authorization_mode.get / set`，会话归属校验：`request.metadata`
  的顶层 `user_id` 与 `metadata.routing` 的 `group_id` / `bot_id` 必须与会话元数据一致。
- 网关 WS handler `_forward_permissions_to_agent` 透传**完整身份三元组**：`user_id` 在
  metadata 顶层、`group_id` / `bot_id` 在 `metadata.routing`（common 铁律）。
  只透传 `user_id` 会让 Agent 侧 group/bot 校验因 requested 为空而被跳过。
  三元组取连接级权威 `_web_routing`（WS 握手 / HTTP 头注入），不读 params。
- HTTP transport：前端 `webHttpClient.ts` ROUTES（`GET` / `POST`
  `/permissions/session-authorization-mode`）与网关 `http_routes/mapped.py` 必须逐项一致，
  否则企业版 http 模式下功能整体不可用（`METHOD_NOT_FOUND` 本地抛出，请求不发）。
- 响应：GET 返回 `{mode, source}`；set 成功返回 `{mode, persisted: true}`，落盘失败返回
  `INTERNAL_ERROR`。

### 5. cron 无人值守派生（企业版）

- **判定来源**：`session_id.startswith("cron_")`，与仓库既有
  `agent_manager._is_cron_session_request` 等判定同源；不新增 ContextVar。
- **常规工具放行**：`merge_session_permissions_overlay` 对企业版 `cron_` 会话派生与
  `full_access` 相同的 tools 放宽（`_relax_tools_for_full_access`）与会话级规则，
  不登记会话授权模式、不写 overlay——授权模式 RPC 对 cron 会话仍按 `default` 处理。
- **红线非交互拒绝**：`_request_permission_confirmation` 在企业版 `cron_` 会话命中 ASK 时
  直接返回 `None`（rail 以 `[PERMISSION_DENIED] ... (Hosted permission request failed)` 拒绝
  工具调用），不返回 `"interrupt"`、不写自动允许记忆；同时记录审计日志
  `[permission.unattended.reject] session_id= tool= matched_rule= reason= args=`。
  Hosted 子代理父卡路径（`parent_session is not None`）在无人值守分支之前处理，不受影响。
- **标准版隔离**：`is_enterprise()` 为假时 cron 会话保持原有 `"interrupt"` 行为。

### 6. 前端

- `PermissionSelector` 复用二档形态；`localStorage` 按用户 / 群组 / 机器人隔离保存上次选择，
  **只作为新建会话的默认值**，不作为已存在会话的状态来源。
- **以后端为准**：切换会话（`performSessionRestore`）与未经恢复流程进入会话的路径
  （首屏直开、浏览器前进 / 后退，由 sessionId effect 兜底）都先拉取 GET；拉取完成前
  与拉取失败时显示"权限模式未知"，点击选择器即重试，不再静默显示为"默认权限"。
- **在途请求顺序守卫**（`features/enterprisePermission/enterprisePermissionState.ts`，
  纯逻辑可单测）：每轮加载 / 设置前 `invalidate()` 取票据，响应返回后校验"票据未被更新
  一轮作废 ∧ 响应所属会话仍是当前会话"，否则丢弃——旧会话的 GET 晚到不会覆盖新会话，
  早于新一轮 set 的失败回滚不会撤销新设置。
- **设置失败兜底**：切换档位先乐观更新，set 失败且回滚仍有效时恢复 previous 并提示；
  新建会话只在当前偏好为 `full_access` 时调用 set（`default` 不写占位文件），且在发送
  首条消息前完成；失败时 GET 回查以服务端为准回填，仍失败则进入未知态。

## 检视意见处理记录

| 检视项 | 处理 |
|---|---|
| P0 HTTP 路由缺失（ROUTES / mapped / set 无兜底 / 无链路用例） | 路由两件套已随首版补齐；本次补 set 失败回滚与提示、前端 ROUTES 与网关 mapped 的逐项比对用例 |
| P0 tools 基线压过 defaults | 首版已改为投影 tools 的 ask 基线；本次修正 `test_full_access_relaxes_only_ask_tool_baselines` 以锁定该形态 |
| P1 模式无持久化 | 会话目录独立文件 + 原子写 + stat 复核 + clear 撤销 + 失败回滚（§1） |
| P2 cron 无人值守挂起 | `cron_` 前缀派生放宽 + 命中 ASK 非交互拒绝 + 审计日志（§5） |
| P2 零规则 `rm -rf build` 直通 | 会话级补齐规则（§3） |
| 测试盲区 | http 链路用例、`bash: ask` 形态、重启 / 多实例持久化用例、零规则红线断言均已补（见"验证"） |

## 拒绝的方案

| 方案 | 拒绝原因 |
|---|---|
| `defaults: {"*": "allow"}` 投影 | 判定序中 tool baseline 优先于 defaults，`tools.bash: ask` 配置形态下对 bash 完全无效 |
| 把授权模式写进 `metadata.json` | Gateway 与 AgentServer 跨进程，metadata.json 有多条"读缓存→整份回写"路径，会冲掉或复活授权态 |
| cron 用 `metadata.cron` 绑定新的权限 ContextVar | 需改 `_RuntimeCronContextTokens` 与收尾 reset，且 harness 层需反向依赖 server.runtime；`cron_` 前缀已是仓库既有的无人值守判定 |
| cron 命中 ASK 时返回 `"interrupt"` | 无人应答审批卡，任务永久挂起 |
| 会话级规则锚定命令结尾（`\s*$`） | `rm -rf build dist`、`rm -rf build 2>&1` 等尾部形态会漏判；改为不锚定结尾，带路径标记的目标与内置规则同时命中（同为 ASK，结果不变） |
| 非企业版会话 GET 失败时回落显示"默认权限" | 后端可能仍是完全授权，UI 与实际判定不一致；改为未知态 + 提示 + 重试 |
| 新建会话无论偏好都写 set | `default` 等价未设置，每个新会话都落一个占位文件且多一次失败面；改为仅 `full_access` 写入 |

## 不变量

本特性的契约不变量 N1–N11 归档在 [[S_27]]，此处仅列最高优先级的四条：

- 授权模式与 cron 派生都只改写 `tools` 中 `ask` 级别的常规工具基线；`deny`、
  `_FULL_ACCESS_PRESERVE_ASK_TOOLS`、`defaults`、`rules`、各 guard 配置不变；
- 企业版 `cron_` 会话的 ASK 永不返回 `"interrupt"`，永不写自动允许记忆；标准版 cron 会话行为不变；
- 授权模式持久化失败时内存态必须回滚到落盘结果，RPC 必须明确失败；
- 网关透传的会话身份三元组形状固定为 `user_id` 顶层 + `group_id` / `bot_id` 在 `metadata.routing`，
  且不来源于 `params`。

## 遗留事项

| 项 | 说明 |
|---|---|
| 红线边界文档 | 官方"完全授权仍会确认的操作"清单需按真实边界重写：内置规则的覆盖面、HighRiskCommand 组件无内置模式（需客户配置 `high_risk_command.patterns`）、DeletionGuard 仅在软删除开启且达批量阈值时生效、`rm -r build`（仅 `-r`）与上游内置规则同口径不在覆盖内。属文档工作，不在本特性范围 |
| 多实例实时一致性 | stat 复核在下一次权限解析时生效，不做跨进程通知；其它实例撤销后，本进程最多沿用至下一次解析 |
| 前端交互测试 | 响应解析与顺序守卫有 `node --test` 单测；`App.tsx` 的 effect / 回滚交互依赖 `tsc` 与人工验证，未引入 React 组件测试框架 |

## 验证

- `tests/unit_tests/agents/harness/common/rails/permissions/test_full_access_mode.py`
  （`TestFullAccessMode` 投影边界与 `bash: ask` 形态；`TestSessionAuthorizationModePersistence`
  持久化 / stat 复核 / 撤销 / 原子写；`TestSessionAuthorizationModeHttpRoutes` http 路由与
  前后端比对；`TestSessionAuthorizationModeRpc` 身份校验）
- `tests/unit_tests/agents/harness/common/rails/permissions/test_full_access_integration.py`
  （零规则红线、会话级规则命中与不过度匹配、管理员规则仍生效）
- `tests/unit_tests/agentserver/test_interrupt_helpers.py`（cron 无人值守拒绝 / 标准版隔离）
- `tests/unit_tests/test_app_web_handlers.py`（`permissions_session_mode` 身份三元组透传）
- 前端：`jiuwenswarm/channels/web/frontend` 下 `npm run test:enterprise-permission-state`
  （响应解析与在途请求顺序守卫 7 例）与 `npx tsc --noEmit -p .`
