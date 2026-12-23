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
  - jiuwenswarm/channels/web/frontend/src/features/chatTimeline/buildTurnTimeline.ts
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageList.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx
designs:
  - D-20261222-1000-session-turn-failed
---

# 会话执行失败通知事件与内置反馈插件的报错反馈

## 1. 元信息

| 项 | 值 |
| --- | --- |
| 建档日期 | 2026-12-23 |
| 范围 | `jiuwenswarm/extensions_v2` 新增通知事件 `session.turn_failed`；`jiuwenswarm/server/worker` 在请求层发布该事件；内置的「用户反馈」插件订阅该事件，在出错的轮次下方提供「提交反馈」入口；网页端在出错轮次没有助手回复时，在报错消息下方提供该位置 |
| 设计依据 | [D-20261222-1000-session-turn-failed](../designs/archive/D_20261222_1000_session-turn-failed/design.md) |
| 方案成熟度 | 已确认：方案与架构师对齐后实施，并按实施结果补建 D 文档；入口形态按用户 2026-12-24 的意见调整 |
| 状态 | 代码与单元验证完成；用户已在真实运行的 WorkSwarm 中确认没有助手回复的出错轮次也显示入口 |
| 设计依据 | [S_28_session-turn-failed](../specs/jiuwenswarm/extensions_v2/S_28_session-turn-failed.md) |
| 关联 feature | [F_20261215_2310_builtin_system_plugins](F_20261215_2310_builtin-system-plugins.md)（反馈插件按该机制内置交付） |
| 验证摘要 | 事件测试 14 项、插件测试 32 项（含日志收集测试）全部通过；网页端类型检查、构建和轮次时间线的 28 项测试通过；请求处理相关回归 2696 项通过 |
| Refs | 无 |

## 2. 背景、目标与范围

### 2.1 背景与问题

用户体验反馈方案要求：会话执行出错时在出错的轮次提供反馈入口，点击后进入问题反馈表单，描述预填错误信息、错误码、请求 ID 和原始错误，用户不需要自己填写；同一错误只提供一次入口；定时（心跳）任务的出错和会单独弹出登录框的出错不提供入口。

入口形态经过一次调整：最初是在回复下方显示一行询问和「反馈这个问题」「不用了」两个按钮；用户要求参考 officeAce 的报错反馈，先改为「提交反馈」按钮加只读的「反馈上报」确认窗，随后用户决定点击后仍打开手动反馈的问题反馈表单（描述已预填），最终采用这一形态。

平台此前没有任何扩展事件向插件报告「一轮执行失败」：

- 出错记录写入历史时会触发 `session.append`，但 `chat.error` 记录已被转成普通的 assistant 消息，事件中没有错误类型、错误码和请求 ID；团队模式和子代理的记录不经过这条路径。
- `session.end` 只在会话运行结束时触发，不区分成败；`session.state` 只能查询。
- 前端收到的 `chat.error` 帧不是扩展事件，浏览器侧的插件没有调用后端插件的通道，无法触发日志收集和提交。

### 2.2 目标与关键场景

- 一轮对话执行失败、错误显示到页面之后，插件收到一条带错误详情的通知，并在那一轮下方显示「提交反馈」入口：有助手回复时在回复下方，没有助手回复时在报错行下方；团队模式下一律在报错行下方。不自动弹出窗口。
- 用户点击入口后，打开手动反馈使用的问题反馈表单，描述已预填错误信息，提交沿用现有的反馈链路。提交成功后入口显示为「已反馈」。

### 2.3 本次范围与非目标

范围：

- 新增通知事件 `session.turn_failed` 及其在请求层的发布。
- 内置「用户反馈」插件的报错反馈：订阅、过滤、去重、预填。
- 网页端在出错的轮次没有显示助手回复时，在报错消息下方挂载 `conversation.turn.footer.actions`。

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
| 入口的呈现方式 | 出错那一轮下方的「这一轮执行出错了」和「提交反馈」按钮，不弹出窗口 | 用户要求不弹窗。宿主在每条助手回复下方提供 `conversation.turn.footer.actions`，其实例标识就是该轮的请求 ID，与事件携带的请求 ID 一致。一轮没有显示助手回复时，网页端在同一轮的报错消息下方挂载这个位置，见 4.4 |
| 团队模式下的入口位置 | 一律在报错行下方，不论团队负责人有没有输出回复 | 团队负责人的回复不是助手消息，网页端不在它下方挂载 `conversation.turn.footer.actions`；一轮里还可能有多个成员的消息和工具调用，入口跟在某一条回复后面没有稳定的位置。报错行在这一轮末尾，入口紧跟其后，位置稳定。经用户确认采用这一设计（2026-12-29） |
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
- `user_feedback/extension.py`：激活时确认宿主带有事件模块，再订阅 `session.turn_failed`。收到事件后，把「这一轮执行出错了」和「提交反馈」按钮渲染到 `conversation.turn.footer.actions` 中实例标识等于该轮请求 ID 的位置，紧跟在出错的这一轮下方；两者放在一个带边框的小块里，边框和底色使用网页端报错行的主题颜色。位置尚未显示时，等它的 `ui.ready` 到达后再渲染；该位置再次显示时，已提交的轮次显示「已反馈」。用户点「提交反馈」时，在发起点击的浏览器连接上打开问题反馈表单（与侧栏手动反馈是同一个表单），描述预填错误信息、错误码、请求 ID 和原始错误，日志默认勾选，联系方式选填。提交成功后清除该轮的待处理记录，在原位置显示「已反馈」并持久保存；在表单里返回、取消或提交失败时，按钮保留。联系方式每次打开表单时都留空，由用户自行填写，提交后也不保存。
- 点击事件的目标是会话级位置，本身不带浏览器连接；插件从事件上下文的 `ws_id` 取得连接，再定位该连接的侧栏实例。

### 4.4 网页端的入口位置

对话按轮次组织，报错是所属轮次里的一条系统消息。网页端的改动：

- 收到 `chat.error` 或从历史记录恢复报错消息时，消息上带上这一轮的请求 ID（`turnErrorRequestId`）。
- 组织轮次时间线时，给报错消息加上入口标记（`turnFeedback`）。普通模式下，只有报错消息所属的轮次里没有显示同一请求的助手回复时才加标记；团队模式下，报错消息一律加标记。
- 渲染带标记的报错消息时，在报错内容下方挂载 `conversation.turn.footer.actions`，实例标识就是这一轮的请求 ID。

普通模式下有助手回复的轮次不变，入口仍在回复下方，这样同一个轮次只有一个位置，不会出现两个入口。团队模式下，团队负责人的回复不是助手消息，网页端不在它下方挂载这个位置，所以入口一律放在报错行下方，不论负责人有没有输出回复。

插件的测试从发布目录移到 `tests/unit_tests/extensions_v2/builtin_plugins/`，安装时使用发布目录本身，发布包中不再包含测试文件。

## 5. 影响面与实施

| 修改点 | 内容 |
| --- | --- |
| `event_types/session_turn_failure.py` | 新增 |
| `extensions_v2/bootstrap.py` | 登记新事件 |
| `server/worker/execution_requests.py` | 流式、非流式两条路径的发布接入及三个辅助方法 |
| `resources/builtin_extension_pks/user-feedback/` | 新增 `turn_errors.py`；修改 `extension.py`、`submitter.py`、`texts.py`、`manifest.json`、`README.md`、`CAPABILITY_CHOICES.md`；移除包内 `tests/` |
| `channels/web/frontend/src/types/message.ts`、`hooks/useWebSocket.ts`、`features/historyRestore.ts` | 报错消息带上这一轮的请求 ID |
| `channels/web/frontend/src/features/chatTimeline/buildTurnTimeline.ts` | 出错且没有显示助手回复的轮次（团队模式下是所有出错的轮次），给报错消息加上入口标记 |
| `channels/web/frontend/src/components/ChatPanel/MessageList.tsx`、`MessageItem.tsx` | 在带标记的报错消息下方挂载 `conversation.turn.footer.actions` |
| `extensions_v2/webui/README.md`、`README_EN.md`、`docs/features/F_07_ui-contributions.md`、`docs/zh/extension/5. 【前端】前端扩展.md` | 补充该位置在报错消息下方的挂载规则 |
| `tests/unit_tests/extensions_v2/test_session_turn_failure.py` | 新增 |
| `tests/unit_tests/extensions_v2/builtin_plugins/` | 新增，原插件测试迁入并补充报错反馈的用例 |
| S_28 | 新增，事件契约 |

文档同步：事件契约记录在 S_28；插件的能力选择和使用说明随插件目录一起维护；位置的挂载规则补充在网页端界面贡献的文档中。

## 6. 兼容与迁移

- 事件是新增的通知，没有已有消费方；错误处理、历史写入和前端展示的代码路径不变，成功的轮次没有额外开销。
- 旧宿主上的反馈插件：没有事件模块时不订阅，手动反馈照常可用。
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
| 插件行为 | 出错那一轮下方显示「提交反馈」入口且不弹出窗口；位置稍后才显示时入口随后出现；点击后打开预填的问题反馈表单并可提交；提交成功后原位置显示「已反馈」，同一错误不再提供入口；在表单里取消或提交失败后入口保留；后台与登录类错误不显示入口；联系方式每次都留空；从侧栏打开的表单不标记任何轮次 |
| 网页端的入口位置 | 出错的轮次没有显示助手回复时，在报错消息下方挂载该轮请求 ID 对应的位置；有助手回复的轮次不重复挂载；团队模式下出错的轮次一律挂载在报错消息下方。这一部分没有新增自动化测试，普通模式和团队模式都由用户在真实运行中确认（见 7.2） |

### 7.2 实际执行与证据

环境：Windows，仓库根目录。Python 测试在 conda 环境 `jiuwenclaw`（Python 3.12，已按锁文件同步依赖）执行 `python -m pytest`，均带 `--no-cov -p no:cacheprovider`；前端测试与构建在 `jiuwenswarm/channels/web/frontend` 执行。

| 命令 | 结果 |
| --- | --- |
| `python -m pytest tests/unit_tests/extensions_v2/test_session_turn_failure.py tests/unit_tests/extensions_v2/builtin_plugins` | 46 项通过（事件 14 项、插件 32 项），其中一项从请求层的报告方法进入，经事件总线到出错轮次下方的入口和预填的表单 |
| `npm run test:build-turn-timeline` | 28 项通过 |
| `npm run build` | 类型检查与构建通过 |
| `python -m pytest tests/unit_tests/extensions_v2 tests/unit_tests/agentserver/test_session_messaging.py tests/unit_tests/agentserver/test_session_message_pause.py tests/unit_tests/agentserver/test_execution_services.py` | 2696 项通过，1 项跳过，用时 416 秒；执行于 rebase 到 `d1ac5f597` 之后、入口形态调整之前 |

用户实测（2026-12-24）：在真实运行的 WorkSwarm 中，只有工具调用、没有助手回复文字的出错轮次，报错行下方出现了反馈入口。

用户实测（2026-12-29）：团队模式下出错的轮次，反馈入口显示在报错行下方；从入口打开的表单里联系方式为空。

未执行：

- 打包后的发布版本（源码目录被打包进安装包）中的事件登记、插件订阅与网页端入口位置。
- 确认 Gateway 是否在对话请求的元数据中携带 `ws_id`；未携带时插件在该会话已挂载侧栏的全部连接上打开表单。
- 真实运行中从入口提交一次反馈、原位置显示「已反馈」的完整过程（这一段由自动化测试覆盖）。
- 英文界面下预填描述的标签语言。标签按界面语言生成，这一部分只有自动化测试。

### 7.3 验证结论

单元层面的事件契约、请求层触发、插件行为和轮次时间线的组织符合 S_28 与本方案。没有助手回复的出错轮次显示入口、团队模式下入口位于报错行下方，以及表单的联系方式默认留空，已由用户在真实运行中确认。

## 8. 遗留

- 失败帧恰是该请求第一帧的真实执行失败不会被报告，例如运行时在发出任何过程事件之前就崩溃。当前判定无法区分这种失败与执行前的拒绝。
- 网页端只在报错消息带有这一轮的请求 ID 时才在报错行下方挂载入口。旧版本写入的历史记录若没有请求 ID，重新打开会话时不显示入口。
- 未使用的入口只保存在插件进程的内存中，WorkSwarm 重启后不再出现；已提交的记录持久保存。
- `background` 字段当前恒为 `False`，只有在以后增加后台任务的发布点时才会用到。
