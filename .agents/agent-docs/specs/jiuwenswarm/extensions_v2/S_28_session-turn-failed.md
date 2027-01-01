---
id: S_28_session-turn-failed
title: session.turn_failed 会话执行失败通知契约
type: S
author: Ziliang_Zhou
author_email: zhouziliang4@huawei.com
modules:
  - extension-runtime
  - worker-dispatch
files:
  - jiuwenswarm/extensions_v2/event_types/session_turn_failure.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/server/worker/execution_requests.py
  - tests/unit_tests/extensions_v2/test_session_turn_failure.py
---

# session.turn_failed 会话执行失败通知

| 项 | 值 |
| --- | --- |
| 最近一次修订日期 | 2026-12-29 |
| 关联 feature | [F_20261223_1005_session-turn-failed](../../../feature-impl/F_20261223_1005_session-turn-failed.md)（内置「用户反馈」插件，本事件的第一个使用方） |

本规约定义宿主向系统插件通知「一轮会话执行失败」的事件：何时发出、携带哪些字段、插件怎样订阅，以及事件失败时的边界。事件只用于通知，不改变平台原有的错误处理、错误展示和历史记录。

## 1. 范围与事实来源

`session.turn_failed` 由 AgentServer 请求层发布。请求层把一轮对话的运行时事件逐个发给客户端，并在失败帧送达客户端之后发出本事件；因此插件收到通知时，用户已经看到错误。

判定「失败」沿用请求层已有的口径：运行时事件的 `ok` 为假，或事件类型属于 `jiuwenswarm/runtime/events.py` 的 `TERMINAL_ERROR_EVENT_TYPES`（`chat.error`、`runtime.error`、`execution.error`、`team.error`、`error`），或事件类型为 `team.interact.failed`。

每个请求至多发出一次，以该请求中第一帧送达客户端的失败事件为准。

以下情况不发出本事件：

- 请求参数 `automation.kind` 为 `heartbeat` 的定时任务运行。心跳任务的另外两条内部路径（`execute_internal_heartbeat`、`_forward_background_notification`）不经过发布点，同样不发出；
- 失败帧是该请求的第一帧。这类错误在请求开始执行之前就已返回（例如 skill 选择不合法），不属于执行失败；
- 失败帧因超出传输大小上限而被替换为简短的替代消息。此时客户端没有收到这条错误，流式和非流式路径都不发出；
- 会话 ID 为空的通知对象。

事件事实全部来自请求层已掌握的信息：请求的标识、请求的元数据，以及客户端实际收到的错误载荷。插件不能通过事件修改这些事实。

错误载荷按发送这条错误帧的路径生成，与客户端实际收到的内容一致，三条路径各不相同：

| 发送路径 | 客户端收到的错误载荷 |
| --- | --- |
| 流式路径上的失败事件 | 改写为 `chat.error`，并补充模型错误分类；分类可能改写 `error` 和 `code` |
| 非流式路径上的失败事件 | 运行时事件的原始载荷，不做改写和分类 |
| `runtime.error` | 只包含 `error`、`code` 和 `mcp_names` 三个字段 |

因此同一个运行时错误，经流式路径和非流式路径发出时，事件的 `error` 和 `code` 可能不同；例如需要登录的模型错误只在流式路径上被分类为 `login_required`。

## 2. 输入输出与字段

事件输入是 `SessionTurnFailure`（`frozen=True, slots=True` 的 dataclass），由 `extensions_v2/event_types/session_turn_failure.py` 定义。

| 字段 | 类型 | 含义与来源 |
| --- | --- | --- |
| session_id | str，必有 | 出错的会话，取自运行时事件，缺失时取请求的 `session_id` |
| request_id | str，必有 | 出错这一轮的请求 ID，取自运行时事件，缺失时取请求的 `request_id` |
| error | str，必有 | 发给客户端的错误信息，最长 2000 字符；先取载荷的 `error`，没有时取载荷的 `message`（`execution.error` 的错误文本在 `message`），都没有时为 `Runtime execution failed` |
| code | str | 错误码，来自载荷的 `code`，可为空 |
| raw_error | str | 上游原始错误文本，依次取载荷的 `raw_error`、`raw`、`reason`、`detail`、`message` 中第一个非空字符串，最长 2000 字符；与 `error` 相同时留空 |
| channel_id | str | 请求所属渠道，可为空 |
| source_event | str | 触发通知的原始运行时事件类型，例如 `chat.error`、`runtime.error`、`team.error` |
| background | bool | 是否后台任务。当前发布点只为交互请求发出通知，取值恒为 `False`；字段保留给后续可能的后台发布点，插件据此忽略 |

事件随 `SessionContext` 发出，`session_id` 与输入的 `session_id` 一致，`metadata` 包含：

| 键 | 含义 |
| --- | --- |
| channel_id | 请求的渠道；请求没有渠道时省略 |
| ws_id | 请求元数据中的 `ws_id`，即发起请求的浏览器连接；请求未携带时省略 |

CORE 的输出是 `SessionTurnFailureOutput(accepted=True, request_id=<输入的 request_id>)`。事件没有需要插件返回的业务结果。

## 3. 发布、并发与生命周期

- 事件类型由 `extensions_v2/bootstrap.py` 的 `register_event_types` 通过 `register_session_turn_failure_event` 登记一次，与其它内置事件一同在装配时登记。
- 发布入口是 `notify_turn_failure(failure, metadata=...)`：取得扩展事件总线后，用当前事件循环的后台任务触发事件，并立即返回该任务。没有扩展总线、不在运行中的事件循环里，或 `session_id` 为空时返回 `None`，不触发事件。
- 请求层不等待后台任务完成，失败请求的处理时序与是否安装了订阅插件无关。
- 后台任务保存在模块级的集合中，完成后移除，避免被提前回收。EventBus 不重试，也不撤销已发生的通知。
- 同一进程内多个失败请求的通知相互独立，按各自的后台任务并发执行；没有跨请求的排序保证。

## 4. Handler 与错误

匹配的 USER Handler、可选 BUILTIN Handler 与 CORE 依次执行，结果逐层返回。

- USER Handler 用于观察失败事实。建议原样调用 `await next_handler(event)`，不修改事件输入，也不短路。
- 插件在 Handler 内渲染界面（`ops.ui.render`）时另起 `ui.render` 事件链，与原有 WebUI 渲染规则一致。
- CORE 只校验输入类型并返回回执：输入不是 `SessionTurnFailure` 时抛出 `TypeError`。
- 插件 Handler 抛出的异常由发布入口捕获并记录 debug 日志，不向请求层传播，也不影响错误帧的发送和历史写入。
- 宿主对未登记的事件类型拒绝注册 Handler，并使该插件的整次激活失败。只在带有本事件模块的宿主上订阅，或在订阅前确认模块 `jiuwenswarm/extensions_v2/event_types/session_turn_failure.py` 存在。

## 5. 兼容与验证

本事件是新增的通知型事件，没有已有消费方。未订阅的插件、前端错误展示和历史记录的行为不变；成功的对话轮次没有额外开销。

契约由 `tests/unit_tests/extensions_v2/test_session_turn_failure.py` 验证，覆盖：CORE 校验与重复登记、失败事件的构造、通知的上下文与跳过条件、插件异常隔离，以及从流式和非流式请求处理入口进入时的事件触发、只发一次、首帧失败不发、心跳任务不发、失败帧被替代消息取代时不发。事件的错误文本和错误码与客户端实际收到的内容一致，这一点由一项测试保证：它先按真实发送路径把错误帧发给客户端，再比较事件与客户端收到的载荷，覆盖上述三条路径。

内置的「用户反馈」插件是本事件的第一个使用方，见 `jiuwenswarm/resources/builtin_extension_pks/user-feedback/`。它先确认宿主带有登记本事件的模块 `jiuwenswarm/extensions_v2/event_types/session_turn_failure.py`，没有时不订阅；宿主对未登记的事件类型会拒绝注册，并使整次插件激活失败。
