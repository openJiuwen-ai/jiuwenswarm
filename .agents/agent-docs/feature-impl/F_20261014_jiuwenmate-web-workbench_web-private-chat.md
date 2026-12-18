---
title: F_10_02 JiuwenMate Web 私聊、历史与状态接入：实施与决策记录
id: F_20261107_1732_jiuwenmate-web-private-chat
type: F
author: cycong_1
author_note: 按 Git 最早可追溯的文档创建提交署名；保留正文原责任人、确认及验证记录，不代表代码 owner
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
files:
- jiuwenswarm/server/jiuwenmate/web_conversations.py
- jiuwenswarm/server/jiuwenmate/web_adapter.py
- jiuwenswarm/server/jiuwenmate/agent_manager.py
- tests/unit_tests/server/jiuwenmate/test_web_private_chat.py
designs:
- D-20261106-1713-jiuwenmate-web-private-conversations
design_note: 当前按独立目标归属本专题，首次归并标识及拆分沿革见正文；本次从本记录原文显式提取目标方案并建立当前整理关联；不表示原阶段已有该 D 或获得整体审批，原关联保存在
  legacy_designs / legacy_design_note
legacy_title: Web 私聊、历史与状态接入设计方案
legacy_designs: null
legacy_design_note: 历史设计关联待核实，不等同于没有关联设计；保留正文原架构及计划引用
legacy_files: []
legacy_id: F_10_02_web-private-chat
legacy_number: F_10_02
renamed_at: '2026-11-07T17:32:37+08:00'
id_time_basis: normalization
path_topic: jiuwenmate-web-workbench_web-private-chat
legacy_path: jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md
migration_source: jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md
migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
migration_blob: 923e6f749a113070831590585e040ce3e133b931
migration_sha256: 1236c14dafb7718ca7aa045736fe6dbc93eabb5d5fdf97e9e80d6794714638ab
path_date: '2026-10-14'
path_date_note: 原稿 jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
---

# Web 私聊、历史与状态接入设计方案

## 1. 元信息

| 项 | 值 |
| --- | --- |
| 建档日期 | 2026-10-14 |
| 范围 | jiuwenswarm：`server/jiuwenmate/agent_manager.py`、`execution_repository.py`、`ports/commit.py`（事件观察者）、`web_adapter.py`、`server/agent_ws_server.py`（适配器实例、推送与关闭）、`common/schema/message.py`、`gateway/channel_manager/web/app_web_handlers.py`、`gateway/channel_manager/web/web_connect.py`（完整 payload 白名单）；前端 `channels/web/frontend/src/features/jiuwenmate/` 与 jiuwenmate 文案 |
| 方案成熟度 | 已确认（按 jiuwenswarm 仓 `AGENTS.md` 的变更闸门先提交分析与改动方案，2026-10-14 经负责人确认；先于实现建档） |
| 计划条目 | [JM-10](../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)：Web 接入与同事页面；本文覆盖“私聊、历史、状态与断线续跑”子范围 |
| 负责人 | 常钰聪 |
| 状态 | 待验收（宿主组件与 core 正式执行入口均已验证，模型为替身；真实模型的浏览器验收待执行） |
| 设计依据 | [JiuwenMate 服务端架构设计](../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-architecture.md) 第 4.4 节“管理查询与状态解释” |
| 关联 feature | 前置：[F_10 Web 同事管理接入](F_20261014_jiuwenmate-employee-config-and-connections_web-colleague-management.md)、[F_07 会话调度与执行驱动](F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md)；Web 投递记录：JM-09 |
| 验证摘要 | 见第 8 节 |
| Refs | 无独立 issue；需求来源为开发计划 JM-10 |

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
  - 停止 / 取消按钮（由 JM-12 接入，见 [F_12](F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md)）；
  - 群聊记录与执行轨迹（由其他 JM 条目负责）；
  - IM 渠道与群记录（JM-08、S2a）。

## 3. 设计约束、假设与待决问题

- **已确认约束与依赖：**
  - 不修改 agent-core；不修改 `chat.send`、`chat.final`、`chat.session_result` 的顺序与 `chatStore`。
  - core 的 `execute_persistent_request` 依赖 PA-10（会话状态记录）与 PA-06（窗口装配）。两者在 core `jiuwenmate` 分支 `9eb336b4` 接通，均使用宿主已提供的 `window_backend` 端口（JM-05），宿主不需要新增端口。本地 `pyproject.toml` 与 `uv.lock` 的 core 版本随之改为 `9eb336b4`（这两个文件只在本地修改，不提交）。
  - 执行驱动把执行入口抛出的异常记录为结果 `failed`，原因只写日志。
- **负责人确认（2026-10-14）：**
  - 现在接线：以执行入口替身验证全部流程；core 接通前，真实发送如实显示“处理失败”。core 接通后，再以正式执行入口与模型替身补做验收（见 8.2）。
  - 回复来源：只读读取已保存的候选输出，不记录投递事实。
  - 更新方式：请求未结束时轮询；重连后重新查询；不新增推送事件。
- **负责人确认（2026-10-14，浏览器试用后）：** 回复文字应流式输出，Markdown 应渲染。采用“服务端推送 `jiuwenmate.chat.stream`，断线后以查询草稿补齐”的方案（D-05），改动跨 AgentServer、Gateway 与前端三层，不修改 agent-core；Markdown 使用前端已有的 `MarkdownRenderer`（D-06）。D-04 的“不新增推送事件”据此修订。
- **关键假设：** 与 F_10 相同，本机单用户，`namespace_id` 固定为 `local`。
- **待决问题：** 无。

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

`RequestView` 字段：`request_id`、`session_id`、`agent_id`、`message_id`、`text`、`received_at`、`status`（`queued` / `dispatched` / `ended`）、`outcome`（结束后为 `completed`、`ignored`、`paused`、`stopped`、`cancelled`、`failed`）、`running`（是否在本进程执行）、`replies`、`reason`、`draft`、`updated_at`。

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
| I-07 | [`test_web_private_chat.py`](../../../tests/unit_tests/server/jiuwenmate/test_web_private_chat.py)、[`test_web_disconnect.py`](../../../tests/integration_tests/jiuwenmate/test_web_disconnect.py)（新建目录）、前端 `tests/jiuwenmateApi.test.mjs` | 单测、集成测试与前端接口测试 | — |
| I-08 | [`test_web_real_core.py`](../../../tests/integration_tests/jiuwenmate/test_web_real_core.py)（新增）；`test_core_contract.py` 删除“core 执行尚未开放”的 canary；`test_core_contract.py`、`test_budget_port.py` 的 core 端口导入改为 `openjiuwen.harness.persistent_agent.ports`（core 已移除内层 `persistent_agent.persistent_agent` 包） | core 接通后的正式执行验收 | JM-10-V-01～V-03 |

| I-09 | `ports/commit.py`、`agent_manager.py`、`web_adapter.py`、`agent_ws_server.py`、`web_connect.py`；前端 `jiuwenmateApi.ts`、`usePrivateChat.ts`、`JiuwenMateApp.tsx`、`pages/ColleagueWorkspacePage.tsx`、`jiuwenmate.css`；测试 `test_commit_port.py`、`test_web_private_chat.py`、`test_web_real_core.py`、[`test_web_channel_jiuwenmate_stream.py`](../../../tests/unit_tests/channel/test_channel_regressions.py)（现存归并位置，见文末追溯补充）（新增）、`tests/jiuwenmateApi.test.mjs` | 流式推送与 Markdown 渲染（D-05、D-06） | JM-10-V-04 |
| I-10 | `web_conversations.py`、`web_adapter.py`、`message.py`；前端 `jiuwenmateApi.ts`、`useConversations.ts`、`workspaceState.ts`、`pages/ColleagueWorkspacePage.tsx`、`jiuwenmate.css`、中英文文案；置顶持久化、迁移、列表分组和行内菜单测试 | 会话置顶管理与选中背景稿件对齐（D-07） | JM-10-V-05 |

兼容核对：个人版方法与事件不变；新增方法与推送事件均以 `jiuwenmate.` 开头。`_WEB_FULL_PAYLOAD_EVENT_TYPES` 只增加一项，不影响其他事件的裁剪。

## 8. 验证设计、执行记录与结论

### 8.1 验证设计与通过条件

| 验证 ID | 场景 | 验证入口 | 预期结果 | 层级 |
| --- | --- | --- | --- | --- |
| JM-10-V-01（私聊、历史、状态部分） | 发送、历史、状态查询、去重、错误码、删除经由运行时 | `test_web_private_chat.py`；`npm run test:jiuwenmate-api` | 发送立即返回；历史按顺序；重发同一 `message_id` 不重复执行；参数错误返回 `BAD_REQUEST`，未知同事返回 `NOT_FOUND`；删除前结束执行中的 Request | 单测（真实 SQLite 与调度器，执行入口替身） |
| JM-10-V-02 | 页面离开与 AgentServer 重启 | `tests/integration_tests/jiuwenmate/test_web_disconnect.py` | 发送后不保持连接，执行结束后可查询到回复；重启后排队消息继续执行，原执行中的消息显示已停止 | 集成测试（两个适配器实例共用一个数据目录） |
| JM-10-V-03 | 候选输出不冒充回复 | `test_web_private_chat.py` | final 之前回复为空；final 未引用的候选不显示；`ignored` 与 `failed` 无回复 | 单测 |
| JM-10-V-01、V-02（正式执行） | 经 core 正式执行入口私聊 | `tests/integration_tests/jiuwenmate/test_web_real_core.py` | 小九回复显示为 final 采纳的输出；第二条消息的模型输入包含第一轮问答；AgentServer 重启后窗口仍在 | 集成测试（真实同事服务、`AgentManager`、宿主端口与 core PA-10、PA-06，模型为本地替身） |
| JM-10-V-04 | 流式推送与 Markdown | `test_commit_port.py`、`test_web_private_chat.py`、`test_web_real_core.py`、`test_web_channel_jiuwenmate_stream.py`、`npm run test:jiuwenmate-api`；浏览器人工确认 | 观察者看到被接受的事件且异常不影响落库；执行中查询返回当前模型调用的草稿；片段按顺序推送到发起连接，拼接结果等于最终回复；无连接时不推送；Gateway 保留完整 payload 且只投递到指定连接；前端按 `seq` 合并且不被滞后的查询覆盖；浏览器中文字逐段出现，加粗等格式被渲染 | 单测、集成测试（真实 core，模型分两段输出）、前端单测、人工 |
| JM-10-V-05 | 会话行操作、持久置顶及选中态排版 | `test_web_private_chat.py`；`npm run test:jiuwenmate-api`、`npm run test:jiuwenmate-workspace`、`npm run test:chat-layout-reference`；浏览器人工检查 | 会话可重命名、置顶 / 取消置顶和删除；置顶跨重启保存并优先分组；选中背景与会话列表对齐，菜单含三项操作 | SQLite 单测、前端单测、浏览器人工检查 |

### 8.2 实际执行与证据

2026-10-14，在 `fork/huenrui_jiuwenswarm` 工作区执行；随后提交为 `ceae1203`，多会话补充提交为 `c978f512`。

| 验证 ID | 命令 | 结果 | 覆盖内容 |
| --- | --- | --- | --- |
| JM-10-V-01、V-03 | `pytest tests/unit_tests/server/jiuwenmate/test_web_private_chat.py` | 15 passed | 见 8.1 |
| JM-10-V-02 | `pytest tests/integration_tests/jiuwenmate` | 2 passed | 页面离开后取得回复；重启后恢复排队消息 |
| — | `pytest tests/unit_tests/server/jiuwenmate tests/integration_tests/jiuwenmate` | 176 passed（单测）+ 2 passed | JM-01～JM-07 与同事管理不受影响 |
| — | `pytest` Gateway 处理器、TUI 转发、KV 会话生命周期、扩展挂载、资产发布与经验流程中涉及转发集合或 `_stop_main_services` 的用例 | 296 passed | 既有转发与停止流程不变 |
| JM-10-V-01 | `npm run test:jiuwenmate-api` 及其余 6 个 `test:jiuwenmate-*` | 9 passed；其余合计 26 passed | 新增状态解释、合并与三个接口调用 |
| — | `ruff check`、`ruff format --check`（改动的后端文件）；`eslint src/features/jiuwenmate`；`npm run build`（含 `tsc`） | 通过 | — |

core 升级到 `9eb336b4` 后补充执行（同日）：

| 验证 ID | 命令 | 结果 | 覆盖内容 |
| --- | --- | --- | --- |
| JM-10-V-01、V-02（正式执行） | `pytest tests/integration_tests/jiuwenmate` | 4 passed | 新增 2 项正式执行验收；原有 2 项断线与重启测试 |
| — | `pytest tests/unit_tests/server/jiuwenmate tests/integration_tests/jiuwenmate` | 179 passed（单测 175 项，删除 canary 1 项） | JM-01～JM-10 在新 core 下不受影响 |
| — | `pytest tests/unit_tests/server tests/unit_tests/gateway` | 2527 passed，1 skipped | core 升级不影响 AgentServer 与 Gateway 既有行为 |

流式推送与 Markdown 补充执行（同日）：

| 验证 ID | 命令 | 结果 | 覆盖内容 |
| --- | --- | --- | --- |
| JM-10-V-04 | `pytest tests/unit_tests/server/jiuwenmate tests/integration_tests/jiuwenmate tests/unit_tests/channel/test_web_channel_jiuwenmate_stream.py` | 186 passed（连续 3 次） | 新增观察者 1 项、草稿与推送 5 项、真实 core 推送 1 项、Gateway 1 项 |
| — | `pytest tests/unit_tests/server tests/unit_tests/gateway tests/unit_tests/channel tests/integration_tests/jiuwenmate` | 2741 passed，1 skipped | AgentServer、Gateway 与 Web 渠道既有行为不变 |
| JM-10-V-04 | `npm run test:jiuwenmate-api` 及其余 6 个 `test:jiuwenmate-*` | 13 passed；其余合计 26 passed | 新增草稿构造、未知请求、滞后查询合并与订阅 4 项 |
| — | `ruff check`、`ruff format`（改动的后端文件）；`eslint src/features/jiuwenmate`；`npm run build`（含 `tsc`） | 通过 | — |
| JM-10-V-04（浏览器） | 重启 AgentServer、Gateway 并刷新页面后私聊 | 待执行 | 文字逐段出现；Markdown 被渲染 |

会话侧栏管理补充执行（2026-10-22）：

| 验证 ID | 命令 / 操作 | 结果 | 覆盖内容 |
| --- | --- | --- | --- |
| JM-10-V-05 | `pytest tests/unit_tests/server/jiuwenmate/test_web_private_chat.py -k 'conversation_pin_state_persists_and_changes_list_order or existing_conversation_database_migrates_pin_state or each_conversation_keeps_its_own_history_and_is_listed_latest_first' --no-cov -q` | 3 passed | 置顶与取消置顶持久化、排序及旧数据库迁移 |
| JM-10-V-05 | `npm run test:jiuwenmate-api`、`npm run test:jiuwenmate-workspace`、`npm run test:chat-layout-reference`、`npm run build` | 分别 25、7、5 项通过；生产构建通过 | API 映射、列表分组、稿件尺寸及菜单文案 |
| JM-10-V-05 | 临时 Vite 开发页检查 | 通过 | 头像和标题组中心与选中灰底中心同为 y=267；选中灰底左右居中；行尾菜单可打开并显示重命名、置顶、删除；置顶态的取消文案由条件映射与本地化断言覆盖 |

### 8.3 验证结论

宿主组件验证通过：私聊、历史、状态、去重、断线续跑与重启恢复均符合 8.1 的预期。core 接通后，正式执行入口在宿主侧跑通：回复来自 final 采纳的输出，会话窗口在请求之间和 AgentServer 重启之后均得到保留。尚未执行的是真实模型的浏览器验收，需要重启 AgentServer 后在同事页人工确认，并计入 S1 私聊闭环。

## 9. 风险与已知遗留

### 9.1 设计风险

| 风险 / 触发条件 | 影响 | 已有应对措施 | 核实方式 |
| --- | --- | --- | --- |
| 历史请求数持续增长 | 历史接口返回全部请求 | 本机单用户，数据量有限 | 待评估分页 |
| 多个页面同时轮询 | 查询次数成倍增加 | 只查询未结束的请求 | 待评估 |
| 推送频率高 | Gateway 每次推送写一条 INFO 日志 | 片段按约 30 毫秒合并 | 浏览器验收时观察日志量 |

### 9.2 已知遗留

| 遗留项 | 性质 | 影响与现有处置 | 后续入口 |
| --- | --- | --- | --- |
| 失败原因不可见 | 已知限制 | 执行驱动不保存异常原因，页面只显示“处理失败”；原因见 AgentServer 日志 | JM-07 后续 |
| 投递记录 | 未实施 | 回复读取候选输出，不写投递事实 | JM-09 |
| 停止 / 取消按钮 | 已由 JM-12 实施 | 见 [F_12](F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md) | — |
| 真实模型浏览器验收 | 未执行 | 正式执行入口已以模型替身验证；流式与 Markdown 待人工确认 | S1 |

## 10. 设计演进与修订

- 2026-10-14：core 在 `9eb336b4` 接通 PA-10、PA-06。宿主代码无需修改；补充正式执行验收（I-08），删除已失效的 canary，并按 core 新的包结构调整两处测试导入。
- 2026-10-14：负责人在浏览器试用后要求回复流式输出并渲染 Markdown。按变更闸门提交分析与方案，经确认采用推送加查询补齐（D-05）与 `MarkdownRenderer`（D-06）；D-04 修订为轮询兜底；新增 I-09 与 JM-10-V-04。改动跨 AgentServer、Gateway 与前端，未修改 agent-core。
- 2026-10-22：补齐多会话侧栏的行内管理行为及选中背景尺寸。`WebConversationStore` 持久化置顶状态并迁移既有 SQLite 表，`jiuwenmate.conversation.pin` 提供前端操作；会话按置顶与最近更新时间分组排序。前端修复 Grid 隐式最小尺寸导致会话行超宽的问题，并将头像、标题组与选中背景垂直居中（D-07、JM-10-V-05）。


## 2026-10-31 私聊历史加载修复

用户已批准最小范围修复。现场小九会话仍有69条请求，列表约1.9秒返回，历史35秒未返回；运行时原生线程采样有13个线程处于SQLite busy等待。历史和列表的多处纯SELECT使用BEGIN IMMEDIATE，页面同时每2秒重新读全量历史且允许重叠，形成锁与请求放大。

方案：SQLiteStore保留默认立即写事务，新增显式只读选项（query_only与延迟BEGIN）给已核验的历史、控制状态、恢复状态和会话列表读取，不修改写入、权限和产物核验。前端同scope/API/连接轮次只允许一个历史请求在途；新scope或重连隔离旧结果；目录轮询不得重叠，移除重复首次全员加载与未变化的整段历史刷新。保持定时提醒发现、IM选择保护、流式与请求状态补查。实施计划和验证记录见仓库docs/superpowers/plans/2026-10-31-private-chat-loading.md。验证尚未完成。

English summary: Audited history SELECTs will use read-only snapshots instead of reserving the SQLite writer lock. Frontend history and directory reads will be bounded while preserving reconnect, streaming, reminders and IM isolation. Implementation and verification are in progress.


实测补充：只读事务上线后，原生线程采样的SQLite busy等待降为0，但原manager仍逐字段await to_thread，69条历史超过300次排队，实测34.6秒且后续请求超时。必要的同链路补充修改为agent_manager.py：先一次工作线程读取Session/请求状态，再在事件循环捕获调度器running ID快照，随后一次工作线程批量完成同一段历史的只读组装；单请求查询也复用相同组装函数。不缓存历史、不改消息顺序、产物验签和恢复/审批/控制来源。继续验证。


验证结论：锁等待回归16项在旧实现失败；同一慢历史重复读取、重连离线结果提示、实时更新不被历史覆盖、终态不被旧暂停状态降级，以及调度器运行中状态时序均完成RED→GREEN。最终后端111项通过（1项原有shared/文件路径用例在原事务行为下同样失败，已单独排除），钉钉生产接入55项通过；前端hook10项、Workspace/Profile39项、API31项通过，前端build与最终资源打包通过。重启源码服务后，实际Web接口两次返回小九会话全部69条，ID顺序与数据库一致，当前活跃轮询负载下耗时14.8秒/14.3秒；修复前35秒内未返回。真实浏览器已显示小九69条请求，无加载提示和页面错误。剩余全量历史延迟仍较高，不能将本次恢复加载描述为瞬时加载。

English summary: Verified read-only snapshots remove SQLite writer-lock contention. History requests are coalesced, directory batches do not overlap, and a 30-second catch-up remains for missed pushes. History materialization now uses two constant worker jobs with scheduler state read on the event loop after request states. The actual page displays all 69 requests with no loading error; full-history latency is about 14 seconds under the observed polling load. Tests and production build passed within the stated scope; an independently baseline-failing shared-file fixture remains unchanged.


继续优化（2026-10-31）：线上历史仍约15秒。对真实数据库完整_read_view性能采样显示69条请求打开556次连接、执行2091次SQL，独立读取3.1秒。补充sqlite_store.py显式只读批次上下文，按线程和数据库路径复用查询连接；每个既有只读事务仍独立BEGIN/COMMIT，不跨全量历史保留共享锁。agent_manager.py只在批量视图读取范围使用，不改变写事务、缓存正文、权限或产物核验。新增连接复用、写者可提交、嵌套/异常关闭与线程隔离验证，尚在实施。


## 2026-11-01：新员工立即显示会话及模板能力展示修正

问题：创建员工后跳转私聊，但 `web_conversations` 原先只在首条消息受理时登记，导致左侧没有新员工。另有预置模板把岗位能力介绍写入前端 `skills`，详情页将其显示为真实技能，但创建时技能配置为空。

最小方案：Web 员工创建成功后，复用 `WebConversationStore.adopt` 登记一条持久空会话，再返回创建结果。会话仍通过既有列表接口读取；不提交聊天消息、不创建执行请求、不启动模型，不改个人版。仅创建时登记，查看员工不会重新生成已删除会话。预置模板的岗位说明移至 `coreAbilities` 并独立展示；实际 Skill 保留在 `skills`，无配置时明确展示“暂无技能”，已安装专家的真实自带技能继续显示。

2026-11-04 补充修复（已实现，本地回归通过）：上述创建入口遗漏了 `colleague.ensure_default`，全新初始化的小九因此没有会话。默认员工初始化和手动创建共用会话存储的原子首次登记：仅当该员工没有任何会话记录（含已删除记录）时插入一条空会话，已有员工缺失会话可补齐；刷新、并发初始化、已有会话或用户删除后的会话不重复新增。未配置模型同样可登记，不改变发布、消息受理或个人版行为。修改 `web_adapter.py`、`web_conversations.py` 和已有适配器测试；不新增表或生命周期字段。新增 7 项参数化用例先复现 4 项失败、3 项通过，修复后连同原手动创建回归共 8 项通过；覆盖首次初始化、有／无模型、重启持久化、并发、已有／已删会话和已删除默认员工。完整私聊与适配器回归 66 项通过，3 项既有失败（RPC 清单、WeLink 邮箱绑定、共享文件 Session 夹具）与已核对的基线一致；前端页面回归 60 项通过，独立代码复核未发现阻塞问题。按用户要求合并回原“创建员工立即显示会话”提交，不增加独立修复提交。JM-10 整项状态与真实模型验收范围不变。

English (2026-11-04, implemented and locally verified): Include the default employee initialization path in the initial conversation registration. Atomically insert one empty conversation only when no conversation records exist for that employee, including deleted records. Preserve existing and deleted chats, support initialization without a model, and avoid executing messages. The seven new cases initially reproduced four failures; all eight focused cases, including custom creation, now pass. Broader checks passed 66 backend and 60 frontend cases, with three previously verified backend failures unchanged. Fold this correction into the original employee conversation commit as requested, keeping the overall JM-10 acceptance scope unchanged.

验证结果：前端相关回归 75 项通过，后端相关回归 55 项通过；扩展检查发现的 RPC 清单和共享文件夹具两项失败，在未修改的后端代码中同样复现。`npm run build` 成功，源码服务已重启并确认 worker 就绪。实际通过页面创建临时员工，未发送消息即在左侧出现会话；刷新后仍保留同一空会话，历史接口返回零条请求。详情页已显示独立的“核心能力”和“调用技能”，未配置时显示“暂无技能”。临时验证员工已清理。

English: Register one durable empty Web conversation when employee creation succeeds, without submitting messages or starting an execution. Show curated role abilities separately from actual skills, preserving installed experts’ bundled skills. Reopening an employee must not recreate a deleted conversation. Validation: 75 frontend checks and 55 backend checks passed; two unrelated expanded-suite failures reproduce on the unchanged backend. The production build passed and the source service was restarted. UI verification confirmed the new employee appears in the conversation list before any message, retains the same empty conversation after refresh, and has zero message requests. The temporary validation employee was removed.

## 2026-11-02：定时任务被误报为服务重启中断

根因与证据：Web 与 IM 的 AgentManager 共用请求数据库，但运行集合和事件观察器各自独立。两者原先都会扫描定时计划，自动任务被 IM 接走后，Web 历史查询持续返回 dispatched/running=false，前端据此误报服务重启。16:07 自动触发的 `req_3db39df8bf654d85930120d9a0c6d901` 连续多次复现，最终仍正常 completed，期间 worker 未重启。此前仅验证手动“立即运行”不足以覆盖该问题，因为手动操作由 Web 运行时接收。

实现：AgentManager 新增默认为真的 `schedules_enabled` 构造参数；生产 IM 工厂关闭自动计划扫描，Web 统一负责。AgentServer 启动阶段主动启动 Web 适配器，避免依赖浏览器首次请求；浏览器并发请求及重启继续复用已有启动锁。IM 消息执行与恢复保持原有渠道归属，不更改 core、数据库结构、前端状态协议或用户计划时间。

同时修复两个运行视图竞态：派发写入数据库前先登记既有运行项，失败时移除；准备中排空等待派发锁，避免事件循环忙等。对 dispatched/running=false 复读请求，以反映已提交的完成结果；真实孤立派发仍按中断显示，不用强制 running 掩盖异常。

验证：IM 工厂回归在原实现失败（扫描被调用一次），修复后通过。共享数据库的两个运行时自动到点测试确认仅 Web 执行，运行期间可查询 running=true，完成后为 ended/completed；另有无浏览器启动、服务重启接线、派发失败、准备中排空、完成查询竞态及真实孤立派发回归。六个相关文件共 290 项通过，3 项已有失败单独排除并记录核对：共享文件下载 Session 路径夹具、恢复渠道预期及 WeLink 对账投递。

真实联调：源码服务于 16:13:07 启动，worker PID 73542 于 16:13:34 就绪。新建一次性临时计划，等待真正到点自动接收，未调用 schedule.run。请求 `req_01ccd406bcbc4f7ea4ed8dd4d5fbdba6` 的 Web 历史采样为 dispatched/running=true → ended/completed，无中断状态；计划历史确认只有一次自动运行且 completed。验证后已删除临时计划，原有两个暂停计划保持暂停。本次仅涉及后端，无新增前端改动。

English: Both Web and IM managers previously scanned the same schedule store while maintaining separate running sets and event observers. Automatic work claimed by IM therefore appeared interrupted through Web, although it completed normally. Manual-run verification did not cover this path. Disable schedule sweeping in the production IM factory and eagerly start the Web adapter during AgentServer startup, preserving browser-independent scheduling and existing IM recovery ownership. Also close dispatch-registration and completion-read races without hiding genuine orphaned requests. The six-file regression run passed 290 checks with three existing failures excluded and investigated separately. After restarting the source service, a one-shot plan fired automatically without schedule.run; request `req_01ccd406bcbc4f7ea4ed8dd4d5fbdba6` was observed running and then completed through the Web history API. Its plan history contained one completed automatic run. The temporary plan was deleted and existing paused plans were preserved. No new frontend changes or schema migrations.

## 2026-11-02：员工产物列表读取已有输出（源发布分支记录）

问题：原产物面板仅从当前私聊请求的最终交付文件聚合，未登记或其他会话生成的文件不可见。真实个人理财专家已经生成三个 output 文件，但 full_access 下 share_file 返回 unknown，未生成附件候选。员工所有者查看本地产物不应依赖向对话或 IM 成功交付。

实现：新增本地所有者 RPC `jiuwenmate.artifact.list`，参数 `agent_id`，返回 `{files: [...]}`，沿用已有文件展示字段和签名下载链接。验证员工存在后，仅枚举该员工 `sessions/<id>/output/` 下的普通文件；排除草稿、其他员工目录和符号链接，不扫描整个磁盘，不改历史执行事件或伪造分享成功。前端打开产物面板时读取员工及其已绑定 IM Agent 的文件，合并现有交付项，以实际文件视图更新同路径信息；切换员工、重连或当前执行结束后重新读取。列表查询失败可见，不伪装为空。

边界：这是 Web 所有者的员工产物查询，不改变 Agent 跨群读取权限、IM 投递、core 的 share_file 实现或分享登记状态。已有生成文件无需重新执行任务即可展示。

English: The artifact panel previously aggregated only successfully handed-off files from the active private conversation. Add owner-scoped `jiuwenmate.artifact.list` to enumerate existing regular files under an employee's Session output directories, including bound IM agents through the UI. Return signed download links using the existing file view shape. Exclude drafts, foreign employee paths and symlinks. Refresh on panel opening, employee changes, reconnect and private-request status changes; merge with conversation handoffs and show query errors. Existing files require no regeneration. This owner inventory does not change Agent sharing authorization or claim failed handoffs succeeded.

验证：两个产物枚举回归在修改前均失败，修改后与 RPC 现有文件/不存在员工回归共 3 项通过；前端 API 32 项、页面与详情 41 项通过，npm run build 成功。扩展后端检查 50 项通过，另有旧 output 路径夹具导致的 10 个 setup error 和一个投递失败；加载未修改 HEAD 的 output_files 后，代表性夹具与投递失败同样复现，未扩大本次修改。源码服务于 17:18:25 启动，worker 于 17:18:57 就绪。真实 WebSocket RPC 返回个人理财专家的两个 Markdown 文件及一个 Word 文件；三个签名下载均返回 HTTP 200 且字节数与元数据一致。最新构建的真实团队版页面中打开个人理财专家“所有产物”，三个文件均已可见。

Validation: Both enumeration regressions failed before implementation. Three focused backend checks, 32 API checks and 41 UI checks passed, as did npm run build. The wider backend run passed 50 checks; existing legacy output-path fixture and delivery failures were reproduced on unchanged HEAD for representative cases. After the source restart, the live employee RPC returned three existing files; all three downloads returned HTTP 200 with matching sizes. The actual rebuilt Web UI displayed all three in the employee artifact panel.

### 2026-11-09 拆仓迁移

独立仓 `agent-gateway` 通过 `agent_gateway/common/protocol_compat.py` 注册 `jiuwenmate.artifact.list`，并在 `agent_gateway/channel_manager/web/app_web_handlers.py` 将该方法转发给 AgentServer。Swarm 保留员工身份校验、输出目录枚举和签名链接生成。拆仓后的 Gateway 与 Swarm AgentServer 均需加载此次迁移才能处理该请求。

迁移验证覆盖 Swarm 后端及下载 99 项、独立 Gateway 218 项和前端 107 项，前端构建通过。临时工作区生成的签名链接通过真实本地 HTTP 验证，下载返回 200，范围预览返回 206，内容一致。当前运行实例的浏览器联调待重启后进行。

The standalone Gateway registers and forwards `jiuwenmate.artifact.list`. Swarm validates the employee, lists Session output files, and signs download links. The port passed 99 Swarm backend and download tests, 218 Gateway tests, 107 frontend tests, and a frontend build. An isolated local HTTP smoke check verified download status 200 and preview status 206 with the expected bytes. Browser verification on the running instance remains pending a restart.

## 关联导航（文档迁移补充）

- [D-20261106-1713-jiuwenmate-web-private-conversations](../designs/archive/D_20261106_1713_jiuwenmate-web-workbench/design.md)

## 旧引用追溯补充（2026-12-18）

I-09 保留实施时的旧测试文件名及“新增”记录，链接改为现存归并文件。提交 `9dd7219fcfe77794086f764b7be67bedc331ebdb` 删除旧文件并新增 `tests/unit_tests/channel/test_channel_regressions.py`；其父提交 `a239f438fdc5b0aea4a51b7ddc0c7e229f1c19be` 中旧文件的 `_FakeClient` 与 `test_stream_push_without_session_reaches_only_its_connection`，和当前候选基线 `d98c53bff1d3983ec52d6298dccd28b06356297e` 中的对应定义 AST 一致。原命令、结果及其适用时间保持原样，本次追溯不表示重新执行了业务测试。
