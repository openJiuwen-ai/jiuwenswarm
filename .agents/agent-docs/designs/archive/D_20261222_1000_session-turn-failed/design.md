---
id: D-20261222-1000-session-turn-failed
type: D
title: 会话执行失败通知事件 session.turn_failed
slug: session-turn-failed
status: shipped
stage: archive
archived-date: 2026-12-26
author: Ziliang_Zhou
author_email: zhouziliang4@huawei.com
reviewers: []
created: 2026-12-22
updated: 2026-12-26
domain: protocol
modules:
- extension-runtime
- worker-dispatch
- extension-webui
- web-ui
tags:
- extension
- event
- feedback
scope: 新增内置通知事件 session.turn_failed，在一轮会话执行失败且错误帧已送达客户端后发布，供内置「用户反馈」插件提供报错反馈入口；覆盖发布位置、失败判定、事件字段、故障隔离和插件侧的订阅约定
related:
- F_20261223_1005_session-turn-failed
files:
- jiuwenswarm/extensions_v2/event_types/session_turn_failure.py
- jiuwenswarm/extensions_v2/bootstrap.py
- jiuwenswarm/server/worker/execution_requests.py
- jiuwenswarm/runtime/events.py
- jiuwenswarm/server/worker/execution_support.py
---

# 会话执行失败通知事件 session.turn_failed

## 背景与目标

「用户反馈」功能要求：一轮对话执行出错后，在出错的这一轮提供反馈入口，用户点击后打开问题反馈表单，描述已填入错误信息、错误码、请求 ID 和原始错误；同一错误只提供一次入口；定时（心跳）任务的出错和需要先登录的出错不提供入口。

实现它的前提是插件能知道「某一轮执行失败了」。设计时平台没有提供这个信号：

| 现有信号 | 为什么不够 |
| --- | --- |
| `session.append` | 出错记录写入历史时会触发，但 `chat.error` 记录已转成普通的 assistant 消息，事件里没有错误类型、错误码和请求 ID；团队模式和子代理的记录不经过这条路径 |
| `session.end` | 只在会话运行结束时触发，不区分成功和失败 |
| `session.state` | 只能查询，没有通知 |
| 前端收到的 `chat.error` 帧 | 不是扩展事件；浏览器侧没有调用后端插件的通道，无法完成日志收集和提交 |

目标：

- 新增通知型事件 `session.turn_failed`，一轮执行失败后由宿主发出，带齐插件需要的字段。
- 插件据此自行决定是否提供入口，并复用现有的反馈提交链路。

非目标：

- 不改变平台现有的错误处理、错误展示和历史记录。
- 不替插件决定是否提示；心跳任务、登录类错误的过滤由插件完成。
- 不建设浏览器插件到后端插件的调用通道。

本方案于 2026-12-22 与架构师在仓库外对齐，2026-12-23 按对齐结果实施，本文按实施结果建档。实施与验证记录见 [F_20261223_1005_session-turn-failed](../../../feature-impl/F_20261223_1005_session-turn-failed.md)，当前事件契约见 [S_28_session-turn-failed](../../../specs/jiuwenswarm/extensions_v2/S_28_session-turn-failed.md)。

## 一轮失败的路径

平台里的「出错」来源不同，到客户端的形态也不同：

| 来源 | 运行时事件 | 到客户端的形态 | 是否写入历史 |
| --- | --- | --- | --- |
| 模型调用失败、工具失败等 | `chat.error` | 流式帧 | 是 |
| 执行出错 | `execution.error` | 归一为 `chat.error` 后发出 | 是 |
| 流式路径中 `ok=False` 的事件 | 任意 | 出站时改写为 `chat.error` | 视事件而定 |
| 执行异常直接冒到请求边界 | `runtime.error` | 非流式错误响应 | 否 |
| 团队、群聊出错 | `team.error`、`team.interact.failed` | 流式帧 | 是 |
| 心跳、定时任务失败 | `chat.error` | 流式帧，带 `automation.kind = "heartbeat"` | 是 |

请求层已经用统一条件判定一轮是否失败（`jiuwenswarm/runtime/events.py` 的 `TERMINAL_ERROR_EVENT_TYPES`，以及 `server/worker/execution_support.py` 中 `_TurnOutcomeTracker` 的判定），并且掌握请求标识和完整的错误载荷。

## 决策

| 议题 | 决定 | 原因 |
| --- | --- | --- |
| 发布位置 | 请求层 `ExecutionRequests` 的流式和非流式处理入口 | 这里能覆盖上表中的全部失败形态；只挂在 `chat.error` 写入历史的位置会漏掉 `runtime.error` 的非流式错误响应和团队模式的错误 |
| 事件性质 | 宿主主动发布的通知型事件，与 `context.usage.updated` 同类 | 插件只观察，不短路，事件结果不影响原流程；不需要 BUILTIN Handler，也不需要新的 Ops 能力 |
| 失败判定 | `ok` 为假，或事件类型属于 `TERMINAL_ERROR_EVENT_TYPES`，或事件类型为 `team.interact.failed` | 与请求层已有的轮次结果判定一致；`team.interact.failed` 只在本事件的判定中并入，不改全局集合，避免影响其它使用方 |
| 是否已开始执行 | 失败事件不是该请求的第一个事件 | 请求刚发出、还没做任何事就被拒绝的错误，是请求本身不合法，不是执行故障，不提供反馈入口 |
| 发布时机 | 错误帧发给客户端之后 | 用户先看到错误，再看到反馈入口 |
| 发布次数 | 每个请求至多一次，取第一个判定失败的事件 | 一轮失败可能连续产生多条错误，插件只需要知道一次 |
| 心跳任务 | 不发布 | 方案要求定时任务的出错不提供入口；通过请求参数 `automation.kind` 识别 |
| 故障隔离 | 发布函数用后台任务触发，自身不抛异常；请求处理不等待事件 | 反馈入口的任何问题都不能影响错误帧的发送和历史写入 |
| 事件名 | `session.turn_failed` | 符合事件名至少两段、点号分隔的规则 |

排除的替代方案：

- **在 `session.append` 的输入里附带错误信息**：团队模式和子代理的记录不经过这条路径，以非流式错误响应返回的 `runtime.error` 也没有历史记录，覆盖不全；还会改变已有事件的输入。
- **由前端插件订阅 `chat.error` 帧**：浏览器侧没有调用后端插件的通道，无法完成日志收集和提交。
- **把 `chat.error` 原样登记为扩展事件**：其中混有心跳任务和执行前拒绝的错误，插件需要自行区分；名称也容易让插件误以为等同于前端帧。

## 事件设计

输入模型 `SessionTurnFailure` 是 `frozen=True, slots=True` 的 dataclass，CORE 处理器只校验输入类型并返回回执 `SessionTurnFailureOutput`。

| 字段 | 说明 | 来源 |
| --- | --- | --- |
| `session_id` | 出错的会话，必有 | 运行时事件，缺失时取请求的 `session_id` |
| `request_id` | 出错这一轮的请求 ID，必有；插件用它定位入口和去重 | 运行时事件，缺失时取请求的 `request_id` |
| `error` | 发给客户端的错误信息，最长 2000 字符 | 载荷的 `error`，没有时取 `message`（`execution.error` 的错误文本在 `message`），都没有时为 `Runtime execution failed` |
| `code` | 错误码，可为空 | 载荷的 `code` |
| `raw_error` | 上游原始错误文本，可为空 | 载荷的 `raw_error`、`raw`、`reason`、`detail`、`message` 中第一个非空字符串；与 `error` 相同时留空 |
| `channel_id` | 请求所属渠道，可为空 | 请求 |
| `source_event` | 触发通知的原始运行时事件类型 | 运行时事件的 `event_type` |
| `background` | 是否后台任务 | 当前发布点只为交互请求发出通知，取值恒为 `False`；保留给后续可能的后台发布点 |

事件随 `SessionContext` 发出，`metadata` 包含 `channel_id`、`user_id`，以及请求元数据里带有 `ws_id` 时的 `ws_id`。会话级的界面目标本身不带浏览器连接，插件用 `ws_id` 定位发出请求的那个页面。

```mermaid
sequenceDiagram
    participant R as 请求层 ExecutionRequests
    participant C as 客户端
    participant B as 扩展事件总线
    participant P as 用户反馈插件
    R->>C: 错误帧（chat.error 或错误响应）
    R->>B: 后台任务 trigger(session.turn_failed)
    B->>P: 调用插件处理函数
    P->>C: ops.ui.render（出错轮次下方的入口）
    Note over R: 不等待事件结果，错误处理流程不变
```

## 插件侧的约定

- **订阅**：以 USER 级别订阅。宿主对未登记的事件类型会拒绝注册并使整次插件激活失败，所以插件先确认宿主带有本事件的模块，没有时不订阅，其余功能照常。
- **读取字段**：`error`、`code`、`request_id`、`raw_error` 用于预填问题描述；`request_id` 同时是去重标识和界面位置的实例标识。
- **过滤**`background` 为真的不提供入口；`code` 为 `login_required` 的不提供入口，因为前端对这类错误会弹出登录框。
- **提示位置**：上下文带 `ws_id` 时只在该连接上打开表单，否则在该会话已打开侧栏的连接上打开。

## 验证

单元测试位于 `tests/unit_tests/extensions_v2/test_session_turn_failure.py` 和 `tests/unit_tests/extensions_v2/builtin_plugins/`，覆盖事件契约、失败判定、流式和非流式路径的触发、不触发的情况（心跳任务、首帧失败、成功轮次）、故障隔离，以及从请求层的报告方法经事件总线到插件入口的完整链路。

未验证的前提：

- 失败帧恰是该请求第一帧的真实执行失败不会被报告，例如运行时在发出任何过程事件之前就崩溃；当前判定无法区分这种失败与执行前的拒绝。
- 对话请求是否统一携带 `ws_id` 由 Gateway 决定；未携带时插件在该会话已打开侧栏的全部连接上打开表单。

## 影响的代码

| 文件 | 改动 |
| --- | --- |
| `jiuwenswarm/extensions_v2/event_types/session_turn_failure.py` | 新增：事件名、输入输出模型、`build_turn_failure`、CORE 处理器、类型登记函数和发布函数 `notify_turn_failure` |
| `jiuwenswarm/extensions_v2/bootstrap.py` | 在 `register_event_types` 中登记本事件 |
| `jiuwenswarm/server/worker/execution_requests.py` | 流式和非流式处理路径在发送失败事件后调用 `_report_turn_failure`，每个请求至多一次 |

兼容性：事件是新增的通知，没有已有消费方；错误处理、历史写入和前端展示的代码路径不变，成功的轮次没有额外开销。旧宿主上的反馈插件不订阅，手动反馈照常可用；旧插件没有订阅，不受影响。
