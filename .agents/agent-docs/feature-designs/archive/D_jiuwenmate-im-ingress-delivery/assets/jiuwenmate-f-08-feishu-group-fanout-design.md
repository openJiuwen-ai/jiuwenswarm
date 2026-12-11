---
title: JiuwenMate F_08 历史设计输入
type: reference
author: yan_zj
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_08_feishu-group-fanout
---

# JiuwenMate F_08 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate IM 接入与候选结果投递。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_08_feishu-group-fanout](../../../../implementation-records/F_20261014_jiuwenmate-im-ingress-delivery_feishu-group-fanout.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

JiuwenSwarm 已有飞书连接、事件解析和通用 `MessageHandler`。新版 AI 同事需要使用这些平台能力，但消息必须进入独立的 JiuwenMate 请求链：由实际接收事件的飞书应用 `app_id` 找到配置中的 `persistent_agent_id`，并映射为运行时绑定 `agent_id`，保留群聊上下文后交给 JM-03 持久受理。不能因为同一条群消息被多个 Bot 收到，就在全局按消息 ID 只保留一份；也不能让新版消息误进个人版的 AgentServer 路由。

当前飞书入口在 `FeishuChannel._on_message` 中会跳过 `sender_type == "bot"` 的消息；这是个人版既有行为。新版需要归档其他 Agent 的公开发言，但普通 Bot 群消息不自动触发另一个 Agent；仅明确 @ 当前接收 Bot 或经校验的目标交接继续受理。因此接入时必须为新版绑定通道建立有边界的处理路径，而不是全局取消个人版的过滤。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 目标行为 / 可观察结果 |
| --- | --- |
| 新版已绑定的飞书应用收到群消息 | 以接收通道实例的 `app_id` 查绑定，定位唯一 namespace / Agent；群、发送者、正文、@、回复和附件引用按 core 契约传入 |
| 同一飞书事件被平台重投 | 生成稳定的 `source_ref`；JM-03 按 `(namespace_id, agent_id, source_ref)` 幂等受理，同一 Agent 不产生第二条 Request |
| 多个 Bot 收到同一群消息 | 每个 Bot 只处理自己收到的事件；符合触发条件的消息按 Agent 独立受理，不用全局事件去重互相吞消息 |
| 另一位 Agent 在群内发言 | 保留 `sender_kind="agent"` 并归档；未明确 @ 当前接收 Bot 的普通消息不创建 Session / Request；明确 @ 或有效交接才继续，当前 Bot 自身回声仍不执行 |
| 个人版飞书应用收到消息 | 沿用原有解析、Bot 消息过滤和 `MessageHandler` 路由；不进入 JiuwenMate 请求链 |
| 新版 Agent 的飞书私聊 | 转成独立的 `direct_message` Request，不与群 Session 或个人版私聊混用 |

### 2.3 本次范围与非目标

- JM-08 整体目标包含：
  - 新版飞书绑定复用所有者现有应用配置；每个应用项以 `app_id`、应用凭据和 canonical `persistent_agent_id` 表达绑定。该 ID 等于 JM-02 同事的 `agent_id`，不另建 IM Agent；运行时按 `app_id` 解析到该同事。
  - 飞书事件标准化、来源引用生成、群 / 私聊会话定位及新版请求受理。
  - 在飞书入口和公共 `MessageHandler` 中加入明确的新旧路由分界，保证个人版路径不变。
  - 群消息按实际收到事件的 Bot 逐 Agent 处理；不由 Gateway 根据 @ 列表反查或广播给其他 Bot。
- 本次不包含：
  - core 的群参与判断、窗口拼装或工具执行；新版只将消息交给 core 判断。PA-07 就绪前不开放群执行。
  - 结果生成后的飞书发送、@ 协作和送达状态（JM-09）；群公共记录、搜索和附件资源服务（JM-11）。
  - 个人版消息语义、个人工作空间、历史数据或既有 Bot 路由的迁移。
  - 把飞书附件直接写入个人版工作空间，或把平台文件 ID 当作 workspace 授权。

当前产品规则：接收 Bot 被飞书加入群后，飞书向该 Bot 投递经校验的群事件，即允许绑定 Agent 接收该群消息；不另做群白名单或审批。一个 Feishu app `app_id` 只绑定一个 JiuwenMate 同事；其 `persistent_agent_id` 等于该同事的 canonical `agent_id`，因此 Web 与飞书共用 Persistent Agent 身份，但各自 conversation/session 独立。JM 数据位于所有者数据目录下的 `jiuwenmate/agents.sqlite3`，当前单所有者运行时使用 `namespace_id="local"`。Gateway 经 E2A WebSocket 转发标准化事件；AgentServer 持有 JM-07 调度器和持久化服务。`AccessSnapshot` 仅标识飞书发送者。2026-10-21 确认：飞书私聊和群聊的新版请求均在 `startup_scope` 与 `source_scope` 授予 `workspace_read`，私聊保留既有 `workspace_knowledge_read`；二者都不授予 `workspace_write`。该授权与“Bot 入群即允许接入”的群准入判断相互独立。

## 3. 设计约束、假设与待决问题

### 3.2 群准入规则与生产接线缺口

## 4. 总体方案与设计取舍

### 4.1 方案概览

先按接收飞书应用身份判断是否属于新版绑定，再决定走 JiuwenMate 还是原有个人版路径。新版事件在进入个人版的 Bot 过滤和 `_user_messages` 队列前被识别；只有匹配唯一有效绑定的事件进入新路由。群聊中，绑定 Bot 被加入该群即视为允许该 Agent 接入；由飞书投递给该 Bot 的已校验群事件证明当前接入事实，不再检查独立群白名单。群消息先归档，普通 Bot 未明确 @ 当前接收者时结束；其余消息通过既有回复模式等入站检查后，才经 JM-03 定位 Session 并由 JM-07 幂等受理。私聊使用飞书私聊 `ConversationRef`，沿用原流程。请求使用 JM-02 当前配置快照和标准化 core `RequestInput`。

```mermaid
flowchart LR
    E[飞书事件<br/>接收通道 app_id] --> B{新版有效绑定?}
    B -->|否| L[原个人版入口<br/>既有 Bot 过滤与路由不变]
    B -->|是| N[保留原始发送方类型<br/>标准化正文、@、回复、附件引用]
    N --> G{接收 Bot 已绑定且群事件通过飞书校验?}
    G -->|否| X[拒绝新版受理<br/>记录原因，不回落个人版]
    G -->|是| C[解析 ConversationRef<br/>JM-03 群映射 / 私聊键]
    C --> A[群消息先归档<br/>私聊沿用原流程]
    A --> M{群 Bot 消息且未明确 @ 当前接收者?}
    M -->|是| H[结束，不创建 Session / Request]
    M -->|否| R[JM-03 定位 Session<br/>JM-02 读取当前配置快照]
    R --> S[JM-07 Scheduler.accept]
    S --> D[JM-03 持久幂等受理<br/>namespace + agent + source_ref]
    D -->|新 Request| Q[排队 / 执行<br/>PA-07 判断群消息参与]
    D -->|已存在| I[返回既有 Request<br/>不新建同 Agent 请求]
```

此处的“群内分发”是平台分别把消息交给在群内的 Bot，Swarm 再按每个接收 Bot 的绑定路由到对应 Agent；不是收到一次事件后由服务端遍历所有 Agent 广播。多个 Bot 收到相同平台消息时，共享相同平台来源身份，但因 JM-03 的去重键含 `agent_id`，不同 Agent 的请求互不覆盖。

### 4.2 关键决策

#### D-01 按接收 `app_id` 路由，不按 @ 列表选 Agent

- 依据：@ 列表表示消息提及对象；开发计划和附录 A.3 明确要求按接收通道实例及其 `app_id` 查绑定。否则 A @ B 时可能绕过 B 的实际入站链路，或让未收到事件的 Bot 被错误调用。
- 结果：事件仍只交给当前接收应用绑定的 Agent，不按 @ 列表跨应用广播。若该接收 Bot 自身被明确 @，JM-08 将 Feishu Bot `open_id` 对应为绑定的内部 `agent_id`，只加入本次 Request 的消息来源；PA-07 因而直接进入 `respond` 执行。若 @ 的是其他 Bot，不会因此让当前未被 @ 的 Agent 强制执行。
- Bot `open_id` 不是用户配置的绑定 ID：Gateway 用已有 `app_id` / `app_secret` 查询飞书 Bot 信息获得，并缓存到该应用配置；JM-08 在标准化入站事件之前确保已解析，用于精确判断“当前接收 Bot 是否被 @”。
- ExecutionDriver 执行前刷新触发消息时，保留已受理 Request 的 `mention_ids`，仅更新正文、状态和附件；不再从公共归档重建提及对象，避免丢失已经核实的当前 Agent 标记。该副本不回写公共群归档。

#### D-02 新旧路由在飞书入口处明确分流

- 依据：当前飞书 `FeishuChannel._on_message` 在公共回调前丢弃 `sender_type="bot"`；通用 `MessageHandler.handle_message` 随后进入个人版身份解析和 AgentServer 队列。只在后半段新增路由无法恢复已被过滤的 Agent 消息。
- 结果：新版绑定事件在个人版过滤 / 入队前进入 JM-08；未绑定事件仍完整使用旧流程。匹配新版绑定但校验失败时不得回落个人版，避免同一事件跨模式重复执行或越权。

#### D-03 `source_ref` 使用平台消息身份，并按 Agent 幂等

- 建议：对当前 `im.message.receive_v1` 事件使用稳定消息 ID 生成 `feishu:message:<message_id>`；不拼接接收 `app_id`，以便同一消息被多个 Bot 收到时仍有一致来源标识。若事件样本表明重投语义需要使用平台 event ID，应先与 JM-03 的 `RequestInput.source.message_id` 对齐后再调整。
- 依据：JM-03 的唯一键为 `(namespace_id, agent_id, source_ref)`。不做全局 `(platform, message_id)` Request 去重；全局公开群记录的归档去重归 JM-11。

#### D-04 保留 Agent 来源，普通 Bot 群消息只归档

- 依据：普通 Bot 公开回复若无条件触发其他 Agent，即使只是结束语也可能形成互相回复的循环。2026-10-22 确认以确定性入站规则取代原先所有 Bot 消息都交给 core 判断的规则；不改变群消息归档和人类消息的参与判断。
- 结果：平台发送方类型 `bot`、`app`、`agent` 统一保留为 `sender_kind="agent"`。群消息归档后，若 `receiver_bot_mentioned=False`，立即返回已处理，不创建 Session / Request，不读取回复模式或调用参与判断。只有平台确认 @ 当前接收 Bot，或已投递且校验通过的目标交接，才继续走既有受理链。
- 边界：正文手写 `@名称`、@ 其他 Bot、仅引用或回复另一位 Bot 都不算交接。有效交接复用 `continue_handoff` 的目标校验与 `receiver_bot_mentioned=True`，不增加字段或工具；重复平台消息仍按 Agent 幂等。能可靠核对发送方应用与接收绑定相同的自身回声即使带 @ 也不执行。私聊和个人版路径不变。

#### D-05 只标准化和传递附件引用

- 依据：core `RequestInput` 保存 `attachment_refs`；JM-08 的范围是接入和分发，不包含文件读取、工作空间访问或权限实现。个人版 FeishuFileService 的落盘路径不在本特性复用范围内。
- 结果：JM-08 负责保留稳定附件引用和来源关联；附件内容如何读取由后续对应特性决定，不作为 JM-08 的生产启动前置权限工作。

#### D-06 Bot 加入群即允许该 Agent 接入

- 依据：产品决策采用旧版的群接入边界，不增加单独群白名单或审批步骤。
- 结果：只接受来自已校验 Feishu 事件、且接收 Bot 的 `app_id` 唯一绑定到目标 Agent 的消息。飞书向该 Bot 投递群事件即作为 Bot 已加入该群的事实；不另查群白名单或做个人级群成员授权。仅创建 `group_chat_id` 或 Session 不代表曾收到群事件。

### 4.3 替代方案与排除理由

| 候选方案 | 排除理由 |
| --- | --- |
| 根据消息中的 @ 列表把同一事件广播给所有被提及 Agent | 接收 Bot 身份与被提及对象不是一回事；可能绕过真实平台收件权限，也会破坏 A @ B 后由 B 入站处理的计划语义 |
| 对 `(platform, message_id)` 做全局 Request 去重 | 多个绑定 Bot 收到同一事件时会吞掉其他 Agent 的独立请求；全局去重只适用于 JM-11 的公共记录，不适用于 Request |
| 复用个人版 `_user_messages` / AgentServer 请求队列 | 会把新版 Request、Session 和个人版对话混在一起，无法由 JM-03 / JM-07 持久受理与调度 |
| 全局取消飞书 Bot 消息过滤 | 会改变个人版行为并引入回环；新版只对有效绑定的事件采用差异化处理 |

## 5. 详细设计

### 5.1 模块责任与边界

| 组件 | 责任 | 不负责 |
| --- | --- | --- |
| Feishu 入站适配（现有 `feishu_connect.py`） | 在旧 Bot 过滤、内存去重和个人版文件下载前构造事件并调用可选 JM-08 回调；仅 `UNCLAIMED` 继续旧流程 | 不改变未绑定个人版 Bot 消息过滤；不下载新版附件；不做 core 参与判断 |
| 新版绑定查询 / 连接配置 | 生产解析器从所有者本地配置读取飞书应用 `app_id` 和 `persistent_agent_id`，将后者映射为 `FeishuBinding.agent_id`；ChannelManager 仅为运行时 `agent_id` 非空的通道接入 JM 回调 | 不根据 @ 列表推断目标；不新增凭据存储，不把凭据写入事件或日志 |
| `server/jiuwenmate/feishu_group_fanout.py` | 负责生产配置解析、绑定校验、字段标准化、Conversation / Session 定位、`source_ref` 生成、按 JM-14 规则构造 Feishu `AccessSnapshot` 和 JM-07 Scheduler 受理 | 不实现路径级访问检查、不执行 Agent 本体、不发送结果 |
| 公共 `message_handler.py` 与 `channel_manager.py` | 绑定通道通过 E2A 将事件交给 AgentServer；未绑定通道不发 E2A，维持个人版路径 | 不把新版事件再次放入个人版 `_user_messages` |
| JM-02 / JM-03 / JM-07 | 提供当前同事配置、群 / 私聊 Session、Request 持久幂等受理和调度；AgentServer 管理运行时生命周期 | 不承担飞书 SDK 解析或个人版路由 |

绑定配置直接扩展现有所有者本地 `config/config.yaml`：`channels.feishu.apps[]` 的应用项和 `channels.feishu_enterprise.<app_key>` 均填写 `persistent_agent_id`。配置路径由 `get_config_file()` 决定；正常已初始化安装为 `~/.jiuwenswarm/config/config.yaml`，使用 `JIUWENSWARM_DATA_DIR` 时位于该目录的 `config/config.yaml`。解析器把 `persistent_agent_id` 映射为运行时 `agent_id`；该值必须对应 `~/.jiuwenswarm/jiuwenmate/agents.sqlite3`（或对应数据目录中的同名数据库）内已发布的同事。新版配置不再读取旧键 `agent_id`，不做兼容回退。应用配置仍是飞书凭据的唯一来源，不新增凭据存储。

### 5.2 入站识别与互斥路由

1. 从当前 `FeishuChannel` 实例取得 `platform="feishu"` 与实际配置 `app_id`，不能从发送者字段、消息正文或 @ 列表反推接收应用。
2. 查询新版绑定：
   - 无有效新版绑定：返回“未接管”，沿用个人版现有路由。
   - 恰有一个有效绑定：由 JiuwenMate 路由独占处理该事件。
   - 多个有效绑定、失效同事或绑定信息冲突：记录可诊断错误并拒绝新版受理；不猜测 Agent，也不回落个人版。
3. 对 `sender_type="bot"` 的消息，仅新版有效绑定路径进入来源身份判断；个人版仍按当前行为过滤。自身回声须由可信发送方 app 身份精确判断。
4. 对群聊，必须确认事件来自已校验的 Feishu 接收通道，且接收 `app_id` 唯一绑定到目标 Agent；Feishu 已向该 Bot 投递此群事件即视为 Bot 在群、Agent 获准接入。不额外查群白名单。群准入与工作空间授权分开判断；请求上下文按 JM-14 授予 `workspace_read`，不授予 `workspace_write`。

绑定解析按 `platform + app_id` 查询；`app_id` 必须恰好命中一个已启用配置项且该项有非空 `persistent_agent_id`。新式配置中该值就是可见同事的 canonical `agent_id`；旧飞书连接 ID 仅在登记记录中的平台和 `connection_key` 匹配时兼容。0 个命中时未绑定并沿用个人版处理；多个命中、无效 Agent 或配置读取失败时拒绝新版受理且不回落个人版。当前单所有者本地部署以 `namespace_id="local"` 标识该数据空间；后续 JM-10 引入多用户 / 多工作空间身份时，再由 JM-10 将此局部映射替换为调用者实际 namespace，不改变 JM-08 的按 `app_id` 路由语义。

### 5.3 飞书事件到 core 请求的字段映射

| 输入事实 | JM-08 标准化 / core 字段 | 规则 |
| --- | --- | --- |
| 接收通道配置 | 绑定查询键 `platform + app_id`；解析结果为 `namespace_id="local"` 和由配置 `persistent_agent_id` 映射出的运行时 `agent_id` | `app_id` 来自当前 FeishuChannel；@ 不参与绑定查询；配置项需唯一、启用且绑定目标有效 |
| 平台消息 ID | `source_ref="feishu:message:<message_id>"`；`source.message_id` | 重投不变；不含 `app_id`，使同一事件跨 Bot 的身份一致 |
| 会话类型与 `chat_id` | 群：`GroupChatRepository.resolve` 后 `ConversationRef.group(group_chat_id)`；私聊：`ConversationRef.im_direct("feishu", chat_id)` | 群与私聊各自隔离；不同 Agent 在同一群有不同 Session |
| 发送者 | 群：`GroupMessage.sender_id`、`sender_name`、`sender_kind`；私聊：`DirectMessageSource` | Feishu 用户映射为 `human`；其他 Agent Bot 映射为 `agent`；人类缺少显示名时，用该群内各 Bot 的成员列表按 open_id 取飞书名，查询失败仍保留 sender ID。页面只把当前员工自己的 Agent 消息标为本人，其他 Agent 使用对应员工名；未知类型不得臆造身份 |
| 正文 | `RequestInput.text` 与群来源 `GroupMessage.text` | 保留消息正文；附件消息无正文时仅顶层 Request 使用 `[附件消息]` 满足非空文本契约，来源正文仍为 `None`；不把调试 / 传输字段拼入正文 |
| @ 列表 | 共享归档保留 Feishu 原始 `open_id`；Request 的 `GroupMessage.mention_ids` 在当前接收 Bot 被 @ 时追加绑定的内部 `agent_id` | Bot 是否被 @ 由当前应用的 `bot_open_id` 与原始 @ 列表精确匹配；只改本次 Request 副本，不改公共群归档；PA-07 以内部 `agent_id` 确定进入 respond |
| 回复关系 | `GroupMessage.reply_to`；顶层 `reply_target` | 两者分别保留：前者表示来源消息回复关系，后者用于结果回到哪个平台会话；需与 JM-09 使用同一语义 |
| 附件 | `RequestInput.attachment_refs` 与 `GroupMessage.attachment_refs` | 当前只构造稳定的 `feishu:attachment:<message_id>:<file_key>` 引用，不下载文件；不传个人版绝对路径；文件读取和权限不属于 JM-08 |
| 接收时间 | `received_at` / 来源消息 `received_at` | 使用可信接收时间，统一时区；不要用处理排队后的当前时间覆盖平台消息时间 |
| JM-03 / JM-07 请求上下文 | `AccessSnapshot(principal_ref="feishu:<sender_kind>:<sender_id>", startup_scope=..., source_scope=..., policy_revision="jm08-feishu-v2")` | 私聊与群聊的两个 scope 均含 `chat`、`workspace_read`；私聊另保留 `workspace_knowledge_read`；均不含 `workspace_write`。群接入依据仍是 Feishu 已校验事件投递给已绑定 Bot |

群消息按 `RequestInput(kind="group_message", source=GroupMessage(...))` 构造；私聊按 `RequestInput(kind="direct_message", source=DirectMessageSource(...))` 构造。`request_input` 顶层与来源中的重复字段须按 core schema 同步填写，并由契约测试校验。定时任务不属于 JM-08。

### 5.6 JM-09 依赖的入站路由快照

Feishu 入站绑定校验成功后，JM-08 在调用 JM-07 受理 Request 时同时写入宿主侧 `RequestRouteSnapshot`，内容来自本次已校验事件，不从当前配置或消息正文反推：

| 字段 | 写入来源 | 用途 / 约束 |
| --- | --- | --- |
| `channel="feishu"` | JM-08 固定值 | 标记此 Request 的结果渠道 |
| `app_id` | `FeishuInboundEvent.receiving_app_id` | 固定本次接收 Bot；不保存 app secret |
| `target_id` | `FeishuInboundEvent.chat_id` | 飞书目标会话；不与消息 ID 混用 |
| `source_message_id` | `FeishuInboundEvent.message_id` | JM-09 可将文本结果回复到本次来源消息 |
| `source_reply_to` | `FeishuInboundEvent.reply_to` | 保留入站消息原有的回复关系；不替代目标会话或来源消息 |

快照随 Request 受理记录写入 JM SQLite，Request 重放使用首次受理时保存的快照。历史记录缺少快照时按不可安全路由处理，不查当前绑定“补猜”Bot。`RequestRouteSnapshot` 是 JiuwenSwarm 宿主数据，不扩展 agent-core 的 `RequestInput` 公共字段。


### 5.4 受理、幂等与并发

推荐调用顺序：


并发与隔离不变量：

- 同一 Agent、同一平台消息无论重投或由多个接收实例重复送达，只有一个 `(namespace_id, agent_id, source_ref)` Request。
- 同一平台事件面向不同 Agent 时，各自独立受理；禁止进程级或数据库级全局消息 ID 去重吞掉其他 Agent。
- 同一 Agent 在同一群使用 JM-03 的稳定群 Session；不同 Agent 在同群仍有独立 Session。
- FeishuChannel 的内存去重只是性能优化；正确性依赖 JM-03 的持久唯一约束。

**JM-07 联调注意：** 当前 `SessionScheduler.accept` 先检查 Session 排队数量，再调用 JM-03 的幂等 `accept_request`。因此，在队列已满时重放一个此前已受理的 `source_ref`，可能先得到 `QUEUE_FULL`，而不是既有 Request。它不会创建第二条 Request，但会让已成功事件的重投继续失败。JM-08 接入验收应覆盖此时序，并由 JM-07 确认是否需将“查重 / 幂等返回”置于容量拒绝之前；本文不擅自修改 JM-07 契约或实现。

### 5.5 失败处理

| 情况 | 处理 |
| --- | --- |
| 无新版绑定 | 不接管事件，进入既有个人版流程 |
| 新版绑定冲突 / 已失效 | 不派发、不猜测、不回落个人版；记录绑定标识与原因，日志不含凭据 |
| Feishu 事件校验失败或接收 Bot 未唯一绑定 | 不定位后续执行、不新建 Request；返回明确失败并保留诊断上下文 |
| JM-07 所需 Request 上下文缺失 | 不新建 Request；按 JM-07 既有执行契约报告装配失败，不在 JM-08 临时发明权限或默认上下文 |
| 消息身份缺失，无法形成稳定 `source_ref` | 拒绝受理；不生成随机 ID 伪装幂等成功 |
| JM-02 / JM-03 / JM-07 未启动或数据库失败 | 不报告已受理；记录错误并按真实 Feishu SDK 重投行为处理，不宣称 JM-08 自带 Inbox 恢复 |
| 重复事件 | 使用 JM-03 返回既有 Request；不得新建另一个同 Agent Request。队列已满时的重复处理见 JM-07 联调注意 |
| 可确认的当前 Bot 自身回声 | 仅在发送方应用身份与接收 `app_id` 精确匹配时过滤，避免循环 |

## 7. 兼容与迁移

| 兼容范围 | 处理方式 |
| --- | --- |
| 个人版飞书接入 | 未命中新版绑定时继续原有入口，包括当前 Bot 消息过滤、身份解析、`_user_messages` 队列及 AgentServer 路由；不修改个人版消息语义 |
| 新旧事件隔离 | 命中新版绑定后由 JM-08 独占处理；失败不回落个人版，确保一条事件不同时进入两套执行链 |
| 个人版数据与文件 | 不迁移个人版历史，不复用个人版 Session、个人版文件路径或附件落盘结果 |
| 新版绑定 | 外部配置只接受 `persistent_agent_id`，旧键 `agent_id` 不再兼容，升级配置时需手动改名；运行时仍映射为 `FeishuConfig.agent_id`。连接凭据复用既有安全配置途径，不把个人版同事 / 会话数据转换为新版数据 |
| 数据迁移 | 不需要。新版 Request / Session 从新链路受理开始创建；旧数据保留原归属与原读取路径 |

### 8.1 验证设计与通过条件

| 验证 ID | 场景 | 验证入口 | 预期结果 | 层级 |
| --- | --- | --- | --- | --- |
| JM-08-V-01 | `app_id` 绑定与消息字段映射 | `test_persistent_group_fanout.py`；构造群 / 私聊及含 @、回复、附件的 Feishu 事件 | 路由到绑定 Agent；RequestInput 类型、发送者、时间、正文、@、回复和附件引用与原事件一致 | 单测 + JM-02 / JM-03 / JM-07 组件集成 |
| JM-08-V-02 | 重放、多 Bot 与群准入 | 以同一 `message_id` 经不同 Bot 绑定重复提交；并发重放同一 Agent 来源；未绑定 / 冲突 `app_id` 或未通过 Feishu 事件校验 | 符合触发条件时同 Agent 只存在一条 Request，不同 Agent 独立受理；绑定 Bot 收到经校验的群事件即允许接入，不再检查额外群白名单；队列满重放行为符合 JM-07 确认后的语义 | 真实 SQLite、并发测试；绑定与事件校验用例；真机群补充验证 |
| JM-08-V-03 | 人类 / Agent 来源及个人版回归 | 以 `sender_type=user`、其他 Bot、当前 Bot 自身回声、未绑定个人版 app 发送事件；覆盖明确 @、正文名称、引用回复与交接重投 | 人类消息沿用回复模式；普通 Bot 群消息保留归档但不创建 Session / Request；明确 @ 当前接收者或有效交接才继续且幂等；自身回声不执行；私聊、个人版旧过滤及路由不变 | 单测；真实飞书测试应用和测试群 |

