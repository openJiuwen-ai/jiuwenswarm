# F_04 企业版会话权限模式：默认权限 / 完全授权

## 元信息

| 项 | 值 |
|---|---|
| 类型 | feature |
| 编号 / slug | F_04 / enterprise-session-permission-mode |
| 日期 | 2026-12-05（2026-12-14 修订：任意 `rm` 会话级确认） |
| 范围 | `jiuwenswarm/agents/harness/common/rails/permissions/`（授权模式存储 / 持久化 / overlay 投影 / RPC / ASK 共用判据）、`jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py`（full_access / cron 宿主裁决）、`common/rails/subagent_permission_rail.py`（Skill 子 Agent 无人值守工具裁决）、gateway `app_web_handlers.py`（身份三元组透传）、web 前端（`App.tsx` / `ChatPanel` / `InputArea` / i18n） |
| 关联 spec | [[S_29]]（本特性建立的契约：会话授权模式与 cron 无人值守派生） |
| 关联仓 | agent-security（零改动）、agent-core（零改动） |
| 前序 | F_02（总开关关闭时 always_on 组件仍判定）、F_03（team 链路恒装配） |
| 测试基线 | 见文末"验证" |

## 动机

企业版用户在长会话中反复确认常规工具（bash / write_file 等）的权限卡，体验割裂；
而同一会话内确实存在"本次会话内常规操作免确认、红线操作仍确认"的合理诉求。
同时，企业定时任务（`cron_` 前缀会话）运行期间无人值守：若照常弹出审批卡，
首个需要确认的工具就会让任务**永久挂起**（客户现场实际痛点）。

本特性首版合入后，按 PR !11673 的检视意见（HTTP 链路、tools 基线、持久化、cron 无人值守、
测试盲区）做了一轮修复。2026-12-08 进一步以方案 B 替换改写工具配置的方案 A：
管理员配置保持真实，常规 ASK 改由宿主确认回调单次豁免，相关历史与拒绝理由见文末。
同日补齐 cron 子 Agent：通用 hosted 父卡与 Skill 子 Agent 独立 Future 均不再等待无人应答的
父会话；普通交互式子 Agent 与标准版审批行为保持原样。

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

### 2. full_access 的真实配置与宿主豁免

`merge_session_permissions_overlay` 不改写 `tools` / `defaults` / `approval_overrides` / 各 guard 配置；
管理员配置与技能 / 命令审批 overlay 按原义进入引擎。引擎命中常规工具基线时保留真实
`PermissionResult(permission=ASK, matched_rule="tools.<tool>")`，随后由
`_request_permission_confirmation` 裁决：

- 仅 `matched_rule` 为 `tools.*` 或 `tiered_policy:fallback(no_config)` 的常规基线 ASK，
  返回 `PermissionConfirmResponse(approved=True, auto_confirm=False, persist_allow=False, feedback="")`。
  每次调用独立放行，不生成审批卡、不写自动允许记忆，也不污染管理员配置；
- `_FULL_ACCESS_PRESERVE_ASK_TOOLS`（mcp_exec_command / create_terminal / acp_chat /
  skill_acceleration_exec）即使命中 `tools.*` 仍保持审批；
- `deny` 在引擎层直接拒绝；显式 rules / builtin / shell 结构 / `defaults.*` / 未知来源
  不因 full_access 豁免，交互会话仍进入审批；
- 多组件 ASK 合并可能把 `matched_rule` 显示为 `tools.read_file`，因此非空 `ask_accesses`
  或 `risk_level=high` 必须独立阻止豁免。

选择宿主单次豁免而不是改写 `defaults`：agent_shield 判定序为
`approval → rules → tool baseline → defaults → ASK`，`defaults` 放行会被 `tools` 表项压回 ASK。
也不再把 `tools.ask` 投影为 `allow`：那会丢失常规基线与红线的真实来源，且普通 `bash` 命令会
在 shell 结构 / high-risk 守卫执行前被放行。

### 3. 会话级补齐规则：任意 `rm` 删除确认

出厂 yaml 以 `tools.bash: allow` + `shell_ask_rm`（`rm *`）让**默认权限**对任意 `rm`
弹窗。完全授权宿主会单次放行常规 `tools.*` 基线 ASK；若管理员去掉 `shell_ask_rm`，
或零规则配置下只有 `tools.bash: ask`，则 `rm file` / `rm -f` / `rm -r` 会变成常规基线被
放行。`full_access` 与 cron 派生都通过 `_add_full_access_session_rules` 追加
`session_rm_delete`（`action=ask`，按 id 幂等）：

- 覆盖任意带参数的 `rm`（`rm file`、`rm -f`、`rm -r`、`rm -rf build` 等），含多目标、
  `--`、`$VAR`、重定向与复合命令；
- `rm` 可出现在空白或 `;&|()` 之后（`sudo rm`、`cd x && rm` 同样命中；未加引号的
  `echo rm file` 也会多问一次——宁可多问，不可漏问）；裸 `rm` 无参数不命中；
- 合并时移除旧 id `session_relative_recursive_delete`（仅递归裸相对目标的窄规则）；
- 不 deny：交互会话仍可确认；cron 无人值守由 §5 非交互拒绝处理。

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
- **常规工具放行**：`merge_session_permissions_overlay` 对企业版 `cron_` 会话只追加与
  `full_access` 相同的会话级规则；宿主确认回调复用 §2 的常规基线 ASK 单次豁免。
  不登记会话授权模式、不写 overlay——授权模式 RPC 对 cron 会话仍按 `default` 处理。
- **红线非交互拒绝**：`_request_permission_confirmation` 在企业版 `cron_` 会话命中非豁免 ASK 时
  直接返回 `None`（rail 以 `[PERMISSION_DENIED] ... (Hosted permission request failed)` 拒绝
  工具调用），不返回 `"interrupt"`、不写自动允许记忆；同时记录审计日志
  `[permission.unattended.reject] session_id= tool= matched_rule= reason= args=`。
- **子 Agent 覆盖**：原实现先处理 hosted 父卡，且子 Agent 的 `ctx.session` 可能是自己的会话，
  因而子任务会绕过 cron 分支、等待无人应答的父卡。现改为：通用 rail 在父卡前以
  `resolve_subagent_permission_parent_session` 的真实父会话判定 cron；Skill 子 Agent 不经过
  该宿主回调，单独在 `SubagentPermissionRail._resolve_ask` 登记 Future 前按 wiring 绑定的可信
  主会话 ID 走同一规则。两条路径共用 `permission_runtime.is_routine_session_ask` 与
  `reject_unattended_ask`，常规基线直接单次批准，红线立即拒绝并记录审计。
- **不扩大范围**：非 cron 交互父会话仍走原父卡 / Future；标准版 cron 子 Agent 不变。
  Skill 加载委托审批不是工具权限 ASK，未借此次改动自动放行。
- **标准版隔离**：`is_enterprise()` 为假时 cron 会话保持原有 `"interrupt"` 行为。

### 6. 前端

- `PermissionSelector` 复用二档形态；`localStorage` 按用户 / 群组 / 机器人隔离保存上次选择，
  **只作为新建会话的默认值**，不作为已存在会话的状态来源。
- **以后端为准**：切换会话（`performSessionRestore`）与未经恢复流程进入会话的路径
  （首屏直开、浏览器前进 / 后退，由 sessionId effect 兜底）都拉取 GET；拉取完成前
  与拉取失败时显示"权限模式未知"，点击选择器即重试，不再静默显示为"默认权限"。
  恢复流程先同步目标会话 ref、`activeSessionId` 与未知态，再后台发起 GET，不等待权限响应；
  该请求不得阻塞视图切换或后续恢复队列（2026-12-10 修复原串行等待）。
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
| P0 tools 基线压过 defaults | 不再投影改写 `tools` / `defaults`；引擎保留真实 `tools.*` ASK，宿主仅对常规基线单次放行（§2） |
| P1 模式无持久化 | 会话目录独立文件 + 原子写 + stat 复核 + clear 撤销 + 失败回滚（§1） |
| P2 cron 无人值守挂起 | 常规基线 ASK 单次放行 + 红线 ASK 非交互拒绝 + 审计日志（§5）；子 Agent 的父卡 / Future 两条路径同样覆盖 |
| cron 子 Agent 绕过无人值守分支 | 以真实父会话 / 绑定主会话识别 cron，先于父卡和 Future 审批；共用基线判据与审计，交互式 / 标准版不变 |
| P2 零规则 / 无 `shell_ask_rm` 时任意 `rm` 在 full_access 被宿主放行 | 会话级 `session_rm_delete`（§3）；默认权限仍靠出厂 `shell_ask_rm` |
| 测试盲区 | http 链路、真实 shipped YAML 引擎与 `resolve_interrupt`、宿主回调红线、重启 / 多实例持久化用例已补（见"验证"） |
| 恢复路径等待权限 GET | 先同步目标会话 ref / `activeSessionId` 与未知态，再后台 GET；以现有票据 + 会话守卫丢弃过期响应，恢复队列不再被权限请求阻塞 |

## 拒绝的方案

| 方案 | 拒绝原因 |
|---|---|
| 方案 A：`tools.ask → allow` 投影 | 引擎在工具基线处直接放行，既丢失真实 ASK 来源，也绕过仍需生效的 shell 结构 / high-risk 守卫；已由方案 B 的真实配置 + 宿主单次豁免替代 |
| `defaults: {"*": "allow"}` 投影 | 判定序中 tool baseline 优先于 defaults，`tools.bash: ask` 配置形态下对 bash 完全无效 |
| 把授权模式写进 `metadata.json` | Gateway 与 AgentServer 跨进程，metadata.json 有多条"读缓存→整份回写"路径，会冲掉或复活授权态 |
| cron 用 `metadata.cron` 绑定新的权限 ContextVar | 需改 `_RuntimeCronContextTokens` 与收尾 reset，且 harness 层需反向依赖 server.runtime；`cron_` 前缀已是仓库既有的无人值守判定 |
| cron 红线 ASK 返回 `"interrupt"` | 无人应答审批卡，任务永久挂起；常规基线 ASK 则单次放行 |
| 只移动通用宿主的分支顺序 | Skill 子 Agent 有独立 `SubagentPermissionRail` / Future 审批，不调用通用宿主回调；必须两处共用同一判据 |
| 会话级规则锚定命令结尾（`\s*$`） | `rm -rf build dist`、`rm -rf build 2>&1` 等尾部形态会漏判；改为不锚定结尾，带路径标记的目标与内置规则同时命中（同为 ASK，结果不变） |
| 非企业版会话 GET 失败时回落显示"默认权限" | 后端可能仍是完全授权，UI 与实际判定不一致；改为未知态 + 提示 + 重试 |
| 新建会话无论偏好都写 set | `default` 等价未设置，每个新会话都落一个占位文件且多一次失败面；改为仅 `full_access` 写入 |

## 不变量

本特性的契约不变量 N1–N11 归档在 [[S_29]]，此处仅列最高优先级的四条：

- `tools` / `defaults` / `approval_overrides` / 各 guard 配置保持真实；只有 `matched_rule` 为
  `tools.*` 或 shell 无配置 fallback 的常规 ASK 可在宿主单次放行，且不写自动允许记忆；
- `_FULL_ACCESS_PRESERVE_ASK_TOOLS`、显式 rules / builtin / guards / shell 结构 / `defaults.*` /
  未知来源仍审批；非空 `ask_accesses` 或 `risk_level=high` 即使基线命中也不得豁免；
- 企业版 `cron_` 会话及其子 Agent 的红线 ASK 永不返回 `"interrupt"` 或等待父卡 / Future，永不写自动允许记忆；标准版 cron 会话行为不变；
- 授权模式持久化失败时内存态必须回滚到落盘结果，RPC 必须明确失败；
- 网关透传的会话身份三元组形状固定为 `user_id` 顶层 + `group_id` / `bot_id` 在 `metadata.routing`，
  且不来源于 `params`。

## 遗留事项

| 项 | 说明 |
|---|---|
| 红线边界文档 | 官方"完全授权仍会确认的操作"清单需按真实边界重写：内置规则的覆盖面、HighRiskCommand 组件无内置模式（需客户配置 `high_risk_command.patterns`）、DeletionGuard 仅在软删除开启且达批量阈值时生效；任意 `rm` 已由会话级 `session_rm_delete` + 出厂 `shell_ask_rm` 覆盖。属文档工作，不在本特性范围 |
| 多实例实时一致性 | stat 复核在下一次权限解析时生效，不做跨进程通知；其它实例撤销后，本进程最多沿用至下一次解析 |
| 前端交互测试 | 响应解析与顺序守卫有 `node --test` 单测；`App.tsx` 的 effect / 回滚交互依赖 `tsc` 与人工验证，未引入 React 组件测试框架 |
| cron 端到端定时运行 | 本次以真实宿主回调和独立子 rail 的可控审批入口回归验证；未启动真实 cron 调度器或真实模型执行 |

## 验证

- `tests/unit_tests/agents/harness/common/rails/permissions/test_full_access_mode.py`
  （`TestFullAccessMode` 真实配置与 `bash: ask` 引擎 ASK；`TestSessionAuthorizationModePersistence`
  持久化 / stat 复核 / 撤销 / 原子写；`TestSessionAuthorizationModeHttpRoutes` http 路由与
  前后端比对；`TestSessionAuthorizationModeRpc` 身份校验）
- `tests/unit_tests/agents/harness/common/rails/permissions/test_full_access_integration.py`
  （真实 shipped YAML 引擎与 `PermissionInterruptRail.resolve_interrupt`：常规放行 / 红线审批 / deny、
  会话级任意 `rm` 命中 / 不过度匹配 / 旧规则 id 升级、default 恢复审批；2026-12-14 与
  `test_full_access_mode.py` 合计 69 passed）
- `tests/unit_tests/agentserver/test_interrupt_helpers.py`
  （full_access / cron 常规基线单次放行、多类红线审批、cron 红线拒绝与审计、标准版隔离、
  cron 子 Agent 不等待父卡、普通父会话保持父卡）
- `tests/unit_tests/agentserver/test_subagent_permission_no_nested_rail.py`
  （Skill 子 Agent cron 常规 / 红线不登记 Future；高风险、敏感访问与任意命令工具
  即使命中基线也拒绝；标准版与交互式父会话仍走审批；标准版 cron 通用子 Agent 仍走父卡）
- `tests/unit_tests/agentserver/test_subagent_skill_authorization_config.py`（授权 wiring 装配）
- `tests/unit_tests/agentserver/test_w3_callback_fail_closed.py`（真实工具回调失败关闭与工具体不执行）
- 上述六件合并回归：111 passed（Windows / Python 3.11.4，2026-12-08）。
  随后按权限宿主、两条子 Agent 链路和真实引擎分组复验：106 passed + 44 passed，
  均通过；覆盖 cron 子 Agent 的基线 / 红线、审计、交互式与标准版兼容。
- `tests/unit_tests/test_app_web_handlers.py`（`permissions_session_mode` 身份三元组透传）
- 前端：`jiuwenswarm/channels/web/frontend` 下 `npm run test:enterprise-permission-state`
  （响应解析、在途请求顺序守卫与恢复路径不等待权限 GET，8 例）与 `npx tsc --noEmit -p .`
  （2026-12-10 均通过）。
