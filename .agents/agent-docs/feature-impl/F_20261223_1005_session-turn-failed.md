---
id: F_20261223_1005_session-turn-failed
title: 会话执行失败通知事件与内置反馈插件的报错反馈
type: F
author: Ziliang_Zhou
author_email: zhouziliang4@huawei.com
modules:
  - extension-runtime
  - worker-dispatch
  - extension-webui
  - web-ui
files:
  - jiuwenswarm/extensions_v2/event_types/session_turn_failure.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/resources/builtin_extension_pks/user-feedback/manifest.json
  - jiuwenswarm/resources/builtin_extension_pks/user-feedback/user_feedback/extension.py
  - jiuwenswarm/resources/builtin_extension_pks/user-feedback/user_feedback/turn_errors.py
  - jiuwenswarm/resources/builtin_extension_pks/user-feedback/user_feedback/submitter.py
  - jiuwenswarm/resources/builtin_extension_pks/user-feedback/user_feedback/texts.py
  - jiuwenswarm/channels/web/frontend/src/types/message.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageList.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/pageInstances.ts
  - jiuwenswarm/resources/extensions_v2/webui/slots.json
  - jiuwenswarm/resources/builtin_extension_pks/user-feedback/user_feedback/logs.py
designs:
  - D-20261222-1000-session-turn-failed
---

# 会话执行失败通知事件与内置反馈插件的报错反馈

## 1. 元信息

| 项 | 值 |
| --- | --- |
| 建档日期 | 2026-12-23 |
| 范围 | `jiuwenswarm/extensions_v2` 新增通知事件 `session.turn_failed`；`jiuwenswarm/server/worker` 在请求层发布该事件；内置的「用户反馈」插件订阅该事件，在出错轮次的报错提示条内提供「提交反馈」入口；网页端新增通用操作槽位 `message.error.actions`，挂在报错提示条内部右侧 |
| 设计依据 | [D-20261222-1000-session-turn-failed](../designs/archive/D_20261222_1000_session-turn-failed/design.md) |
| 方案成熟度 | 已确认：方案与架构师对齐后实施，并按实施结果补建 D 文档；入口形态按用户 2026-12-24 的意见调整 |
| 状态 | 代码与单元验证完成；用户已在真实运行的 WorkSwarm 中确认报错提示条的外观；入口改到通用槽位 `message.error.actions` 之后的显示尚未在真实运行中确认 |
| 设计依据 | [S_28_session-turn-failed](../specs/jiuwenswarm/extensions_v2/S_28_session-turn-failed.md) |
| 关联 feature | [F_20261215_2310_builtin_system_plugins](F_20261215_2310_builtin-system-plugins.md)（反馈插件按该机制内置交付） |
| 验证摘要 | 事件测试 14 项、插件测试 32 项（含日志收集测试）全部通过；网页端类型检查、构建和轮次时间线的 28 项测试通过；请求处理相关回归 2696 项通过 |
| Refs | 无 |

## 2. 背景、目标与范围

### 2.1 背景与问题

用户体验反馈方案要求：会话执行出错时在出错的轮次提供反馈入口，点击后进入问题反馈表单，描述预填错误信息、错误码、请求 ID 和原始错误，用户不需要自己填写；同一错误只提供一次入口；定时（心跳）任务的出错和会单独弹出登录框的出错不提供入口。

入口形态经过一次调整：最初是在回复下方显示一行询问和「反馈这个问题」「不用了」两个按钮；用户要求参考 officeAce 的报错反馈，先改为「提交反馈」按钮加只读的「反馈上报」确认窗，随后用户决定点击后仍打开手动反馈的问题反馈表单（描述已预填），最终采用这一形态。

入口的位置也经过调整：最初放在回复下方的 `conversation.turn.footer.actions`，没有助手回复的轮次和团队模式下由网页端把该位置改挂在报错提示条内。按检视意见（2026-12-29），宿主不再为反馈业务判断一轮是否显示助手回复，改为提供通用的报错消息操作槽位 `message.error.actions`，入口一律在报错提示条内，见 3.2。

2026-12-30 又按检视意见做了六处调整：槽位的会话归属复用 `conversation.session.content.after` 的规则；普通对话的 `execution.error` 报错消息也带上请求 ID；日志附件只包含所属会话的日志行；窗口关闭后清除已填写的内容，长时间未操作的窗口状态被删除；Worker 错误输出的目录改用宿主已有的路径函数；侧栏入口改为图标在上、文字在下。

平台此前没有任何扩展事件向插件报告「一轮执行失败」：

- 出错记录写入历史时会触发 `session.append`，但 `chat.error` 记录已被转成普通的 assistant 消息，事件中没有错误类型、错误码和请求 ID；团队模式和子代理的记录不经过这条路径。
- `session.end` 只在会话运行结束时触发，不区分成败；`session.state` 只能查询。
- 前端收到的 `chat.error` 帧不是扩展事件，浏览器侧的插件没有调用后端插件的通道，无法触发日志收集和提交。

### 2.2 目标与关键场景

- 一轮对话执行失败、错误显示到页面之后，插件收到一条带错误详情的通知，并在那一轮的报错提示条内显示「提交反馈」入口；这一轮有助手回复时和团队模式下也在报错提示条内。不自动弹出窗口。
- 用户点击入口后，打开手动反馈使用的问题反馈表单，描述已预填错误信息，提交沿用现有的反馈链路。提交成功后入口显示为「已反馈」。

### 2.3 本次范围与非目标

范围：

- 新增通知事件 `session.turn_failed` 及其在请求层的发布。
- 内置「用户反馈」插件的报错反馈：订阅、过滤、去重、预填。
- 网页端新增通用操作槽位 `message.error.actions`，挂在出错轮次报错提示条的内部右侧；报错消息显示为通栏的报错提示条。

非目标：

- 不改变平台现有的错误处理、错误文案和历史记录。
- 不建设浏览器插件到后端插件的调用通道。
- 不改变 `session.append` 的契约。

## 3. 总体方案与设计取舍

### 3.1 方案概览

事件是宿主主动发布的通知型事件，写法与 `context.usage.updated` 相同：事件定义模块提供输入输出模型、CORE 处理器、类型登记函数和发布函数。发布函数用后台任务触发事件，自身不抛异常，请求处理不等待它。

发布点在请求层 `ExecutionRequests`：这里逐个把运行时事件发给客户端，已经用统一条件判定一轮是否失败，并掌握请求标识和完整的错误载荷。流式路径在失败帧送达客户端之后发布；非流式路径在发送失败事件之后发布。

### 3.2 关键决策

| 决策 | 选择 | 原因 |
| --- | --- | --- |
| 发布位置 | 请求层，而不是 `chat.error` 写入历史的位置 | 请求层能看到全部失败形态，包括以非流式错误响应返回的 `runtime.error` 和团队模式的 `team.error`；写在历史里的只有 `chat.error` |
| 失败判定 | `ok` 为假、`TERMINAL_ERROR_EVENT_TYPES`，另加 `team.interact.failed` | 与请求层已有的轮次结果判定保持一致；`team.interact.failed` 不在全局集合里，前端把它当作错误处理 |
| 是否已开始执行 | 失败帧不是该请求的第一帧 | 第一帧就是错误的请求在执行前已被拒绝，不是执行故障。判定只依赖请求层可见的事实 |
| 心跳任务 | 不发布 | 方案要求心跳任务的出错不提示反馈 |
| 每个请求的发布次数 | 至多一次，取第一帧送达的失败事件 | 一轮失败可能连续产生多帧错误，插件只需要知道一次 |
| 插件侧的订阅条件 | 确认宿主带有事件模块后再订阅 | 宿主对未登记的事件类型拒绝注册，并使整次插件激活失败 |
| 入口的呈现方式 | 出错那一轮报错提示条内的「这一轮执行出错了」和「提交反馈」按钮，不弹出窗口 | 用户要求不弹窗。报错提示条是通栏的横向提示，报错文字在左，入口在右，见 4.4 |
| 入口所在的槽位 | 通用的报错消息操作槽位 `message.error.actions`，实例标识是该轮的请求 ID，与事件携带的请求 ID 一致；不复用回复下方的 `conversation.turn.footer.actions` | 检视意见（2026-12-29）：`conversation.turn.footer.actions` 应保持「回复下方」的原有挂载语义，宿主不应为反馈业务加入「这一轮是否显示助手回复」和团队模式的判断。改为宿主只提供通用槽位，由插件决定是否提供入口、提供在哪里。入口因此一律在报错提示条内，有助手回复的轮次和团队模式也一样；插件不向回复下方渲染，同一轮只有一个入口 |
| 报错消息的外观 | 带错误信息的系统消息显示为通栏的报错提示条，其他系统通知保持原来的居中气泡 | 检视意见（2026-12-29）：外观调整应限定在报错消息范围内。通栏的外观于 2026-12-29 经用户确认为可以 |
| 点击后的表单 | 手动反馈使用的问题反馈表单，描述已预填 | 用户要求与主动提交问题反馈的界面保持一致，报错信息由插件填好 |
| 插件侧的去重时机 | 提交成功时记录为已反馈，按 `request_id` 去重 | 入口在用户提交前一直可用；提交后同一位置显示「已反馈」，同一错误不再提供入口 |

### 3.3 替代方案与排除理由

- **在 `session.append` 的输入里附带错误信息**：团队模式和子代理的记录不经过该路径，以非流式错误响应返回的 `runtime.error` 也没有历史记录，覆盖不全；还会改变已有事件的输入。
- **由前端插件订阅 `chat.error` 帧**：浏览器侧没有调用后端插件的通道，无法完成日志收集和提交；`chat.error` 的字段也不完整。
- **把 `chat.error` 原样注册为扩展事件**：其中混有心跳任务和执行前拒绝的错误，插件需要自行区分；名称也容易让插件误以为等同于前端帧。

## 4. 详细设计

### 4.1 事件定义

`jiuwenswarm/extensions_v2/event_types/session_turn_failure.py`：

- `SessionTurnFailure`：输入模型，字段见 S_28。
- `SessionTurnFailureOutput`：CORE 返回的回执。
- `build_turn_failure(...)`：把一个运行时事件整理成输入模型；不是失败事件时返回 `None`。
- `session_turn_failure_core`：校验输入类型并返回回执。
- `register_session_turn_failure_event(bus)`：登记事件类型。
- `notify_turn_failure(failure, metadata=...)`：用后台任务发布事件，返回该任务；没有扩展总线或事件循环时返回 `None`。

`extensions_v2/bootstrap.py` 在 `register_event_types` 中调用登记函数。

### 4.2 请求层发布

`jiuwenswarm/server/worker/execution_requests.py` 新增三个方法：

- `_report_turn_failure(request, event, started=...)`：构造与客户端收到的相同的载荷（失败事件改写为 `chat.error`，并补上模型错误分类得到的错误码），调用 `build_turn_failure` 和 `notify_turn_failure`，返回是否已安排通知。
- `_is_heartbeat_request(request)`：请求参数的 `automation.kind` 是否为 `heartbeat`。
- `_turn_failure_metadata(request)`：通知附带的上下文，含 `channel_id` 和请求元数据中的 `ws_id`（有则带）。

接入点：

- `_handle_stream_impl`：每帧发送成功后，若尚未报告过失败，调用 `_report_turn_failure`，`started` 取「本帧之前已发送过其他帧」。
- `_handle_unary_impl`：每个事件发送后做同样的调用，`started` 取「本事件之前已发送过其他事件」。

### 4.3 插件侧

内置插件目录 `jiuwenswarm/resources/builtin_extension_pks/user-feedback/`：

- `user_feedback/turn_errors.py`：解析事件输入、判断是否忽略、生成去重标识和预填描述、持久化已提示的标识。
- `user_feedback/extension.py`：激活时确认宿主带有事件模块，再订阅 `session.turn_failed`。收到事件后，把「这一轮执行出错了」和「提交反馈」按钮渲染到 `message.error.actions` 中实例标识等于该轮请求 ID 的位置，即这一轮报错提示条的内部右侧；两者自身不带边框和底色。位置尚未显示时，等它的 `ui.ready` 到达后再渲染；该位置再次显示时，已提交的轮次显示「已反馈」。用户点「提交反馈」时，在发起点击的浏览器连接上打开问题反馈表单（与侧栏手动反馈是同一个表单），描述预填错误信息、错误码、请求 ID 和原始错误，日志默认勾选，联系方式选填。提交成功后清除该轮的待处理记录，在原位置显示「已反馈」并持久保存；在表单里返回、取消或提交失败时，按钮保留。联系方式每次打开表单时都留空，由用户自行填写，提交后也不保存。
- 点击事件的目标是会话级位置，本身不带浏览器连接；插件从事件上下文的 `ws_id` 取得连接，再定位该连接的侧栏实例。
- 日志按会话筛选：日志行用 `session_id=` 标明所属会话，工具调用的参数等内容随会话 ID 一起写入。从报错入口提交的反馈只附带出错会话的日志行和不属于任何会话的日志行；从侧栏提交的反馈只附带不属于任何会话的日志行。Worker 的错误输出不标明会话，按进程整体上传。读取文件尾部时，开头被截断的那一行不传。
- 窗口状态：窗口关闭或提交成功时清除已填写的描述、联系方式和关联的出错信息；每个浏览器连接的窗口状态在 30 分钟没有操作后被删除。宿主在浏览器连接断开时不通知插件，这是插件能做到的清理方式。
- 侧栏入口：图标按钮在上、文字标签在下，与侧栏其他入口的排法一致。侧栏宽 72px（窄屏 56px），图标在左、文字在右的按钮在英文界面下会被裁掉。

### 4.4 网页端的入口位置

对话按轮次组织，报错是所属轮次里的一条系统消息。网页端的改动：

- 收到 `chat.error`、普通对话的 `execution.error`，或从历史记录恢复报错消息时，消息上带上这一轮的请求 ID（`turnErrorRequestId`）。
- 槽位目录 `slots.json` 新增 `message.error.actions`（会话范围，`list`，横向排列）。渲染带请求 ID 的报错消息时，在报错提示条内部右侧挂载这个槽位，实例标识就是这一轮的请求 ID。它与回复位置一样列入 `MESSAGE_SLOTS`：只接受当前已挂载的实例，页内视图只收到该轮请求 ID 对应的帧。
- 槽位属于报错消息所在时间线的会话，沿用 `conversation.session.content.after` 的会话归属规则：由时间线给出会话 ID，不读取全局的当前会话；静态历史预览和工作区块不挂载交互槽位，因此也不挂载这个槽位。
- 报错消息（带 `turnError` 的系统消息）显示为通栏的报错提示条：报错文字在左侧，可以换行；操作区在右侧。其他系统通知保持原来的居中气泡。

`conversation.turn.footer.actions` 的挂载方式不变，仍在助手回复下方；反馈插件不向它渲染。宿主不判断一轮是否显示助手回复，也不区分团队模式，入口显示在哪里由插件选择的槽位决定。

插件的测试从发布目录移到 `tests/unit_tests/extensions_v2/builtin_plugins/`，安装时使用发布目录本身，发布包中不再包含测试文件。

## 5. 影响面与实施

| 修改点 | 内容 |
| --- | --- |
| `event_types/session_turn_failure.py` | 新增 |
| `extensions_v2/bootstrap.py` | 登记新事件 |
| `server/worker/execution_requests.py` | 流式、非流式两条路径的发布接入及三个辅助方法 |
| `resources/builtin_extension_pks/user-feedback/` | 新增 `turn_errors.py`；修改 `extension.py`、`submitter.py`、`texts.py`、`manifest.json`、`README.md`、`CAPABILITY_CHOICES.md`；移除包内 `tests/` |
| `channels/web/frontend/src/types/message.ts`、`hooks/useWebSocket.ts`、`features/historyRestore.ts` | `chat.error` 和普通对话的 `execution.error` 报错消息带上这一轮的请求 ID；恢复历史报错消息时读出请求 ID |
| `resources/extensions_v2/webui/slots.json` | 新增槽位 `message.error.actions` |
| `channels/web/frontend/src/features/webuiExtensionsV2/pageInstances.ts` | `message.error.actions` 列入 `MESSAGE_SLOTS` |
| `channels/web/frontend/src/components/ChatPanel/MessageItem.tsx`、`MessageList.tsx` | 报错消息显示为通栏的报错提示条；带请求 ID 的报错消息在提示条内部右侧挂载 `message.error.actions`，会话取自时间线，静态历史预览不挂载 |
| `extensions_v2/webui/README.md`、`README_EN.md`、`docs/features/F_07_ui-contributions.md`、`docs/specs/S_17_webui-component-props.md`、`docs/zh/extension/5. 【前端】前端扩展.md` | 登记新槽位及其 `instanceKey` 规则 |
| `tests/unit_tests/extensions_v2/test_session_turn_failure.py` | 新增 |
| `tests/unit_tests/extensions_v2/builtin_plugins/` | 新增，原插件测试迁入并补充报错反馈的用例 |
| S_28 | 新增，事件契约 |

文档同步：事件契约记录在 S_28；插件的能力选择和使用说明随插件目录一起维护；位置的挂载规则补充在网页端界面贡献的文档中。

## 6. 兼容与迁移

- 事件是新增的通知，没有已有消费方；错误处理、历史写入和前端展示的代码路径不变，成功的轮次没有额外开销。
- 旧宿主上的反馈插件：没有事件模块时不订阅。插件的界面项声明在 `message.error.actions` 上，宿主没有该槽位时整包界面项不发布，所以插件与提供该槽位的宿主版本一同发布。
- 反馈插件改为内置交付后始终开启；此前手动安装的同 ID 普通插件只保留内置的一份在运行。

## 7. 验证设计、执行记录与结论

### 7.1 验证设计

| 验证点 | 通过条件 |
| --- | --- |
| 事件契约 | CORE 接受合法输入并返回回执，拒绝其他输入；类型只能登记一次 |
| 失败判定 | `chat.error`、失败的 `runtime.error`、`team.error`、`team.interact.failed` 生成通知；成功事件不生成 |
| 请求层触发 | 从流式和非流式处理入口进入，失败帧发送后发出一次通知，字段与请求和载荷一致 |
| 不触发的情况 | 首帧失败、心跳任务、成功轮次不发出通知 |
| 故障隔离 | 没有扩展总线、不在事件循环中、插件处理函数抛异常时，请求处理不受影响 |
| 插件行为 | 出错那一轮的报错提示条内显示「提交反馈」入口且不弹出窗口；位置稍后才显示时入口随后出现；点击后打开预填的问题反馈表单并可提交；提交成功后原位置显示「已反馈」，同一错误不再提供入口；在表单里取消或提交失败后入口保留；后台与登录类错误不显示入口；联系方式每次都留空；从侧栏打开的表单不标记任何轮次 |
| 插件声明的槽位 | 清单中的报错反馈界面项与处理器使用同一个槽位 `message.error.actions`；插件不在 `conversation.turn.footer.actions` 上声明界面项 |
| 日志的会话范围 | 从侧栏提交的反馈只带不属于任何会话的日志行；从报错入口提交的反馈另外带上出错会话的日志行；其他会话的日志行不出现；被截断的开头一行不传 |
| 窗口状态的清理 | 窗口关闭或提交成功后，状态里不再有描述和联系方式；超过 30 分钟没有操作的状态被删除 |
| 侧栏入口的排法 | 入口由纯图标按钮和下方的文字标签组成，按钮带 `aria-label` |
| Worker 错误输出的目录 | 从宿主的 `get_worker_output_logs_dir()` 给出的目录读取 |
| 网页端的入口位置 | 带请求 ID 的报错消息显示为通栏的报错提示条，并在内部右侧挂载该轮请求 ID 对应的 `message.error.actions`；其他系统通知外观不变。挂载规则没有新增自动化测试，由用户在真实运行中确认（见 7.2） |

### 7.2 实际执行与证据

环境：Windows，仓库根目录。Python 测试在 conda 环境 `jiuwenclaw`（Python 3.12，已按锁文件同步依赖）执行 `python -m pytest`，均带 `--no-cov -p no:cacheprovider`；前端测试与构建在 `jiuwenswarm/channels/web/frontend` 执行。

| 命令 | 结果 |
| --- | --- |
| `python -m pytest tests/unit_tests/extensions_v2/test_session_turn_failure.py tests/unit_tests/extensions_v2/builtin_plugins` | 46 项通过（事件 14 项、插件 32 项），其中一项从请求层的报告方法进入，经事件总线到出错轮次下方的入口和预填的表单 |
| `npm run test:build-turn-timeline` | 28 项通过 |
| `npm run build` | 类型检查与构建通过 |
| `python -m pytest tests/unit_tests/extensions_v2 tests/unit_tests/agentserver/test_session_messaging.py tests/unit_tests/agentserver/test_session_message_pause.py tests/unit_tests/agentserver/test_execution_services.py` | 2696 项通过，1 项跳过，用时 416 秒；执行于 rebase 到 `d1ac5f597` 之后、入口形态调整之前 |

用户实测（2026-12-24）：在真实运行的 WorkSwarm 中，只有工具调用、没有助手回复文字的出错轮次，报错位置出现了反馈入口（当时入口挂在报错气泡的下方，是外观调整之前的位置）。

用户实测（2026-12-29）：团队模式下出错的轮次，报错位置出现了反馈入口（当时入口挂在报错气泡的下方，是外观调整之前的位置）；从入口打开的表单里联系方式为空。

外观调整（2026-12-29）：按用户要求，报错消息由居中的窄气泡改为通栏的报错提示条，反馈入口从报错下方移到提示条内部右侧，入口自身不再带边框和底色。

用户实测（2026-12-29）：在真实运行的 WorkSwarm 中确认报错提示条的外观可以。当时入口只在没有助手回复的轮次和团队模式下位于提示条内，有助手回复的轮次仍在回复下方。

按检视意见调整（2026-12-29）：宿主改为提供通用槽位 `message.error.actions`，移除为反馈业务加入的入口标记、助手回复存在性判断和团队模式判断；入口改由插件渲染到这个槽位，因此有助手回复的轮次也在报错提示条内。报错提示条的外观只作用于报错消息，其他系统通知恢复为居中的气泡。这次调整后的实际显示效果尚未在真实运行中确认。

按检视意见调整（2026-12-30）：槽位的会话归属、`execution.error` 报错消息的请求 ID、日志的会话范围、窗口状态的清理、Worker 错误输出的目录和侧栏入口的排法六处按上文修改。其中日志的会话范围用本机真实的日志核对过：从侧栏提交时，筛选后的日志里没有带会话 ID 的行；Worker 错误输出改为从 `logs/worker/` 读取到当天的文件。侧栏入口的新排法、`execution.error` 报错时入口的显示和静态历史预览中不显示入口，尚未在真实运行中确认。

未执行：

- 打包后的发布版本（源码目录被打包进安装包）中的事件登记、插件订阅与网页端入口位置。
- 确认 Gateway 是否在对话请求的元数据中携带 `ws_id`；未携带时插件在该会话已挂载侧栏的全部连接上打开表单。
- 真实运行中从入口提交一次反馈、原位置显示「已反馈」的完整过程（这一段由自动化测试覆盖）。
- 英文界面下预填描述的标签语言。标签按界面语言生成，这一部分只有自动化测试。

### 7.3 验证结论

单元层面的事件契约、请求层触发、插件行为和槽位目录符合 S_28 与本方案。报错提示条的外观已由用户在真实运行中确认。入口改到通用槽位 `message.error.actions` 之后，有助手回复的轮次也在报错提示条内、其他系统通知恢复为居中的气泡，这两点尚未在真实运行中确认。

## 8. 遗留

- 失败帧恰是该请求第一帧的真实执行失败不会被报告，例如运行时在发出任何过程事件之前就崩溃。当前判定无法区分这种失败与执行前的拒绝。
- 网页端只在报错消息带有这一轮的请求 ID 时才在报错提示条内挂载 `message.error.actions`。旧版本写入的历史记录若没有请求 ID，重新打开会话时不显示入口。
- 未使用的入口只保存在插件进程的内存中，WorkSwarm 重启后不再出现；已提交的记录持久保存。
- 历史记录中的 `execution.error` 记录在重新打开会话时不会还原成带请求 ID 的报错消息，这类报错的入口只在当次运行中显示；`chat.error` 的历史记录不受影响。
- Worker 的错误输出不标明会话，报错反馈和手动反馈都按进程整体上传，其中可能有其他会话的错误文本。
- 浏览器连接断开时插件收不到通知，断开时尚未关闭的窗口状态要到 30 分钟后、下一次有人操作插件时才被删除。
- `background` 字段当前恒为 `False`，只有在以后增加后台任务的发布点时才会用到。
