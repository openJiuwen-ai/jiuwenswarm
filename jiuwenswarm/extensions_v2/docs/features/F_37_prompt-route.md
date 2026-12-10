# `prompt.route` Web 提示路由事件设计方案

## 1. 元信息

| 项 | 值 |
| --- | --- |
| 建档日期 | 2026-12-09 |
| 范围 | JiuwenSwarm Extensions V2 的 `prompt.route` 事件：Web `chat.send` 运行前由扩展包保持、切换或拒绝本条提示的 Agent/Team 路由 |
| 方案成熟度 | 已确认；当前 worktree 已实现，验证结果见第 7 节 |
| 计划条目 | [EXTV2-36 / Web 提示路由 prompt.route 事件](../designs/extensions-v2-development-plan.md#extv2-36-web-提示路由-promptroute-事件) |
| 设计依据 | [S_23 prompt.route 规约](../specs/S_23_prompt-route.md)、[内置事件开发指南](../designs/builtin-event-development-guide.md)、[F_34 prompt.context](F_34_prompt-context.md) |
| 关联 feature | [F_34 prompt.context](F_34_prompt-context.md)（同为用户提示事件）；Web 会话模式切换见仓库 `.agents/agent-docs/features/F_20261116_1710_web-session-mode-switch.md` |
| 验证摘要 | 事件模型、宿主 gate、宿主事实、keep/switch/deny 三种结果、超时与失败回退、Team Plan 证明、`session.updated` 推送、Team 回合结束和等待期间的停止均有单元测试；另做了页面联调，见第 7 节 |

## 2. 背景、目标与范围

### 2.1 背景与问题

Web 会话可以在 Agent 与 Team 之间切换：页面用 `mode.set` 提交切换，服务端校验后写入会话元数据并在历史中追加
`session.mode_changed`。自动路由（例如按提示内容选择 Agent 或 Team 的扩展包）需要在**每条提示运行前**做同样的
决定，但 AgentServer 没有这样的扩展点：

- `prompt.context` 触发时模式已经结算，用户行也已写入历史，此时改变路由为时已晚。
- 扩展包没有提交模式切换的 Ops；即使有，提示自身已登记为执行中的请求，`mode.set` 的忙碌检查会拒绝它。
- 在 Gateway 的 `gateway.request` 中改写 `chat.send` 帧，只能改参数，不能可靠地提交切换，也拿不到会话的已存储模式和
  忙碌状态。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| Web 会话的普通提示，扩展包判断应换到另一路由 | 只能按已存储模式运行 | 扩展包返回 `switch`；宿主按 `mode.set` 的规则提交切换，提示在新模式下运行，页面收到带 `mode` 的 `session.updated`（需要 Gateway 转发 `mode`，见第 8 节） |
| 扩展包判断当前路由合适，或没有安装扩展包 | 按已存储模式运行 | 返回 `keep`（CORE 默认）；行为与没有本事件时相同 |
| 扩展包无法做出决定且不希望提示以错误模式运行（如路由服务出错） | 无入口 | 返回 `deny` 与错误码、说明；宿主以错误回复结束本次请求，不写历史 |
| 新会话的第一条提示 | 按已存储模式运行 | 同样触发；输入的 `first_prompt` 为 `true`，扩展包可跳过历史读取 |
| 会话绑定执行者、提示选择智能体、Team 中发给指定成员（`@成员`）、会话正忙或企业版 | 无入口 | 仍然触发，输入的 `blocker` 说明为何不能切换；宿主不会因 `switch` 提交切换 |
| 补充输入、steer、`attach_only` 订阅、群聊、中断回答、内部消息、定时任务的运行、非 Web 渠道 | 由专用路径处理 | 旁路，不触发本事件 |
| 等待决定期间用户点停止（intent `cancel`） | — | 提示不再运行 |

### 2.3 本次范围与非目标

- 本次包含：事件类型、输入输出模型、宿主调用作用域（固定输入、限时输出）、keep CORE、bootstrap 登记；AgentServer
  WebSocket 请求分发中的集中 gate、宿主事实、5 秒限时触发、三种结果的处理；切换复用 `switch_session_mode`，
  并让提示自身的挂起请求不计为忙碌（含 Team Plan 证明）；回归测试和用户文档。
- 本次不包含：路由策略本身（由扩展包实现）、路由服务访问、HTTP 聊天入口（`server/http_chat.py`）、TUI 和其他
  渠道、页面在拒绝后恢复输入框文字。页面随切换更新模式开关还需要 Gateway 的一处改动（第 8 节），不在本仓库。

## 3. 设计约束、假设与待决问题

- 事件归属 AgentServer，使用进程内已装配的唯一 `ExtensionEventBus`；Bus 不可用时等同 `keep`。
- 触发点必须早于所有依据请求模式做事的步骤：模式结算（`normalize_request`）、预热、自动 Team 绑定、定向专家判断、
  历史用户行。实际位置是 `ExecutionRequests.dispatch_parsed_request` 中 `begin_chat_request` 和 V1 before-chat Hook
  之后。
- 页面在发送第一条提示前先用 `session.create` 建立会话并写入模式，所以“没有已存储模式”不能标识第一条提示。
  宿主改用 `history_exists(session_id)`：第一条提示到达该位置时，新会话的 `history.jsonl` 尚不存在。
- Gateway 在把 `chat.send` 转给 AgentServer 之前已回复页面 `accepted`；因此拒绝只能以终止性的 `chat.error` 送达，
  页面不会把文字放回输入框。本期接受这一点，不改页面。
- 事件链的 Handler 可能访问外部路由服务。宿主必须限时，且超时后不能等待不肯退出的 Handler。
- Gateway 在收到 `chat.send` 时按页面发送的模式登记该流，之后不再改变。Team 模式的请求登记为 Team 流：会话还有驻留
  的 Team 流时，Gateway 扣下这个流普通的结束（`is_processing: false`），只放行带 `is_complete: true` 的回合结束。
- 等待决定可能持续数秒，比引入本事件前提示到达与进入执行之间的毫秒级间隔长得多；这段时间里提示还没有执行记录。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart TD
    A[Web chat.send 到达 AgentServer] --> B[begin_chat_request / before-chat Hook]
    B --> C{is_prompt_route_applicable}
    C -- 否 --> R[原有流程]
    C -- 是 --> D[build_prompt_route_input：已存储模式、blocker、first_prompt]
    D -- None --> R
    D --> E[prompt.route 事件链，限时 5 秒]
    E -- keep / 超时 / 失败 --> R
    E -- deny --> F[错误回复，结束本次请求]
    E -- switch --> G{blocker 为空且路由不同}
    G -- 否 --> R
    G -- 是 --> H[模式锁内 switch_session_mode]
    H -- 拒绝 --> R
    H -- 成功 --> I[params.mode = 新模式，推送 session.updated]
    I --> R
```

### 4.2 关键决策

#### D-01：在请求分发处、模式结算之前触发

- 选择与依据：模式结算会把未提交的路由改动恢复为已存储模式；预热、自动 Team 绑定和定向专家判断都读取请求里的
  `mode`；用户行记录的也是请求的 `mode`。事件必须在这些步骤之前，才能让切换生效。
- 代价与成立条件：只覆盖 WebSocket Worker 的分发路径；`server/http_chat.py` 有自己的入口，本期不接入。
- 实现体现：`execution_requests.py` 中 `_route_chat_prompt()` 的调用位置。

#### D-02：三种结果，字段组合由 validator 约束

- 选择与依据：`keep` 是默认且最常见的结果；`switch` 只携带目标路由（`agent` / `team`），工作模式和计划状态由宿主
  决定，扩展包不必了解三段式模式名；`deny` 携带错误码与说明，让扩展包在无法决定时阻止提示以错误模式运行。
- 代价与成立条件：validator 拒绝不一致的组合（如带 `route` 的 `keep`）；被拒绝的输出按 EventBus 规则跳过该
  Handler：它已调用下游时结果为下游的结果，否则链继续；没有其他 Handler 作出决定时为 CORE 的 `keep`。
- 实现体现：`event_types/prompt_route.py` 的 `valid_prompt_route_result()`。

#### D-03：输入是宿主事实，链内固定；宿主检查才是权威

- 选择与依据：`stored_mode`、`blocker`、`first_prompt` 来自宿主；外层 Handler 不能把改过的输入传给内层 Handler。
  切换只经 `switch_session_mode` 提交，它重新读取元数据并做 `mode.set` 的全部检查，以触发前读到的已存储模式为
  预期值；`switch` 不能绕过任何检查。
- 代价与成立条件：输入和输出的 validator 依赖宿主绑定的调用作用域（与 `session.attach` 相同的 ContextVar 模式），
  没有宿主作用域的触发全部无效。
- 实现体现：`PromptRouteInvocation`、`bind_prompt_route_invocation()`。

#### D-04：5 秒限时，独立任务，回退为 keep

- 选择与依据：路由 Handler 可能等待外部服务。`asyncio.wait_for` 在 Handler 吞掉取消时会继续等待；改用与
  `session.attach` 相同的方式：在独立任务中触发，`asyncio.wait` 限时，超时后使作用域失效并取消任务，不等待其退出。
- 代价与成立条件：超时后的迟到结果被 validator 拒绝并丢弃；扩展包应在 5 秒内完成（示例包的路由调用自限 4.5 秒）。
- 实现体现：`dispatch_prompt_route()`。

#### D-05：拒绝复用生命周期拒绝的回复形态

- 选择与依据：与 lifecycle guard 拒绝相同，发送 `AgentResponse(ok=False, payload={code, error})` 后结束本次请求；
  外层 `finally` 仍调用 `end_chat_request`。被拒绝的提示没有用户行、没有完成行，也不改变会话状态。
- 代价与成立条件：页面已收到 Gateway 的 `accepted`，因此看到的是终止性的 `chat.error`，输入框文字不会恢复。
- 实现体现：`ExecutionRequests._deny_chat_prompt()`。

#### D-06：第一条提示用历史文件是否存在判断

- 选择与依据：页面创建的会话在第一条提示前已有元数据和模式，但没有历史文件；历史文件只在第一次追加时创建。
  `history_exists()` 只读、开销小，宿主已用它计算 `SessionForegroundEvent.has_history`。
- 代价与成立条件：fork 出的会话复制了历史，按“不是第一条”处理；在第一条提示之前就有非提示行写入（如 Team 订阅
  结束留下的完成行）时，`first_prompt` 为 `false`，扩展包读到的历史中也没有提示。
- 实现体现：`build_prompt_route_input()`。

#### D-07：提示自身不计为忙碌

- 选择与依据：`begin_chat_request` 已把本条提示登记为挂起请求；`switch_session_mode`、忙碌检查、Team 驻留流判断和
  `prepare_team_plan_switch` 接受 `ignore_request_id`，只排除这一条请求，其他执行中的工作仍然拒绝切换。
- 代价与成立条件：`mode.set` 不传该参数，行为不变。
- 实现体现：`AgentRuntime` 的 `ignore_request_id` 参数链。
- 首轮竞态回归：页面可在第一条提示等待路由时发起无输入 Team 订阅。订阅原先在注册观察流前被计入挂起聊天，
  导致宿主拒绝已选定的切换。Web 分发只为实际聊天登记挂起请求；回归用例覆盖订阅先到及路由等待期间到达。

#### D-08：从 Team 切走的提示自己结束 Team 回合

- 选择与依据：页面在 Team 模式下发送、被切换到 Agent 的提示，在 Gateway 中仍登记为 Team 流。会话里有驻留的 Team 流
  时（例如在新打开的页面上，页面以 Team 模式订阅了会话），Gateway 扣下 Agent 运行普通的结束，页面一直显示“处理中”，
  直到重新加载。联调中 4 次有 2 次出现。宿主因此为这类提示登记一次补发：流在第一个结束事件之前发送
  `chat.processing_status {is_processing: false, is_complete: true}`，与 Team 运行时结束回合的帧相同；Gateway 对
  Team 流放行它，随后不再补发自己的结束。
- 代价与成立条件：只在请求模式为 Team、切换后不是 Team 时登记；流本身已发送这样的回合结束时不重复。若提示在出错
  时以带 `is_complete` 的 `chat.error` 结束，回合结束先于错误到达页面。
- 备选：让 Gateway 在 `session.updated` 后改登记，或让页面在非 Team 的 `chat.final` 后自行结束，都要改 Gateway 或
  页面，且后者与驻留流的恢复逻辑冲突。
- 实现体现：`_switch_chat_prompt()` 登记，`_handle_stream_impl()` 用 `_end_prompt_route_round()` 包装运行流，
  `dispatch_parsed_request()` 的 `finally` 清除登记。

#### D-09：等待决定期间可停止，steer 等待决定

- 选择与依据：等待期间提示没有执行记录，页面的停止（会话范围的 `chat.cancel`）原本找不到它，提示会在决定后照常
  运行；不带 `expected_execution_id` 的 steer 也找不到可加入的回合，会自己开一个回合并先于提示运行，还让切换因忙碌
  被拒绝。宿主把等待中的分发任务登记为会话的流式任务，复用 `chat.cancel` 已有的取消路径；steer 在登记挂起请求
  之前等待同一会话的决定。
- 代价与成立条件：Gateway 先等 AgentServer 回复取消，再转发下一条提示，所以旧取消不会落到新提示上。个人版 Team 模式
  的停止是 `pause`，不取消等待中的提示。steer 等到决定后与提示各自继续，仍有毫秒级先后，与引入本事件前相同。
- 实现体现：`_wait_for_prompt_route()`、`_wait_for_routed_prompts()`。

#### D-10：定时任务的运行不路由；发给成员的 Team 提示不切换

- 选择与依据：定时任务在 Web 会话中的运行以 `chat.send` 到达，带有调度器的 `cron` 标记，没有人输入它，gate 将其
  排除。Team 中以 `@成员`、`$成员`、`@all` 开头的提示由 Team 的消息系统直接交给这些成员；切到 Agent 会让成员收不到
  消息，因此与定向专家对话一样得到 `expert_chat`。
- 代价与成立条件：判断复用 Team 运行时的 `_is_member_addressed()`，与实际投递一致；只在请求模式或已存储模式为 Team
  时判断，Agent 会话里的同样文字不受影响。
- 实现体现：`is_prompt_route_applicable()`、`_prompt_blocker()`。

### 4.3 替代方案与排除理由

| 候选 | 排除理由 |
| --- | --- |
| 在 Gateway 的 `gateway.request` 中改写 `chat.send` 并带切换标记 | Gateway 不掌握已存储模式和忙碌状态；需要在 `chat.send` 上增加只供扩展使用的参数；AgentServer 仍须实现同样的提交逻辑 |
| 在 `prompt.context` 中顺带切换 | 触发时模式已结算、用户行已写入，切换无法影响本条提示 |
| 提供 Ops 让 Handler 自己调用 `mode.set` | 本条提示自身算作忙碌；Handler 还需自行处理 Team Plan 证明、推送和失败回退 |
| 在模式锁内触发事件 | `mode.get` 等待同一把锁，最多被阻塞 5 秒；本方案只在提交时持锁 |
| `asyncio.wait_for` 直接等待 `bus.trigger` | Handler 吞掉取消时等待不受限 |

## 5. 详细设计

### 5.1 模块责任

| 模块 | 责任 |
| --- | --- |
| `extensions_v2/event_types/prompt_route.py` | 事件常量、输入输出模型、blocker 与路由取值、调用作用域、keep CORE、validator、登记函数 |
| `extensions_v2/bootstrap.py` | 在 `register_event_types()` 中紧随 `prompt.context` 登记本事件 |
| `server/runtime/session/prompt_route.py` | 集中 gate、提示文字、宿主事实、切换目标、限时触发和结果校验 |
| `server/runtime/session/session_metadata.py` | `session_mode_switch_blocker_code()` 返回会话级 blocker 代码；原有文字接口不变 |
| `runtime/service.py` | `ignore_request_id` 参数链、`session_mode_switch_busy_reason()` 公开读取 |
| `server/worker/execution_requests.py` | 触发位置、拒绝回复、模式锁内提交切换和 `session.updated` 推送、Team 回合结束、等待期间的停止与 steer 等待 |

### 5.2 数据模型与事件契约

```python
PromptRouteInput(
    query: str,            # 提示文字：query → content → message
    requested_mode: str,   # 请求的规范模式（agent.* / team.*）
    stored_mode: str,      # 会话已存储的规范模式（agent.* / team.*）
    blocker: str = "",     # 为何不能切换；空字符串表示可以
    first_prompt: bool = False,
)
PromptRouteResult(
    decision: str = "keep",        # keep / switch / deny
    route: str | None = None,      # switch 时为 agent / team
    code: str | None = None,       # deny 时的错误码
    message: str | None = None,    # deny 时的说明
)
```

字段约束、blocker 代码和 SessionContext 元数据见 [S_23](../specs/S_23_prompt-route.md)。

### 5.3 触发范围

`is_prompt_route_applicable()` 只依据请求判断：Web 渠道的 `chat.send`，有会话 ID，不是补充输入、`attach_only`
订阅、群聊、定时任务的运行（请求参数或元数据带 `cron` 标记）、steer/follow-up 输入或 `auto_harness`，
`is_external_user_authored_dispatch()` 认定为外部用户提示，且提示文字非空。只含图片或视频的提示没有文字，不触发；
只含文档附件的提示会触发，因为页面为文档写入 `【上传文档】` 文字块。`build_prompt_route_input()` 再读取会话元数据：
请求模式或已存储模式不是可切换的 Agent/Team 模式（`team.design` 也不是）、会话对该渠道和用户不可见时返回 `None`，
同样不触发。

### 5.4 宿主事实与 SessionContext

宿主按 `switch_session_mode` 的检查顺序计算 `blocker`：企业版；会话级绑定（智能体组、外部智能体、定时任务、应用
角色）；本条提示的选择（`agent_group_name`、`agent_template_name`、定向专家对话，或 Team 中发给指定成员）；最后是
忙碌（不计本条提示）。SessionContext 只携带 `request_id`、`channel_id` 和 `ui_language`，不携带提示文字或其他内容；
提示文字只在 `PromptRouteInput.query` 中。

### 5.5 结果处理

- `keep`：不做任何事。
- `switch`：`blocker` 非空或目标路由与已存储路由相同时按 `keep` 处理。否则目标模式取目标路由、已存储模式的
  work/code 和请求的计划状态；在该会话的模式锁内提交（Team Plan 目标先取得证明）。提交成功后写回
  `params["mode"]`；从 Team 切走时登记 D-08 的回合结束；若模式确实改变则推送 `session.updated`。任何拒绝或异常都
  只记录日志并按 `keep` 继续。
- `deny`：发送错误回复并结束本次请求。

### 5.6 失败、取消和兼容

- Bus 不可用、宿主事实读取失败、事件超时、事件链异常、输出不合法：按 `keep` 继续。日志不记录提示文字或拒绝说明，
  可记录请求 ID、会话 ID、目标模式、blocker、错误码、拒绝原因和异常类型；宿主事实读取失败和切换异常附带堆栈。
  Bus 不可用和路由未变不记录日志。
- 等待决定期间会话范围的取消（页面停止）：分发任务被取消，提示不运行（D-09）。
- 请求被取消：`CancelledError` 继续传播，同时取消事件任务。
- 未安装处理本事件的扩展包时，CORE 返回 `keep`，行为与此前相同。

## 6. 影响面与实施设计

本次修改或新增：

- `jiuwenswarm/extensions_v2/event_types/prompt_route.py`、`jiuwenswarm/extensions_v2/bootstrap.py`
- `jiuwenswarm/server/runtime/session/prompt_route.py`、`jiuwenswarm/server/runtime/session/session_metadata.py`
- `jiuwenswarm/runtime/service.py`、`jiuwenswarm/server/worker/execution_requests.py`
- `tests/unit_tests/extensions_v2/test_prompt_route.py`、`tests/unit_tests/runtime/test_session_mode_switch.py`
- 用户文档：`docs/zh/extension` 第 1、3、7、8 页；`docs/en/Modes.md`、`docs/zh/模式系统.md`
- Web 会话模式切换记录 `.agents/agent-docs/features/F_20261116_1710_web-session-mode-switch.md` 的续写

不修改 openjiuwen 和页面。页面随切换更新模式开关需要 Gateway 转发 `session.updated` 的 `mode`（第 8 节）。

## 7. 验证设计、执行记录与结论

### 7.1 验证入口

- 事件模型、调用作用域、validator、CORE 和 Handler 链：`tests/unit_tests/extensions_v2/test_prompt_route.py`
- 宿主 gate、宿主事实、三种结果、超时与失败回退、Team Plan 证明和推送、提交时的忙碌与 CAS 检查、blocker 防护、
  Team 回合结束（D-08）、等待期间的停止与 steer（D-09）、定时任务与发给成员的提示（D-10）：
  `tests/unit_tests/runtime/test_session_mode_switch.py`
- 模式切换既有回归：同一文件的 `mode.set` / `mode.get` 用例

### 7.2 实际执行结果

2026-12-09，本地分支（上游 develop `c43a31229` 之上），仓库 `.venv`（Python 3.12），隔离的数据目录：

- `tests/unit_tests/extensions_v2/test_prompt_route.py`（新增，43 项）与
  `tests/unit_tests/runtime/test_session_mode_switch.py`（新增 14 个用例函数，全文件 255 项）：298 项通过。
- 拒绝用例以桩替换 `_handle_stream` / `_handle_unary`，断言二者均未被调用；把该用例的决定改为 `keep` 后断言失败，
  说明桩位于实际执行路径上。
- 一个不在本仓库的扩展包在真实 AgentServer 装配中经 `dispatch_prompt_route()` 得到 keep、switch 和 deny，
  并在 5 秒限时内拒绝慢速依赖：该包的 119 项测试通过。

未完成：更大范围的单元回归对比，以及页面联调（包括拒绝时页面不恢复输入框文字这一点）。

## 8. 风险与已知遗留

1. 拒绝送达页面时 Gateway 已回复 `accepted`，页面显示错误且不恢复输入框文字。
2. HTTP 聊天入口（`server/http_chat.py`）不触发本事件。
3. 扩展包无法通过 `requires.host` 表达“需要支持 `prompt.route` 的宿主”；宿主缺少本事件时，安装在登记 Handler 时失败
   （`EXTENSION_LOAD_FAILED`）。
4. 拒绝的错误码由扩展包决定，可能与宿主错误码同名；规约建议使用扩展包自己的前缀。
5. 页面随切换更新模式开关，需要 Gateway 在 Web 渠道转发 `session.updated` 的 `mode`。Swarm 当前锁定的 Gateway
   （`d9017d00`）丢弃该字段；本地有一个 Gateway 提交（`fix(web): keep mode in session.updated for the page`）补上，尚未
   进入上游。没有它，切换照常提交、提示照常以新模式运行，但页面开关停在旧模式，直到重新打开会话；其间页面发出的
   下一条提示仍带旧模式。
6. 个人版 Team 模式的停止是 `pause`，不取消等待决定的提示（D-09）。
7. steer 等到决定后与提示之间仍有毫秒级先后，与引入本事件前相同。

## 9. 设计演进与修订

- 2026-12-09：建档。
- 2026-12-10：页面联调发现从 Team 切走的提示可能让页面一直显示“处理中”，新增 D-08；检视发现等待期间无法停止、
  steer 抢先，以及定时任务的运行和发给成员的提示会被路由，新增 D-09、D-10；更正 Handler 失败语义、日志内容、
  只含附件的提示、`team.design` 与 Gateway 依赖的说明。
