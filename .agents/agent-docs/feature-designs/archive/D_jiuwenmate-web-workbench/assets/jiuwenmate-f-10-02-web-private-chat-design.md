---
title: JiuwenMate F_10_02 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_10_02_web-private-chat
---

# JiuwenMate F_10_02 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate Web 私聊会话与历史交互。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_10_02_web-private-chat](../../../../implementation-records/F_20261014_jiuwenmate-web-workbench_history-and-state.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

F_10 完成后，同事页可以管理同事，但发送按钮不可用：AgentServer 没有持有 `AgentManager`，也没有私聊、历史与状态接口。JM-07 的调度器与执行驱动只在单测中运行。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 在同事页发送消息 | 按钮不可用 | 消息进入该同事的 Web 会话，页面立即显示“排队中”或“处理中” |
| 处理结束 | 不适用 | 页面显示被 final 采纳的回复，或显示“无需回复”“已停止”“处理失败”等结果 |
| 关闭或刷新页面、连接断开 | 不适用 | 服务端继续执行；重新打开或重连后查询到结果（JM-10-V-02） |
| AgentServer 重启 | 不适用 | 排队中的消息在新进程中继续执行；重启时正在执行的消息显示“已停止”或“处理已中断” |
| 执行中途的候选输出 | 不适用 | 不显示为回复；只有 final 的 `output_refs` 所引用的消息输出才显示（JM-10-V-03） |
| 模型正在生成回复 | 不适用 | 页面逐段显示模型当前输出的文字（草稿），final 后改为显示采纳的回复（JM-10-V-04） |
| 回复含 Markdown | 不适用 | 加粗、列表、代码块等按 Markdown 渲染，不显示原始符号（JM-10-V-04） |
| 重复提交同一条消息 | 不适用 | 返回同一个 Request，不重复执行 |
| 管理聊天侧栏中的会话 | 会话列表状态未持久化，缺少完整行内操作 | 每个会话显示员工名和最近一条消息；置顶会话单独分组；每行菜单支持重命名、置顶 / 取消置顶和删除；刷新后置顶状态保留（JM-10-V-05） |

### 2.3 本次范围与非目标

- 本次包含：`AgentManager` 接入 AgentServer 生命周期；私聊、历史、状态与会话管理接口；删除同事改为经由 `AgentManager`；前端私聊区的发送、历史、轮询与重连重查；回复文字的流式推送与 Markdown 渲染（D-05、D-06，2026-10-14 补充）；会话的重命名、置顶、取消置顶和删除。
- 本次不包含：
  - 个人版 `chat.*` 事件与 `chatStore`（不变）；
  - 投递记录：本文只读取已保存的候选输出，不写入投递事实（JM-09）；
  - 停止 / 取消按钮（由 JM-12 接入，见 [F_12](../../../../implementation-records/F_20261014_jiuwenmate-request-dispatch-and-control_execution-commands.md)）；
  - 群聊记录与执行轨迹（由其他 JM 条目负责）；
  - IM 渠道与群记录（JM-08、S2a）。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
sequenceDiagram
    participant Page as 前端同事页
    participant Adapter as JiuwenMateWebAdapter
    participant Mgr as AgentManager
    participant Sch as SessionScheduler
    participant Repo as ExecutionRepository
    Page->>Adapter: jiuwenmate.chat.send {agent_id, text, message_id}
    Adapter->>Mgr: 首次调用时 start() 与 recover("local")
    Adapter->>Mgr: submit_direct_message
    Mgr->>Sch: accept(会话, 当前版本快照, source_ref="web:message_id")
    Adapter-->>Page: {request}（排队中 / 处理中）
    Note over Sch: 执行在 AgentServer 内继续，不依赖页面连接
    loop 请求未结束
        Page->>Adapter: jiuwenmate.request.get {request_id}
        Adapter->>Mgr: request_view
        Mgr->>Repo: 状态、执行日志、final 引用的候选输出
        Adapter-->>Page: {request}
    end
    Page->>Adapter: 重连后 jiuwenmate.chat.history {agent_id}
```

流式补充（D-05）：core 每个模型输出片段产生 `reply.delta`，每次模型调用结束产生 `model.completed`。`HostCommitPort` 记录事件时通知适配器的推送发布器；发布器把片段合并约 30 毫秒，经 `send_push` → Gateway → `WebChannel` 按 `ws_id` 送到最近访问该同事的 Web 连接，事件名为 `jiuwenmate.chat.stream`。

### 4.2 关键决策

#### D-01 运行时随首次调用启动，随 AgentServer 停止关闭

- 选择与依据：与 F_10 的同事服务一致，首次调用私聊、历史、状态或删除接口时才创建 `AgentManager`，并执行 `start()` 与 `scheduler.recover("local")`，使上一进程遗留的排队消息继续执行。AgentServer 持有同一个适配器实例；`_stop_main_services` 调用其 `aclose()`，停止仍在执行的 Execution，之后的调用重新启动运行时。
- 实现体现：`JiuwenMateWebAdapter._runtime()`、`aclose()`；`agent_ws_server.py`；验证见 JM-10-V-02。

#### D-02 Web 消息以 `message_id` 去重

- 选择与依据：前端为每条消息生成 `message_id`，发送失败后重发同一内容时沿用该编号；服务端以 `web:<message_id>` 作为 `source_ref`，由 `accept_request` 去重。网络失败后的重试因此不会产生第二个 Request。
- 实现体现：`AgentManager.submit_direct_message`、`usePrivateChat.ts`；验证见 JM-10-V-01。

#### D-03 回复只取 final 采纳的消息输出

- 选择与依据：执行中途的 `output.proposed` 只是候选。视图从该 Request 最后一次 Execution 的终止事件读取 `output_refs`，按顺序取出 `share_mode="message"` 的候选文本；没有终止事件时回复为空。PAUSED 不带回复，原因取 `detail`。
- 代价与成立条件：不记录投递事实；JM-09 接入 Web 投递后，改为显示已投递的消息。
- 实现体现：`AgentManager._view`；验证见 JM-10-V-03。

#### D-04 页面轮询作为兜底（2026-10-14 修订）

- 选择与依据：请求为“排队中”或“处理中”时，页面每 1.5 秒查询一次这些请求；连接恢复（`webClient` 状态重新变为 `ready`）后重新查询历史。个人版事件与 `chat.*` 链路不受影响。原决策为“不新增推送事件”；D-05 引入推送后，轮询保留为兜底，用于补齐断线期间漏收的推送与结束状态。
- 实现体现：`usePrivateChat.ts`、`JiuwenMateApp.tsx`；验证见 JM-10-V-02。

#### D-05 回复片段经服务端推送，查询结果中的草稿用于补齐

- 选择与依据：`jiuwenmate.chat.send` 立即返回，不能像个人版 `chat.send` 那样把流绑定在请求上，因此改用 AgentServer 已有的 `send_push`。
  - 来源：`HostCommitPort` 增加可选观察者，事件被接受后通知；观察者异常只写日志，不影响执行与落库。
  - 接收者：发送、历史或状态查询带来的 `metadata.ws_id`。每个同事最多记录 8 个连接，按最近访问保留。推送不带 `session_id`，Gateway 按 `ws_id` 定向投递，不进入个人版会话路由。
  - 内容：`kind` 为 `delta`（文字片段）、`segment`（一次模型调用结束）或 `ended`（执行终止），并携带 `agent_id`、`request_id`、`execution_id`、`seq`、`text`。同一执行连续的片段在约 30 毫秒内合并为一次推送。
  - 补齐：未结束请求的 `RequestView.draft` 由最近一次执行日志计算，包含当前模型调用的文字及其 `seq`。由于普通事件在后台写库，查询结果可能落后于推送，前端只在查询草稿的 `seq` 更新时替换本地草稿。收到 `ended`、或收到未列出请求的片段时，前端立即查询该请求。
- 代价与成立条件：每次推送在 Gateway 写一条 INFO 日志；漏收的推送由下一次查询补齐，最多延迟一个轮询周期。草稿只是进行中的显示，最终回复仍以 D-03 为准。
- 实现体现：`ports/commit.py`、`AgentManager`（`on_event`、`ReplyDraft`）、`web_adapter.StreamPublisher`、`agent_ws_server.py`、`web_connect.py` 的 `_WEB_FULL_PAYLOAD_EVENT_TYPES`、前端 `applyStreamEvent`、`mergeChatRequest`、`usePrivateChat.ts`；验证见 JM-10-V-04。

#### D-06 回复与草稿按 Markdown 渲染

- 选择与依据：模型输出为 Markdown。回复与草稿使用前端已有的 `MarkdownRenderer`，样式类与个人版消息相同（`chat-text chat-markdown`），草稿传入 `isStreaming`，以便未闭合的代码块正常显示。用户消息仍按纯文本显示。
- 实现体现：`pages/ColleagueWorkspacePage.tsx`、`jiuwenmate.css`；验证见 JM-10-V-04。

#### D-07 会话管理状态由服务端持久化（2026-10-22 补充）

- 选择与依据：每个同事可有多条独立 Web 会话，聊天侧栏显示员工名及最近一条消息，并按置顶状态分组。头像与标题组垂直居中于会话行，选中背景在行内居中；每行的三点菜单提供重命名、置顶 / 取消置顶和删除。置顶状态写入 Web 会话 SQLite 表，刷新或重启后仍保持；旧数据库通过增加带默认值的 `pinned` 列迁移。
- 实现体现：`web_conversations.py` 的 `WebConversationStore` 与 `set_pinned`、`web_adapter.py` 的 `jiuwenmate.conversation.pin`、前端 `jiuwenmateApi.ts` 和 `ColleagueWorkspacePage.tsx`；验证见 JM-10-V-05。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 关键差异 | 拒绝原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-04 新增推送事件 | 更新更及时 | 初版不采用；2026-10-14 负责人要求流式输出后改为采用（D-05） | 已重新评估 |
| R-04 / D-05 只靠更快的轮询读取草稿 | 只改一层 | 文字成批出现，体验不接近个人版；普通事件后台写库，查询还会滞后 | 推送链路不可用时 |
| R-02 / D-03 显示全部候选输出 | 实现更简单 | 会把中间文本误报为最终结果（V-03） | 无 |
| R-03 / D-01 AgentServer 启动时创建运行时 | 重启后立即恢复排队消息 | 未使用同事页时也打开数据库并启动后台任务 | 定时任务（JM-13）需要无页面时运行 |

## 5. 详细设计

### 5.1 模块责任

- `ExecutionRepository.find_session`：只读查找会话，不存在时返回 `None`，历史查询不创建会话。
- `AgentManager.create_default`：在 `PersistentAgentService.create_default` 相同的数据目录下打开 `agents.sqlite3`。
- `AgentManager.submit_direct_message`：读取当前发布版本快照，解析会话，构造 `direct_message` 输入并交给调度器；输入不合法时返回 `BAD_REQUEST`。
- `AgentManager.conversation_requests`、`request_view`：返回 `RequestView`，字段见 5.2。
- `JiuwenMateWebAdapter`：同事管理方法仍在线程中调用同事服务；删除、私聊、历史、状态经由运行时；`PersistentContractError` 与 `PersistentAgentError` 的错误码原样返回。
- 前端 `jiuwenmateApi.ts`：新增 `sendMessage`、`history`、`getRequest`，以及状态解释 `chatPhase`、`isPending` 与合并 `mergeChatRequest`。
- 前端 `usePrivateChat.ts`：历史加载、轮询、重连重查与发送去重；订阅 `jiuwenmate.chat.stream` 并更新当前同事请求的草稿。
- `HostCommitPort` 观察者、`AgentManager` 的 `on_event` 与 `ReplyDraft`、`web_adapter.StreamPublisher`：见 D-05。
- 前端 `ColleagueWorkspacePage.tsx`、`ConversationComposer.tsx`：私聊区展示与发送（Enter 发送，Shift+Enter 换行）。输入框右下角显示该员工配置中的模型名称，不显示 Auto。

### 5.2 接口

| 方法 | 参数 | 返回 `payload` |
| --- | --- | --- |
| `jiuwenmate.chat.send` | `agent_id`、`text`、`message_id` | `{request: RequestView}` |
| `jiuwenmate.chat.history` | `agent_id` | `{requests: RequestView[]}`，按接收顺序 |
| `jiuwenmate.request.get` | `request_id` | `{request: RequestView}` |
| `jiuwenmate.conversation.pin` | `agent_id`、`conversation_id`、`pinned` | `{conversation: WebConversation}`；`pinned` 必须为布尔值 |


`draft`：请求未结束且最近一次执行已有模型输出时为 `{execution_id, seq, text, closed}`，否则为 `null`。`text` 是最近一次模型调用的文字；`closed` 表示该调用已结束，下一片段开始新的文字。

推送事件 `jiuwenmate.chat.stream` 的 payload：`event_type`、`kind`（`delta` / `segment` / `ended`）、`agent_id`、`request_id`、`execution_id`、`seq`、`text`（仅 `delta` 非空）。

Web 会话固定为 `ConversationRef.web("local")`；访问快照的主体为 `local`，范围为 `direct_message`；发送者名称为“用户”。

`WebConversation` 包含 `conversation_id`、`agent_id`、`title`、`created_at`、`updated_at`、`pinned`。会话列表先按 `pinned` 降序，再按更新时间倒序；前端分为“置顶”和“会话”两组。会话行的三点菜单分别调用重命名、置顶切换与删除操作。

### 5.3 页面状态

| `status` / `running` / `outcome` | 页面显示 |
| --- | --- |
| `queued` | 排队中 |
| `dispatched`，`running=true` | 处理中 |
| `dispatched`，`running=false` | 服务重启，处理已中断 |
| `ended` | 按 `outcome` 显示；`completed` 且有回复时只显示回复，无回复时显示“同事没有回复消息” |

排队中或处理中的请求有草稿文字时，在状态之上显示草稿。

### 5.8 异常处理

- 发送失败：保留草稿并显示原因；重发同一内容沿用原 `message_id`。
- 历史加载失败：显示原因；连接恢复后自动重查。
- 单次轮询失败：保留当前显示，下一轮继续查询。
- 推送失败或连接断开：发布器只写日志；页面由轮询与重连后的历史查询补齐。
- 执行入口抛出异常（如模型配置错误）：结果为“处理失败”，页面不显示原因（执行驱动只把异常写入日志）。

## 6. 影响面与实施设计

| 实施项 | 文件 | 修改内容 | 验证产物 |
| --- | --- | --- | --- |
| I-01 | `execution_repository.py` | 新增 `find_session` | JM-10-V-01 |
| I-02 | `agent_manager.py` | `create_default`、`submit_direct_message`、`conversation_requests`、`request_view`、`RequestView` | JM-10-V-01、V-03 |
| I-03 | `web_adapter.py` | 运行时启动与关闭；私聊、历史、状态、会话列表与管理方法；删除同事经由 `AgentManager` | JM-10-V-01、V-02、V-05 |
| I-04 | `agent_ws_server.py` | 保存适配器实例并在两处注册；停止服务时调用 `aclose()` | JM-10-V-02 |
| I-05 | `message.py`、`app_web_handlers.py` | 三个 `ReqMethod`；加入两个转发集合 | JM-10-V-01 |
| I-06 | 前端 `jiuwenmateApi.ts`、`usePrivateChat.ts`（新增）、`JiuwenMateApp.tsx`、`pages/ColleagueWorkspacePage.tsx`、`components/ConversationComposer.tsx`、`jiuwenmate.css`、中英文文案 | 私聊区接入 | JM-10-V-01 |
| I-07 | [`test_web_private_chat.py`](../../../../../../tests/unit_tests/server/jiuwenmate/test_web_private_chat.py)、[`test_web_disconnect.py`](../../../../../../tests/integration_tests/jiuwenmate/test_web_disconnect.py)（新建目录）、前端 `tests/jiuwenmateApi.test.mjs` | 单测、集成测试与前端接口测试 | — |
| I-08 | [`test_web_real_core.py`](../../../../../../tests/integration_tests/jiuwenmate/test_web_real_core.py)（新增）；`test_core_contract.py` 删除“core 执行尚未开放”的 canary；`test_core_contract.py`、`test_budget_port.py` 的 core 端口导入改为 `openjiuwen.harness.persistent_agent.ports`（core 已移除内层 `persistent_agent.persistent_agent` 包） | core 接通后的正式执行验收 | JM-10-V-01～V-03 |

| I-09 | `ports/commit.py`、`agent_manager.py`、`web_adapter.py`、`agent_ws_server.py`、`web_connect.py`；前端 `jiuwenmateApi.ts`、`usePrivateChat.ts`、`JiuwenMateApp.tsx`、`pages/ColleagueWorkspacePage.tsx`、`jiuwenmate.css`；测试 `test_commit_port.py`、`test_web_private_chat.py`、`test_web_real_core.py`、[`test_web_channel_jiuwenmate_stream.py`](../../../../history/README.md#source-cb3a8f84c83e)（新增）、`tests/jiuwenmateApi.test.mjs` | 流式推送与 Markdown 渲染（D-05、D-06） | JM-10-V-04 |
| I-10 | `web_conversations.py`、`web_adapter.py`、`message.py`；前端 `jiuwenmateApi.ts`、`useConversations.ts`、`workspaceState.ts`、`pages/ColleagueWorkspacePage.tsx`、`jiuwenmate.css`、中英文文案；置顶持久化、迁移、列表分组和行内菜单测试 | 会话置顶管理与选中背景稿件对齐（D-07） | JM-10-V-05 |

兼容核对：个人版方法与事件不变；新增方法与推送事件均以 `jiuwenmate.` 开头。`_WEB_FULL_PAYLOAD_EVENT_TYPES` 只增加一项，不影响其他事件的裁剪。

