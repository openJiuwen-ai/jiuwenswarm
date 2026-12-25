# B_07 · chat.file 历史落盘补租户 sessions 根

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_07 / send-file-history-tenant-root |
| 修复日期 | 2026-12-15 |
| 关联缺陷 | issue #6584 |
| 关联模块 | `agent_adapter/interface_deep.py`、`agents/harness/common/tools/send_file_to_user.py`、`skill_turbo/executor.py` |
| 关联规约 | [S_13 · 请求上下文与工具](../../../common/docs/specs/S_13_request-context-and-tools.md) |

## 现象与根因

会话在 agent 回复「成功发送 N 个文件」后，文件卡**偶尔不出现，刷新后必然消失**。

投递本身是成功的：`send_file_to_user` 工具返回成功，`PushRegistry` 记录该帧
`delivered=2`。异常只在落盘位置——某个会话共 198 条事件，**197 条在
`sessions/agent_office/`，唯独 `chat.file` 那一条在 `sessions/agent_default/`**。
`history.get` 按真实会话目录查询（按 `event_type == 'chat.file'` 且
`session_id` 匹配过滤），记录在错目录就永远读不到，刷新后文件卡无法恢复。

根因是 `send_file_to_user` 写 `chat.file` 历史时**没有传 `sessions_root`**，
`append_history_record` 于是回退到 `get_agent_sessions_dir()` 的**进程默认租户**。

工具层为什么拿不到租户：租户根由适配层用 ContextVar 绑定，但原生交互模式下
回合任务**不继承请求任务的上下文**；`send_file_to_user` 因此只能看到进程默认值。
适配层对同类问题已有设施（`set_send_file_request_context` 会把路由镜像进运行时
session），只是**没有携带租户根**。

适配层自身的 `_append_history_record` 是有租户感知的（会从 `_sessions_dir` 或
`_sessions_dir_for_request(request)` 补齐）；本缺陷发生在**工具层绕过该封装、
直接调用底层函数**的路径上。

## 修复与接口契约

租户 sessions 根随请求路由上下文下发，写历史时显式传入：

1. `SendFileRoute` 增加 `sessions_root`；`set_send_file_request_context()` 接收该
   参数，并**同时写进运行时 session 镜像**——原生交互模式下回合任务不继承请求任务的
   ContextVar，租户根不跟着镜像会在读取侧重新丢失。镜像有两处读者：回合收尾的系统
   直发（`send_files_directly`）与**工具执行主路径（`_resolve_route`，见第 4 条）**。
2. 适配层 `_resolve_tenant_sessions_root(request)` 按三级来源解析，优先级对齐链路上
   既有的其它事实源：
   - **仅在请求确实携带租户三元组时**才走 `resolve_tenant_sessions_dir(...)`
     （`TenantAgentPool.extract_ids`）——与团队流 `process_team_message_stream`
     **同源**，也是唯一跟随团队/项目 workspace 的分支。
     该门控不可省略：`extract_ids` 把缺失字段**归一为 `"default"`**，而
     `resolve_tenant_agent_root_dir` 只在三个参数**全为 None** 时才读 bound agent
     root。若对无三元组的请求照常解析，就会把 `chat.file` **显式写进 default 租户**，
     而该轮其余事件走 `get_agent_sessions_dir()` 的 bound root —— 正是本缺陷要消灭的
     分裂形态，且比修复前更差。实现为 `_request_carries_tenant_triple()`。
   - `_user_workspace_dir / get_agent_sessions_relative_dir()`——与 facade
     `_sessions_dir` 推导同构。注意该字段**不是构造函数参数**（`__init__` 只接
     `workspace_dir/agent_id/service_id`），由 `AgentManager` 在为 `TenantAgentPool`
     创建的 manager 上 `setattr` 注入，再经 `_build_session_adapter` ->
     `copy_tenant_env_bindings_from` 传给会话级适配器；裸 `object.__new__` 构造时为
     `None`，此时落到下一级。
   - `Path(self._workspace_dir).parent / "sessions"`——本文件对预热/独立调用方的
     既有约定。
3. `skill_turbo/executor.py` 的绑定点（第四条生产调用点）传入
   `_resolve_skill_turbo_sessions_root()` 与 `session=`：前者给租户根，后者把路由写进
   运行时 session 镜像。
   **parent session 的绑定责任不在 executor**——由
   `stream_event_rail.before_tool_call` 在**每次工具调用前**经
   `context_binding.bind_skill_turbo_context(parent_session=execution_session)` 完成
   （`execution_session` 先做 `_parent` 解包，并与已存在的 parent session 做
   `skill_state_identity` 对齐），`context_binding` 内部的 `set_subagent_parent_session`
   负责真正绑定与配对 reset。
   **不要在 executor 里再做回合级 `set_subagent_parent_session(session)`**：那会让每次
   skill_turbo 执行都多出一个 parent session，改变镜像回退的可见性语义。该 helper 在
   **未绑租户时返回 `None`**（而非 `default` 租户路径）——
   `resolve_tenant_sessions_dir()` 无参调用会经 `_effective_workspace_key(None)`
   回退 `"default"`，直接违反本文件「`None` = 租户未知」的契约。
4. **工具执行主路径 `_resolve_route()` 的镜像回退**：`ctx` 取不到 `sessions_root` 时
   （原生交互模式下工具执行时 ContextVar 已不可见），经 `_mirror_route_from_session()`
   用 `get_subagent_parent_session()` 读回合运行时 session 的同一份路由镜像，再复用
   既有的 `_send_file_route_from_session()` 取值。两级都无时仍返回 `None`。
   该分支不可省略：首版本地实测仍写 `agent_default` 即因缺少它——`send_file`
   执行时 `ctx` 为空、`sessions_root=None`，退回进程默认租户。

**只有三级来源全部缺失时才返回 `None`**，此时保持历史回退
（`get_agent_sessions_dir()`）。`None` 语义是「租户未知」，**绝不能被当作
「default 租户」**——冒充 default 正是本缺陷的成因。

字段与协议版本不变：`append_history_record` 只多用一个既有可选参数，历史记录
schema 无变更；`chat.file` 的消费侧契约
（`system_info{type:'send_file_ready'}`、富块构建、历史恢复过滤）不变，仅修正落盘目录。

## 回归证据

`tests/unit_tests/test_send_file_history_tenant_root.py`，17 项：

| 分组 | 覆盖 |
|---|---|
| 落盘 | chat.file 写历史带租户根；未绑定时保持 `None` 不冒充 default |
| 解析 | ContextVar → `SendFileRoute`；session 镜像携带租户根 |
| 镜像回退 | **ContextVar 丢失时 `_resolve_route` 回退运行时 session 镜像**（`test_route_falls_back_to_session_mirror_when_contextvar_lost`）；**ContextVar 与镜像双级都缺失时保持 `None`、不冒充默认租户**（`test_route_returns_none_when_neither_context_nor_mirror_has_root`） |
| 适配层 | 工作区推导；**请求三元组优先于实例工作区**；**请求无三元组时不得解析成 default 租户**（`test_request_without_tenant_triple_never_resolves_default_tenant`）；`_user_workspace_dir` 缺失时按 `_workspace_dir` 兜底；三级全缺失才 `None` |
| skill_turbo | 绑定辅助函数可解析、不抛异常；**未绑租户时返回 `None`**；**绑定时返回 `/agent/sessions`**；**绑定点写 session 镜像** |
| 契约 | **所有生产 `set_send_file_request_context` 调用点都带 `sessions_root`** |

**先红后绿**：stash 掉修复后前 4 项全部失败
（`TypeError: set_send_file_request_context() got an unexpected keyword argument 'sessions_root'`），
恢复后全绿。镜像回退分支单独验证：去掉回退后
`test_route_falls_back_to_session_mirror_when_contextvar_lost` 失败
（`sessions_root=None`），加回后全绿。租户门控与 helper 契约单独验证：去掉门控/
helper 修正后分别为
`assert WindowsPath('.../agent_default/agent/sessions') == .../agent_office/...` 与
`assert ... == None` 失败，修复后通过。

用例清单与 `pytest --collect-only` 计数一致（`collected 17 items`）。

回归对照（`tests/unit_tests/agentserver` 全量，修复前/后各跑一遍）：

```
基线（无修复）: 8787 passed, 16 failed
修复后        : 8786 passed, 17 failed
```

差异仅 1 项 `test_facade_mode_compatibility::test_resume_reaches_paused_owner_stream`，
已确认为**既有 flaky**：单独连跑 3 次得到「2 过 1 败」，且在**基线代码上表现完全一致**，
属 resume 模块、与文件路径无关。其余 16 项基线失败在修复后同样存在（环境相关既有问题）。

定向套件 60 项通过（含 `test_send_file_route_isolation` / `test_send_file_session_dedup` /
`test_send_file_obs_download` / `test_send_file_direct_delivery` /
`test_deep_adapter_tool_ownership`）。

### 二次返修：ContextVar 在工具执行时已丢失

首版本地实测仍写 `agent_default`，根因是**租户根只写进请求级 ContextVar**，而原生
交互模式下工具执行时的回合任务**不继承请求任务上下文**（`set_send_file_request_context`
的既有注释即描述该限制）。工具主路径 `_resolve_route()` 只读 ContextVar，**不回退
session 镜像**（镜像回退此前只存在于 `send_files_directly`），于是 `send_file` 执行
时 `ctx` 为空、`sessions_root=None`，退回进程默认租户。

修复：`_resolve_route()` 在 ContextVar 未取到 `sessions_root` 时，回退读运行时
session 的同一份路由镜像（新增 `_mirror_route_from_session()`，经
`get_subagent_parent_session()` 取回合 session）。两级都无时仍返回 `None`。

新增 2 例覆盖该路径（`test_route_falls_back_to_session_mirror_when_contextvar_lost` /
`test_route_returns_none_when_neither_context_nor_mirror_has_root`）；加上后续门控与
skill_turbo 用例，本文件共 17 例。
先红后绿：去掉镜像回退后前者失败（`sessions_root=None`），加回后通过。

### 三次返修：`context_vars` 存在重复实现，绑定与读取分属两个 ContextVar

`skill_turbo` 相关回归（`test_batch_finish_parity` / `test_execution_contract_requests`
共 6 例）暴露出更隐蔽的一层：`agents/harness/common/tools/subagent_executor/context_vars.py`
**自己定义了一份** `set_send_file_request_context`，签名无 `sessions_root`、也不写
session 镜像，且持有**另一个同名 `ContextVar`**。而 `skill_turbo/executor.py` 导入的
正是这一份（不是 `send_file_to_user.py` 里的真实现），后果是：

- `sessions_root` 被静默丢弃（报 `unexpected keyword argument 'sessions_root'`）；
- 即便补上参数，绑定与工具读取仍落在**两个不同的 ContextVar** 上，租户根照旧丢失。

修复：`context_vars.py` 的 `set/get/reset_send_file_request_context` 改为**委托**
`send_file_to_user` 的唯一实现（延迟导入避免模块环），删除重复的 `ContextVar`，并留注释
禁止再引入第二份。

同时移除 `executor` 中的回合级 `set_subagent_parent_session(session)` 与配对 reset：
`context_binding`（经 `stream_event_rail.before_tool_call` 按每次工具调用）已负责该绑定，
重复绑定会让每次 skill_turbo 执行多出一个 parent session，改变镜像回退的可见性语义
（表现为 `delivery_confirmed=True` 但 `task_progress.task_complete=False`）。

回归：`tests/unit_tests/server/runtime/skill_turbo` 全目录 **1172 passed**（修复前 6 failed）。

## 复现与验证

修复前本地数据目录中已存在同形态的分裂会话，可作对照基线：

```
[service_default/agent_default]  事件总数=1    chat.file=1     ← 旧 bug 的落点
[service_default/agent_office]   事件总数=352  chat.file=0     ← 真实租户
session_id = officeclaw_4ffb7514de2b06b03183b2ad
```

触发（必须真正走到 `send_file_to_user`，且**必须点一次审批**——原缺陷发生在审批
中断后的续跑段）：让 agent 生成一个 docx 并交付，然后按 F5 刷新。修复后
`chat.file` 应出现在 `agent_office` 对应会话的 `history.json` 中，`agent_default`
下不再出现该会话目录。

### 修复后实测（通过）

```
SESSION officeclaw_0668de729c679d40e9f4f8e9
  [agent_office]  events=135  chat.file=1   个人简历.docx (14225B)
  [agent_default] <absent>

SESSION officeclaw_ace9f2ac9df8f216e710be39
  [agent_office]  events=151  chat.file=1   测试-验证.docx (12207B)
  [agent_default] <absent>
```

`chat.file` 在历史中的位置正确（夹在 `chat.tool_update` 与 `chat.tool_result` 之间，
与工具执行时序吻合），文件 name/size/mime 均完整。

### 修复后实测：skill_turbo 路径（通过）

上述两例走的是 `send_file_to_user` **直调**路径（工具清单中没有
`skill_acceleration_exec`）。另单独开启 `docx-craft/turbo/meta.json` 的
`enable_turbo=true` 后验证 turbo 路径（`pptx-craft` / `xlsx-craft` 仍为 `false`，
日志相应出现 `skip turbo-disabled skill`）：

```
SESSION officeclaw_4fe3f586f031b92fc90916c7
  工具: ask_user x1, skill_acceleration_exec x1, bash x5, read_file x2, send_file_to_user x1
  args: {"skill": "docx-craft", "accelerator": "__full__", ...}
  回执: p7_delivery: delivery_status=ok, send_file_status=sent, task_completed=True

  [agent_office]  events=51  chat.file=1   通用体例正式会议纪要（含待填占位符）.docx (10785B)
  [agent_default] <absent>
```

即 **turbo 内部流水线发出的 `chat.file` 同样落在真实租户**，不只是直调路径。
该轮日志中 `unexpected keyword argument 'sessions_root'` 计数为 **0**，可作为"进程是否
加载了修复版"的探针。

**踩坑记录**：前两轮本地验证"看似失败"其实是**进程仍持有旧模块**。Python 不会热重载
已 import 的模块，改完代码必须重启引擎；判定当前进程加载的是哪版，可看日志中
`send_file_to_user:<行号>`——原始版 488、首版 502、含镜像回退版 524。后续新增类成员会
再移动行号，故以 `unexpected keyword` 告警是否出现为准更稳。

## 遗留项

**实时文件卡是否出现不在本修复范围**。实时链路还取决于 Relay 侧：

1. 连接层若在 `chat.file` 到达前已注销请求队列，帧会落到 `unknown/expired request` 被丢弃；
2. web 侧 `useAgentMessages` 的 `finalizedInvocations` 守卫可静默丢弃迟到的交付帧。

这两条需在 relay-claw 侧另修。

**已取得实证**（修复后同一批验证的 Relay API 日志，两会话均命中）：

```
07:55:43.554 lvl=30 jiuwen file frame received               sid=ace9f2ac...
07:55:43.559 lvl=40 jiuwen frame for unknown/expired request sid=ace9f2ac...   ← 5ms 后丢弃
07:56:07.906 lvl=40 jiuwen frame for unknown/expired request sid=0668de72...
07:56:07.906 lvl=30 jiuwen file frame received               sid=0668de72...
```

同一帧、同一 `requestId`，先通过队列随即被判过期，对应 Relay 连接层
`unknown/expired request` 分支。**影响**：不刷新时文件卡可能不出现；刷新后因历史已
落对租户，卡片可恢复——这正说明本修复与实时丢帧是两条独立链路。

本修复独立可合：历史记录落对租户后，F5 恢复链路即已打通。
