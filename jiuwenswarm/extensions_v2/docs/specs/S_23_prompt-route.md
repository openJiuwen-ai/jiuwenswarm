# `prompt.route` Web 提示路由规约

## 元信息

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | S_23 / prompt-route |
| 关联模块 | `jiuwenswarm/extensions_v2/`；`server/runtime/session/`；`server/worker/`；`runtime/` |
| 最近一次修订日期 | 2026-12-10 |
| 关联 feature | [F_37_prompt-route.md](../features/F_37_prompt-route.md) |
| 设计依据 | [内置事件开发指南](../designs/builtin-event-development-guide.md)、[S_20 prompt.context](S_20_prompt-context.md) |

本规约定义 AgentServer 在 Web `chat.send` 运行前触发的 `prompt.route` 事件：输入输出模型、触发范围、宿主事实、
结果处理和失败边界。模式切换本身的规则（可见性、绑定执行者、忙碌、Team Plan 证明、历史记录）沿用
`AgentRuntime.switch_session_mode`，本规约不重复定义。

## 1. 范围、术语与适用条件

### 1.1 责任范围

- **本规约管：** `prompt.route` 的事件载荷、调用作用域、EventBus 登记、AgentServer 触发位置与范围、宿主事实、
  keep/switch/deny 的处理和失败回退。
- **本规约不管：** 路由策略、扩展包访问外部服务、`mode.set` / `mode.get` 协议、页面行为、HTTP 聊天入口和非 Web 渠道。

### 1.2 术语与适用条件

- **路由（route）：** 规范模式名的第一段，本事件只处理 `agent` 与 `team`。
- **已存储模式：** 会话元数据中的 `mode`，经 `normalize_switchable_session_mode()` 规范化。
- **blocker：** 宿主判定的、本条提示不能切换路由的原因代码；空字符串表示可以切换。
- **调用作用域：** 宿主为一次触发绑定的 `PromptRouteInvocation`，持有原始输入、所属任务和是否仍然有效。
- 适用条件：AgentServer WebSocket Worker 分发的 Web `chat.send`，满足第 4.2 节的范围 gate。

### 1.3 复用与适配边界

| 既有能力 / 权威规约 | 复用的契约 | 本模块的适配责任 |
| --- | --- | --- |
| openjiuwen `ExtensionEventBus` | Event、Handler 链、validator、USER → BUILTIN → CORE 顺序、跳过失败 Handler | 定义事件类型和 keep CORE，使用已装配的同一 Bus |
| `AgentRuntime.switch_session_mode` | `mode.set` 的全部检查、CAS 提交、`session.mode_changed` 历史行 | 以触发前读到的已存储模式为预期值调用；传入本条提示的请求 ID |
| `prepare_team_plan_switch` | Team Plan 准入证明 | 目标为 Team Plan 时先取得证明 |
| `session.attach` 调用作用域 | ContextVar 绑定、`active` 与所属任务校验、独立任务限时 | 同样方式固定输入、限时输出 |

## 2. 数据结构与事实归属

### 2.1 对象与事实归属

| 对象 | 含义与作用域 | 事实权威 / 持有者 | 修改入口 |
| --- | --- | --- | --- |
| `PromptRouteInput` | 一次触发的完整输入 | AgentServer 宿主 | `build_prompt_route_input()` 构造；链内不可替换 |
| `PromptRouteResult` | 一次事件链的决定 | EventBus 最终返回值 | CORE 或 USER/BUILTIN Handler 返回 |
| `PromptRouteInvocation` | 一次触发的有效范围 | 宿主 | `dispatch_prompt_route()` 创建；超时或结束后失效 |
| 会话模式 | 会话元数据 `mode`、`mode_revision` | `switch_session_mode` | 仅在 `switch` 被接受时提交 |

### 2.2 关键字段

| 字段 | 类型 / 默认值 | 语义 | 约束 |
| --- | --- | --- | --- |
| `query` | `str`，必填 | 提示文字：请求参数 `query`、`content`、`message` 中第一个非空值 | 非空白字符串 |
| `requested_mode` | `str`，必填 | 请求携带的模式，已规范化 | `agent.*` 或 `team.*` 规范模式 |
| `stored_mode` | `str`，必填 | 会话已存储的模式，已规范化；不切换时提示按此路由运行 | `agent.*` 或 `team.*` 规范模式 |
| `blocker` | `str`，默认 `""` | 不能切换的原因，见第 2.4 节 | 空字符串或第 2.4 节的代码 |
| `first_prompt` | `bool`，默认 `False` | 会话还没有历史文件，即新会话的第一条提示 | 必须是 `bool` |
| `decision` | `str`，默认 `"keep"` | `keep`、`switch` 或 `deny` | 只能是三者之一 |
| `route` | `str | None`，默认 `None` | `switch` 的目标路由 | `switch` 时为 `agent` 或 `team`，其他决定为 `None` |
| `code` | `str | None`，默认 `None` | `deny` 的错误码 | `deny` 时匹配 `^[A-Z][A-Z0-9_]{0,63}$`，其他决定为 `None` |
| `message` | `str | None`，默认 `None` | `deny` 的说明，显示给用户 | `deny` 时去空白后长度 1～512，其他决定为 `None` |

### 2.3 SessionContext 元数据

Handler 通过 `ops.session_context` 读取：`session_id` 为请求的会话 ID，`cwd` 为 `None`（此时尚未解析工作目录）。
`metadata` 由 EventBus 冻结为只读映射：

| 键 | 类型 | 来源 | 语义 |
| --- | --- | --- | --- |
| `request_id` | `str` | `AgentRequest.request_id` | 本次 `chat.send` 的请求 ID；提示运行后也是其历史用户行的 `request_id` |
| `channel_id` | `str` | `AgentRequest.channel_id` | 请求渠道，当前恒为 `web` |
| `ui_language` | `str` | 请求参数 `ui_language` 规范化 | 页面界面语言 `zh` 或 `en`；请求未提供时为空字符串。扩展包可据此选择拒绝说明的语言 |

### 2.4 blocker 代码

宿主按下表顺序检查，返回第一个命中的代码：

| 代码 | 判定 | 含义 |
| --- | --- | --- |
| `enterprise` | 企业版 | 企业版在对话开始时固定模式 |
| `agent_group` | 元数据 `agent_group_name` 或 `team_group_identity` | 会话绑定智能体组 |
| `external_agent` | 元数据 `session_runtime_binding` | 会话绑定外部智能体 |
| `scheduled_task` | 元数据 `cron_id` | 定时任务会话 |
| `app_role` | 元数据 `execution_profile == "app_role"` | 应用角色会话 |
| `agent_group` | 请求参数 `agent_group_name` 非空 | 本条提示为会话绑定智能体组 |
| `agent_template` | 请求参数 `agent_template_name` 非空 | 本条提示选择了智能体（专家或外部智能体） |
| `expert_chat` | 定向专家对话；或请求模式、已存储模式之一为 Team，且提示以 `@成员`、`$成员` 或 `@all` 开头（与 Team 运行时的 `_is_member_addressed()` 判断相同） | 提示发给选定的成员，而不是整个 Team |
| `busy` | `session_mode_switch_busy_reason(..., ignore_request_id=本条请求)` 非空 | 会话还有其他执行中的工作 |

前五项与 `session_mode_switch_blocker()` / `switch_session_mode()` 的拒绝条件一致；其后三项是本条提示自身的选择，
宿主在运行提示时才会把它们写入元数据（发给成员的提示不写元数据，但同样只对 Team 有意义）。

## 3. 不变量

1. **PR-01 每条提示至多一次：** 每个适用的 `chat.send` 在运行前至多触发一次 `prompt.route`，早于模式结算、预热、
   自动 Team 绑定、定向专家判断和历史用户行。
2. **PR-02 keep CORE：** CORE 只返回 `PromptRouteResult()`（`keep`），不访问业务服务、不写状态、不调用
   `next_handler()`；没有扩展包时行为与未引入本事件时相同。
3. **PR-03 固定输入：** 链内只能传递宿主构造的原始输入；Handler 转发改过的输入时被跳过。
4. **PR-04 限时输出：** 只有在宿主调用作用域有效且位于宿主创建的任务内时，输出才合法；超时后的输出一律无效。
5. **PR-05 宿主检查为准：** `switch` 只通过 `switch_session_mode` 提交，以触发前读到的已存储模式为预期值；
   `mode.set` 的全部拒绝条件同样适用。`blocker` 非空或目标路由未变时不提交。
   Web 页面的无输入 Team 订阅（`attach_only`）在建立期间不计为挂起的聊天请求，不阻塞首条提示切换。实际运行的 Team 工作仍按原规则检查。
6. **PR-06 失败即保持：** Bus 不可用、宿主事实读取失败、超时（5 秒）、事件链异常、输出不合法、切换被拒绝，都按
   `keep` 继续运行提示；`CancelledError` 继续传播。
7. **PR-07 拒绝只结束本次请求：** `deny` 发送错误回复后结束本次请求；不写用户行或完成行，不改变会话模式。
8. **PR-08 切换可见：** 切换提交后，本条提示以提交后的模式运行；模式确实改变时向页面推送
   `{event_type: "session.updated", session_id, mode}`，历史中追加 `session.mode_changed`。页面能否据此更新模式开关，
   取决于 Gateway 是否转发 `mode`（见第 6 节）。
9. **PR-09 日志不含内容：** 宿主日志不记录提示文字和拒绝说明。可记录请求 ID、会话 ID、目标模式、blocker、错误码、
   拒绝原因和异常类型；宿主事实读取失败和切换异常附带堆栈。
10. **PR-10 Bus 唯一性：** 只使用 AgentServer 已装配的 Bus，不创建备用 Bus、Registry 或 Ops。
11. **PR-11 Team 回合由本条提示结束：** 请求模式为 Team、切换后不是 Team 的提示，其流在第一个结束流的事件
   （`is_complete` 为真）之前发送一次 `chat.processing_status {is_processing: false, is_complete: true}`；流本身已发送
   这样的回合结束时不重复，流没有结束事件就停止时在最后发送。Gateway 按页面发送时的模式把它登记为 Team 流，
   会话还有驻留的 Team 流时只放行带 `is_complete: true` 的回合结束。
12. **PR-12 等待期间可停止：** 等待 `prompt.route` 决定期间，本条提示登记为会话的流式任务：会话范围的取消
   （`chat.cancel` 的 intent 为 `cancel` 或 `supplement`，不带 `target_request_id`）取消它，提示不再运行。同一会话
   不带 `expected_execution_id` 的 steer / follow-up 输入先等这一决定，再登记为挂起请求，因此不计入切换的忙碌检查，
   并在提示开始运行后加入它。

## 4. 接口契约

### 4.1 共通前置与失败规则

`bootstrap.register_event_types()` 调用 `register_prompt_route_events(bus)` 完成登记，位置紧随 `prompt.context`。
本事件不增加 Ops。事件只由宿主触发：输入、输出 validator 都要求当前任务绑定了有效的 `PromptRouteInvocation`，
因此没有宿主作用域的 `bus.trigger()` 在校验初始输入时即失败。

### 4.2 `prompt.route`

- **入口与形态：** `Event("prompt.route", PromptRouteInput)`，由宿主在独立任务中
  `await ExtensionEventBus.trigger(event, SessionContext(...))`；SessionContext 见第 2.3 节。
- **调用方与位置：** `ExecutionRequests.dispatch_parsed_request()`，在 `begin_chat_request()` 和 V1 before-chat Hook 之后、
  其余请求处理之前，经 `_route_chat_prompt()` 进入。
- **范围 gate：** `jiuwenswarm.server.runtime.session.prompt_route.is_prompt_route_applicable()` 集中判断，全部满足才继续：
  1. `ReqMethod.CHAT_SEND`，`session_id` 为非空字符串；
  2. `channel_id` 属于 `MODE_SWITCH_CHANNELS`（Web）；
  3. 请求参数为字典，且不是 `is_supplement`、`attach_only`、群聊（`type == "group_chat"` 或非空 `group_id`）；
  4. 请求参数和请求元数据都没有定时任务的运行标记（字典类型的 `cron`）；同一会话里用户自己发的提示仍会触发，
     其 `blocker` 为 `scheduled_task`；
  5. `resolve_session_input_mode(params)` 为 `None`（steer、follow-up 以及 `input_mode` 与 `runtime_mode` 不一致的请求均旁路）；
  6. `mode` 不以 `auto_harness` 开头；
  7. `is_external_user_authored_dispatch()` 为真（排除内部和跨会话消息、Heartbeat、`log_as_user: false`、
     `attach_goal`、中断回答、`command.goal`、cron/heartbeat 渠道以及带 `source` 的请求）；
  8. 提示文字非空白。
- **宿主事实：** `build_prompt_route_input()` 在以下情况返回 `None`，不触发事件：请求模式或已存储模式不是可切换的
  Agent/Team 规范模式（`team.design` 也不触发）；会话元数据为空，或对该渠道和用户不可见。否则按第 2.4 节计算 `blocker`，`first_prompt` 为
  `not history_exists(session_id)`。
- **限时：** `PROMPT_ROUTE_TIMEOUT_SECONDS = 5.0`。超时后宿主使调用作用域失效、取消事件任务且不等待其退出，按
  `keep` 继续。
- **等待期间：** `_wait_for_prompt_route()` 把当前分发任务登记在 `_session_stream_tasks` 中，并记录会话有提示在等决定；
  等待结束（含取消）时撤销两者。
- **成功结果：** 合法的 `PromptRouteResult`；宿主在作用域外再次用 `valid_prompt_route_result()` 校验。

| 错误 / 边界条件 | 判定位置与时机 | 对外结果 | 状态与副作用 |
| --- | --- | --- | --- |
| 没有宿主作用域的触发 | EventBus 初始输入校验 | `trigger()` 抛错 | 无 |
| Handler 转发改过的输入 | EventBus 转发输入校验 | 跳过该 Handler | 链继续 |
| Handler 抛错或返回不合法组合 | EventBus Handler 调度 | 跳过该 Handler：它已调用下游时结果为下游的结果，否则链继续；没有其他 Handler 作出决定时为 CORE 的 `keep` | 无 |
| Bus 不可用 | `dispatch_prompt_route()` | `keep` | 不记录日志 |
| 宿主事实读取失败 | `_route_chat_prompt()` | `keep` | 记录日志（含堆栈） |
| 超过 5 秒 | `dispatch_prompt_route()` | `keep` | 作用域失效，事件任务被取消 |
| `switch` 被 `switch_session_mode` 或 Team Plan 证明拒绝 | `_switch_chat_prompt()` | `keep` | 记录错误码，会话模式不变 |
| 等待期间会话范围的取消 | `chat.cancel` 分支取消分发任务 | 本次请求结束，提示不运行 | 事件任务被取消；`end_chat_request` |
| 请求被取消 | 宿主任务 | `CancelledError` 传播 | 事件任务被取消 |

### 4.3 Handler 形态

```python
async def handler(event, ops, next_handler) -> PromptRouteResult:
    facts = event.event_input
    if facts.blocker:
        return await next_handler(event)          # 不能切换：交给下游，默认 keep
    route = await decide(facts.query)             # 扩展包自己的策略
    if route is None:
        return PromptRouteResult(decision="deny", code="MY_PACKAGE_UNAVAILABLE",
                                 message="路由服务不可用")
    return PromptRouteResult(decision="switch", route=route)
```

`switch` 的 `route` 与已存储路由相同时宿主按 `keep` 处理，因此 Handler 不必自己比较。拒绝的 `code` 应带扩展包自己
的前缀，避免与宿主错误码（如 `SESSION_BUSY`、`MODE_CONFLICT`）同名。

### 4.4 宿主结果处理

| 决定 | 前提 | 宿主动作 |
| --- | --- | --- |
| `keep` | — | 不做任何事，按原流程运行提示 |
| `switch` | `blocker` 为空，且 `route` 不同于已存储路由 | 目标模式 = `route` + 已存储模式的 work/code + 请求模式的计划状态（normal/plan）。在会话的模式锁内：`runtime.start()`；目标为 Team Plan 时 `prepare_team_plan_switch(..., ignore_request_id=请求 ID)`；`switch_session_mode(target_mode, expected_mode=stored_mode, ignore_request_id=请求 ID, recheck_team_plan=证明)`。成功后 `params["mode"]` 写为提交后的模式；请求模式为 Team 而提交后的模式不是 Team 时，登记本请求按 PR-11 结束 Team 回合；`changed` 时在锁外推送 `session.updated` |
| `switch` | `blocker` 非空 | 按 `keep` 处理并记录日志 |
| `switch` | 路由未变 | 按 `keep` 处理，不记录日志 |
| `deny` | — | 发送 `AgentResponse(ok=False, payload={"code": code, "error": message})`，结束本次请求；外层 `finally` 照常结束挂起请求 |

## 5. 状态与生命周期

### 5.1 状态定义与合法转移

| 源状态 | 触发操作 / 事件 | 执行方 | 目标状态 | 资源处置 |
| --- | --- | --- | --- | --- |
| 已登记挂起请求 | gate 或宿主事实不满足 | 宿主 | 原流程 | 无 |
| 已登记挂起请求 | 事件链返回 `keep`、超时或失败 | 宿主 | 原流程 | 作用域失效 |
| 已登记挂起请求 | `switch` 被接受 | 宿主 | 原流程（新模式） | 元数据 `mode`、`mode_revision` 更新；追加 `session.mode_changed`；推送 `session.updated` |
| 已登记挂起请求 | `switch` 被拒绝 | 宿主 | 原流程 | 无状态变化 |
| 已登记挂起请求 | `deny` | 宿主 | 请求结束 | 发送错误回复；`end_chat_request` |
| 已登记挂起请求（等待决定） | 会话范围的取消 | 宿主 | 请求结束 | 事件任务被取消；`end_chat_request` |
| 任意未完成状态 | 请求取消 | 上层任务 | 取消 | 事件任务被取消 |

### 5.2 资源与持久化生命周期

事件本身不持久化任何内容。只有被接受的切换写入会话元数据和历史，规则与 `mode.set` 相同。调用作用域只在一次触发
内有效。

### 5.3 跨接口运行流程

```text
chat.send (Web)
  → begin_chat_request / before-chat Hook
  → is_prompt_route_applicable → build_prompt_route_input
  → prompt.route（独立任务，5 秒）
  → keep：原流程
  → switch：模式锁内 switch_session_mode → params.mode → session.updated → 原流程
           （Team → 非 Team：流在结束事件之前补发 Team 回合结束）
  → deny：错误回复，请求结束
  → 等待期间页面停止：分发任务被取消，提示不运行
```

## 6. 适用限制与兼容性

- 只覆盖 AgentServer WebSocket Worker 的分发路径；`server/http_chat.py` 不触发本事件。
- Gateway 在转发 `chat.send` 前已回复页面 `accepted`，所以拒绝以终止性的 `chat.error` 送达，页面不恢复输入框文字。
- 页面要随切换更新模式开关，Gateway 必须把 `session.updated` 的 `mode` 转给页面。Swarm 当前锁定的 Gateway
  （`d9017d00`）在 Web 渠道把该帧裁成 `{session_id, content}`，丢弃 `mode`；需要 Gateway 把 `session.updated` 列入
  保留完整载荷的事件。没有这一改动时，切换照常提交、提示照常以新模式运行，但页面的模式开关停在旧模式，直到重新
  打开会话。
- 只含图片或视频、没有文字的提示不触发本事件。只含文档附件的提示会触发：页面为文档附件写入 `【上传文档】`
  文字块，它就是提示文字。
- 定时任务的运行不触发本事件（第 4.2 节第 4 项）。
- 不带 `expected_execution_id` 的 steer 等到决定后与提示各自继续；提示仍可能以毫秒之差晚于 steer 进入执行，与引入
  本事件前相同。
- 个人版 Team 模式下页面的停止以 intent `pause` 发出。暂停不取消会话的流式任务，因此不取消等待中的提示：它在决定后
  照常运行。
- `requires.host` 无法表达本事件；宿主缺少本事件时，处理它的扩展包在登记 Handler 时安装失败（`EXTENSION_LOAD_FAILED`）。
- `mode.set` 不传 `ignore_request_id`，行为不变。

## 7. 关联规约与验证索引

### 7.1 关联规约

- [F_37 prompt.route 特性设计](../features/F_37_prompt-route.md)：背景、取舍、实施影响和验证记录。
- [S_20 prompt.context](S_20_prompt-context.md)：同一条提示稍后触发的上下文事件。
- Web 会话模式切换：仓库 `.agents/agent-docs/features/F_20261116_1710_web-session-mode-switch.md`。

### 7.2 验证索引

- 事件模型、调用作用域、validator、CORE 和 Handler 链：`tests/unit_tests/extensions_v2/test_prompt_route.py`。
- 范围 gate、宿主事实、keep/switch/deny、超时与失败回退、Team Plan 证明、推送、提交时的忙碌与 CAS 检查、
  blocker 防护、Team 回合结束（PR-11）、等待期间的停止与 steer（PR-12）：
  `tests/unit_tests/runtime/test_session_mode_switch.py`。
