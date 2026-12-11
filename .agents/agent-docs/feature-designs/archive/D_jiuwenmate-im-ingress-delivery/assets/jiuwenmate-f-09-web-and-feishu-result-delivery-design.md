---
title: JiuwenMate F_09 历史设计输入
type: reference
author: yan_zj
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_09_web-and-feishu-result-delivery
---

# JiuwenMate F_09 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate IM 接入与候选结果投递。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_09_web-and-feishu-result-delivery](../../../../implementation-records/F_20261015_jiuwenmate-im-ingress-delivery_web-feishu-results.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

新版执行链已经把 `output.proposed` 候选写入 JM-04 的 `candidate_outputs`，`execution.final` 只通过 `output_refs` 引用这些候选。JM-10.02 的 Request 查询现在会带回文本 delivery 状态：Web 行在 final 与候选同一事务提交后记为 `available`；浏览器 WebSocket 仍是尽力通知，不参与成功判定。

飞书入站由 JM-08 根据事件中的 `receiving_app_id` 定位绑定，并把 `chat_id` 作为 `RequestInput.reply_target`。本次已在 Request 受理时持久化 `RequestRouteSnapshot`（接收 `app_id`、目标 `chat_id`、来源消息 ID 与来源 `reply_to`），历史记录缺失快照时不推测路由。

个人版 Gateway 的 `FeishuChannel.send()` / `_create_and_send_message()` 保持原样；JM-09 新增独立文本发送入口，读取 Feishu SDK 实际 `message_id`，通过 E2A ACK 回写 JM SQLite。`MessageHandler.robot_messages` 不作为 JM-09 投递事实。旧版实现只提供 final-only、精确 Bot 路由等经验，未迁移其 JSONL 归档或内存 `Future`。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| Web 请求产生 final 输出 | 可从候选读文本 | final 与候选同事务持久化，并在 `request.get` / `chat.history` 返回 `available` 状态；WebSocket 仅尽力通知，不等待浏览器 ACK |
| 飞书请求产生 final 文本输出 | 无 JM-09 专用出站路径 | 持久 outbox 依赖该 Request 的路由快照，按唯一 `app_id` 发送 Markdown 卡片并将 SDK `message_id` ACK 持久化；私聊新建消息不引用用户原消息，群聊仍回复来源消息 |
| 发送超时、重投或进程重启 | 无法区分未发送、已发送但回执丢失 | 用持久幂等键及回执核对；无法确认时保持 `unknown`，不盲目换新键重发，也不重跑 Agent |
| final 引用文件候选 | 按 PA-08 的 `file_ref`、大小和工作空间相对路径生成候选 | 校验 Agent `output/<文件名>` 与记录摘要一致；Web 直接链接原文件，Feishu 上传原文件并持久化 `file_key` 供重试复用 |
| Agent 请求群内其他员工接力 | 终态文本没有目标员工的原生 @，不能触发对应员工的入站处理 | 从当前群的有效成员动态生成协作上下文；终态消息中的明确目标被解析为该群已授权员工，并转换成飞书原生 Bot @。接力完全经过公开群消息和目标员工自己的入站链路，不调用后台 Agent-to-Agent 接口 |

### 2.3 本次范围与非目标

## 4. 总体方案与设计取舍

### 4.1 方案概览

采用“final 事务写入投递账本 + AgentServer 可恢复投递 + Gateway 执行平台副作用 + 回执回写”的路径。JM-04 保存 final 时，为被引用的候选建立投递记录：Web 结果可查询，飞书结果进入 `pending`。文本和文件都通过带 `delivery_id` 的 E2A server-push 交给 Gateway，Gateway 发回平台回执；群接力只丰富终态文本的目标 Bot mention，不另建后台 Agent 通信。文件从共享工作空间 `output/` 校验并直接读取，不建立第二份宿主副本。

```mermaid
flowchart LR
    C[Agent Core<br/>output.proposed + final.output_refs] -->|CommitPort.record| R[(JM-04 SQLite)]
    R -->|同一事务：final + result_deliveries| O[持久投递账本]
    O -->|Web: available| H[request.get / chat.history]
    H --> W[Web 页面查询结果]
    O -.尽力通知.-> WS[WebSocket 通知<br/>无需浏览器 ACK]
    O -->|Feishu: pending| D[DeliveryService]
    D -->|带 delivery_id / 稳定幂等键| G[Gateway E2A 出站适配]
    G --> F[精确 app_id 的 FeishuChannel]
    F -->|message_id / file_key| G
    G -->|发送结果回执| D
    D -->|持久化回执后 delivered| O
    PA[PA-08 受控 file_ref] -->|授权解析| D
    P15[PA-15 写操作意图记账] -.仅当发送由副作用工具触发.-> D
```

图中实线表示持久结果与实际投递交接，虚线表示不构成成功依据的通知或后续调用。队列只用于唤醒；数据库状态和平台回执才是可恢复的事实。

### 4.2 关键决策

#### D-01 只投递 final 明确引用的候选

- 选择与依据：以 `execution.final.output_refs` 为允许外发集合，并通过 JM-04 `candidate_output(namespace_id, output_id)` 取内容。过滤 `share_mode` 时遵循 core 输出契约；不把过程事件、草稿或未采用候选拼成群回复。
- 代价与成立条件：候选必须先可靠写入，final 才能创建完整账本；缺失候选是契约错误，不以“空回复”绕过。
- 实现体现：投递账本事务、Web 投影和飞书发送均从同一组 output refs 派生；对应 JM-09-V-02 / V-03。
- 相关候选：R-01（投递流式 delta）会让过程文本越过最终输出边界，因此拒绝。

#### D-02 Web 的“成功”是服务端可查询，不是浏览器确认


#### D-03 飞书采用持久 outbox，不能把内存队列当成功

- 选择与依据：飞书发送是外部副作用，必须先持久化 `pending`，由后台投递器执行；收到 Gateway 的平台回执并成功保存后才标记 `delivered`。发送失败不会重跑 Agent。
- 代价与成立条件：平台已接收而本地回执未保存时存在未知窗口；必须用同一稳定幂等键核对或查询。无法确认就保留 `unknown`，不自动生成新键重发。
- 实现体现：`result_deliveries` 唯一键、阶段状态、E2A 回执、启动恢复；对应 JM-09-V-03。
- 相关候选：R-03（只 `put` 到 `robot_messages` 即标记送达）不具备持久事实与回执，拒绝。


- 选择与依据：同一 Agent 可能绑定多个应用；群里可能有多个 Bot。必须使用本次入站的 `receiving_app_id`，不能用 `agent_id` 或当前配置反查一个“看起来合适”的 Bot。`reply_target` 是会话（`chat_id`），来源 `message_id` 与来源 `reply_to` 是消息关系，彼此不能混用。
- 代价与成立条件：新旧 Request 的数据兼容要保留明确行为；缺少快照时 fail closed。
- 实现体现：JiuwenSwarm 宿主侧 `RequestRouteSnapshot` 在 JM-08 受理时持久化；Gateway 仅按快照路由；对应 JM-09-V-01，自动化覆盖通过，真实 Feishu 联调待做。
- 相关候选：R-04（发送时读取最新 binding）会在绑定变化后改变原请求身份，拒绝。

#### D-05 Gateway 保留飞书凭据，AgentServer 只请求发送并保存回执

- 选择与依据：复用 Gateway 的 FeishuChannel 与现有 `app_id` 配置；AgentServer 不直接持有飞书 app secret，也不从 Agent Core 读取 SDK 客户端。
- 代价与成立条件：普通 `robot_messages` 仍可传输，但不能作为 JM-09 完成依据；真实平台 UUID 去重语义仍需验证。
- 实现体现：JM-09 专用发送适配返回实际 `message_id`，文件发送还会回传 `file_key`；个人版通用 `send()` 的返回与重试语义保持原样。
- 相关候选：R-05（在 AgentServer 直接调用飞书 Open API）会重复维护凭据与渠道连接，拒绝。

#### D-06 文件按 PA-08 引用校验后直接使用 Agent 工作空间文件

- 选择与依据：`file_ref` 是内容摘要，不是本地路径。AgentServer 依据 PA-08 授权解析并校验 `<Agent 工作空间>/output/<文件名>`；Web 与 Gateway 使用同一共享工作空间原文件，不另存宿主副本；飞书发送成功后保存平台 `file_key`。
- 代价与成立条件：Gateway 必须能访问与 AgentServer 相同的数据根 / workspace；分机部署没有共享挂载时，当前直读方案不可用，需另行实现受控文件传输。源文件被覆盖时不作为历史不可变归档。
- 实现体现：`result_deliveries.file_key` 持久化上传回执并可在后续发送尝试复用；当前没有单独的 `upload_status` / `send_status` 阶段表，真实平台阶段恢复仍待联调验证。
- 相关候选：R-06（把 `file_ref` 当文件系统路径或只记录上传成功）越过授权边界或把不可见资源误报为已交付，拒绝。

### 4.3 替代方案与排除理由

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 / 参与方 | 责任 | 本次必须保持的保证 |
| --- | --- | --- |
| `ExecutionRepository` / JM-04 | 在 final 提交事务中写入文本投递记录；提供状态查询、领取和更新 | final 引用的候选全部已保存；相同 final 重交不产生第二条逻辑投递 |
| `AgentManager` / `ResultDeliveryService` | final 确认持久后唤醒 worker；启动时将遗留 sending 标为 unknown，并扫描 pending | 不决定执行结局；结果未知时不盲目重发；投递错误不触发 Agent 重跑 |
| JM-08 入站 / `RequestRecord` | 固化来源渠道、Bot、会话和消息关系 | Feishu Request 的目的地来自首次受理事实；旧记录缺少快照时 fail closed |
| Gateway / Feishu 出站适配 | 精确选择 FeishuChannel，发送文本并返回平台 `message_id` | 凭据仅留在 Gateway；ACK 以 delivery ID 关联；个人版通用 `send()` 不改变语义 |
| JM-10 Web 查询 | 返回 final 引用的文本与 delivery 状态 | `available` 可从 Request 查询；WebSocket 断线不影响读取，不要求浏览器 ACK |
| PA-08 / PA-15 | PA-08 定义受控文件引用；PA-15 记录有副作用工具执行意图，但不提供消息发送接口 | JM-09 不伪造 core 事件、不越过 PA 的授权和调用契约；文本终态投递不依赖 PA-15 |

核心不变量：


### 5.2 关键类与函数设计

以下记录当前宿主实现状态；真实平台联调仍未完成。

| 名称 / 所属模块 | 变更 | 职责与调用边界 |
| --- | --- | --- |
| `RequestRouteSnapshot` / `execution_models.py` | 已新增，宿主内部模型 | 保存 channel、app、目标会话、来源消息和来源回复关系；旧 `RequestRecord` 缺字段时兼容读取；不扩展 agent-core 公共协议 |
| `ResultDeliveryService` / `delivery_service.py` | 已新增，内部服务 | 扫描 Feishu pending、等待 Gateway 回执、分类 unknown；不重跑 Agent、不自动重发 unknown |
| `ExecutionRepository` | 已扩展 | final + outbox 同事务写入；生成 Agent `output/` 逻辑 key，并持久化 Web / Feishu 状态及已上传 `file_key` |
| JM-08 E2A / `AgentWebSocketServer` | 已新增出站 ACK 入口 | 用 server-push 下发 delivery，接收 `jiuwenmate.delivery.ack` 并先持久化 ACK，再唤醒等待者 |
| Gateway `MessageHandler` / `ChannelManager` | 已新增文本路径 | 不进入 `robot_messages`；严格按 `app_id` 解析唯一 FeishuChannel，并返回关联回执 |
| `FeishuChannel.send_persistent_result` | 已新增 JM-09 专用路径 | 使用稳定 UUID 发文本 / 回复或已上传的文件消息，返回消息 ID 与 `file_key`；通用个人版 `send()` 行为不变 |
| `WorkspaceOutputFiles` / 群消息接力 | 文件直读宿主实现与群接力宿主实现已完成 | 按 PA-08 核对授权、`output/<文件名>`、摘要和大小；Gateway 以逻辑 key 解析同一工作空间文件；群接力只使用 final 文本和 JM-09 原生群 @ |

当前文本投递入口（内部实现）：

```python
await ResultDeliveryService.start()
await ResultDeliveryService.dispatch_pending(limit=100)
await ResultDeliveryService.apply_ack(ack)
```

`AgentManager` 的 commit observer 在 JM-04 final 事务成功后唤醒服务；worker 也周期扫描 pending，避免只依赖内存事件。`dispatch_pending` 只发送 final 事务建账的文本候选。函数返回本身不是事实，Feishu `delivered` 只能在 AgentServer 将 E2A ACK 写入 SQLite 后成立。

### 5.3 接口定义与消息契约

#### JM-08 入站 Request 路由快照

在现有 JM-08 E2A 入站事件已有的 `receiving_app_id`、`chat_id`、`message_id`、`reply_to` 上扩充宿主持久化：

| 字段 | 类型 | 约束 | 语义 |
| --- | --- | --- | --- |
| `channel` | `"web" \| "feishu"` | 必填 | 受理时的来源渠道 |
| `app_id` | `str \| None` | Feishu 必填 | 实际收到本事件的 Bot 应用；Web 为空 |
| `target_id` | `str` | 必填 | Web 会话键或 Feishu `chat_id`；对应既有 `reply_target` |
| `source_message_id` | `str \| None` | Feishu 群消息应提供 | 本 Request 对应的入站消息 ID；作为回复关系定位依据 |
| `source_reply_to` | `str \| None` | 可空 | 入站消息原本回复的消息 ID，仅保留上下文；不替代 `source_message_id` 或 `target_id` |

快照只存在于 JiuwenSwarm 的 `RequestRecord` / JM 数据库，不要求 agent-core `RequestInput` 新增飞书配置字段。`receiving_app_id` 必须在 JM-08 校验绑定时确定，不可从消息正文、mention 列表或执行结束时的当前配置推导。

#### Gateway 出站命令与回执


字段按最小必要原则传递：不传 app secret、不传 Agent 内部日志、不传绝对本机路径；文件使用限定在 `output/<文件名>` 的逻辑 key。回执包含 Feishu `message_id`，文件上传后还包含 `file_key`。Feishu SDK 请求携带稳定 UUID，但真实平台的去重行为仍须按目标租户与 API 验证。

### 5.4 数据模型与事实归属

JM-04 同一 `agents.sqlite3` 的 `result_deliveries` 保存投递状态，不复制 Agent 候选正文；宿主异常通知的安全正文单独保存在 `notice_text`：

| 数据 | 隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 来源路由快照 | `(namespace_id, request_id)` | Request 持久记录 | JM-08 校验通过、Request 受理时一次写入；不可在投递时改写 |
| 投递记录 | `(namespace_id, delivery_id)`；唯一键 `(namespace_id, request_id, output_id, channel, target_id)` | `result_deliveries` | final 事件与候选引用在同一 SQLite 事务内创建；状态由 DeliveryService 以事务 / CAS 更新 |
| 候选正文 / 文件引用 | `(namespace_id, output_id)` | JM-04 `candidate_outputs` / core output event | JM-09 只读引用；投递记录不复制正文或本地文件路径 |
| 宿主异常通知 | `(namespace_id, execution_id)`；每次 Execution 最多一条 | `result_deliveries.notice_text` | 异常终态同事务写入；宿主执行 / 收尾失败状态与通知同事务保存，防止重启误续跑。不是 core 输出，查询和归档时不得用同名候选替换正文 |
| 外部回执 | `(namespace_id, delivery_id)` | `result_deliveries.external_message_id` / `file_key` / `error_code` | 收到 Gateway ACK 后保存；重试复用已有 `file_key`，不重复上传 |

当前 `result_deliveries` 包含 `delivery_id`、`request_id`、`execution_id`、`output_id`、`channel`、`target_id`、`status`、`idempotency_key`、`attempt_count`、`external_message_id`、`file_key`、`error_code`、可空的 `notice_text` 和时间戳。旧库初始化时只补充可空列，不回填历史失败通知、不改旧投递状态。通知行的 `output_id` 只是 outbox 内部引用，不指向或创建 core 候选；正文由 `notice_text` 提供。数据库不保存文件正文或物理路径；凭据与未脱敏平台响应不落库。上传与文件消息发送在一次 Gateway 调用中完成，若已有 `file_key` 则只复用该 key，不重新上传。

### 5.5 状态机与生命周期



### 5.6 正常执行流程

1. JM-08 在受理 Feishu 事件时把 `receiving_app_id`、`chat_id`、`message_id` 和来源 `reply_to` 存入 Request 路由快照；Web Request 在 JM-10.02 提交时保存 `channel="web"` 与会话目标。
2. Agent Core 提交 `output.proposed`；JM-04 保存候选。随后提交 `execution.final` 时验证每个 output ref，并在同一事务中写 final 与 delivery rows。非终态事件不建终态投递。
3. Web delivery row 标记 `available`；`RequestView.deliveries` 随 `request.get` / `chat.history` 返回状态。WebSocket 可通知页面，但页面断线后通过历史查询补齐。
4. `AgentManager` 在 final 事务成功后观察事件并唤醒 `ResultDeliveryService`。服务按路由快照领取 Feishu pending，经 E2A server-push 交给 Gateway；Gateway 只匹配唯一 `app_id` 的 FeishuChannel。
5. 文本结果使用含 `lark_md` 元素的 Feishu interactive 卡片，以便渲染 Markdown。群聊通过 reply API 回复本 Request 的 `source_message_id`；私聊使用 create API 直接向 `chat_id` 发送，不附带原消息引用。历史来源的 `reply_to` 仍只作为上下文保存，不替代目标会话或来源消息 ID。普通终态回复不复制入站 `mention_ids`。群聊执行可读取当前群内有效员工的动态名单；只有最终文本中明确指向名单成员的协作请求才附加结构化目标，Gateway 将其渲染成飞书原生 Bot @。该消息仍由原发送 Bot 发到同一群，目标员工通过自己的 JM-08 入站链路收到 @ 后执行；JiuwenSwarm 不直接调用目标 Agent。私聊、群外员工、歧义目标和无效目标均不生成 @。
6. 文件结果沿同一发送路径上传并发送可见文件消息；回执里的 `file_key` 使重试不再重复上传。
7. Gateway 返回 `message_id` ACK 后，AgentServer 先持久化 receipt 再结束发送等待；迟到 ACK 可更新 unknown；Request final 状态不回滚、不重新执行。

```mermaid
sequenceDiagram
    participant Core as Agent Core
    participant DB as JM-04 SQLite
    participant DS as DeliveryService
    participant GW as Gateway E2A
    participant FS as Feishu API
    Core->>DB: record(output.proposed)
    Core->>DB: record(final)
    Note over DB: 同事务保存 final + pending delivery
    DB-->>DS: 提交后唤醒 / 启动扫描恢复
    DS->>GW: delivery_id + stage + 固定路由 + 幂等键
    GW->>FS: 上传或发送
    FS-->>GW: file_key 或 message_id
    GW-->>DS: 关联 ACK / 回执
    DS->>DB: 保存回执后推进状态
```

### 5.7 异常、中断与重试处理


### 5.8 并发与一致性

同一 SQLite 唯一键防止重复 final / 重复唤醒建立多条投递；投递器以状态条件更新或事务领取单条 pending，避免两个 worker 并行发送。SQLite 事务只覆盖本地 final、候选引用和 outbox 记录，不覆盖 Gateway 或飞书 API；跨进程不宣称原子事务。

外部调用前先提交 `sending` 和稳定 idempotency key；外部调用后先保存回执，再标记 delivered。进程在两者之间崩溃时，重启后恢复为 `unknown` 并对账。WebSocket 与历史查询存在通知竞态不影响正确性，因为历史查询依赖持久结果，而非通知顺序。

### 5.9 持久化与恢复

建议沿用 JM-04 的 `agents.sqlite3`，新增表由现有 `ExecutionRepository` 初始化；终态投递记录与 final 一起提交，避免“final 已成功但系统没有任何待投递事实”的窗口。数据库升级只增表 / 增字段，不改写现有事件与候选记录。

AgentServer 启动后扫描 `pending`、过期 `sending` 与 `unknown`：`pending` 可投递；过期 `sending` 先归为 `unknown`；`unknown` 只有核对成功、确定未发送或经显式人工决策后才能推进。飞书 message ID、file key 和每阶段的幂等键必须在原记录上恢复，不生成新的业务输出或 output_id。Web 可根据原 final 与候选记录重建查询视图；WebSocket 不恢复历史推送。

### 5.10 按需专项设计：飞书文件、JM-08 / JM-10 / PA 适配

#### 飞书与 Web 文件映射

| 候选类型 | Web | 飞书 | 完成条件 |
| --- | --- | --- | --- |
| `share_mode=message` | 查询接口返回文本 | 由快照 Bot 向目标会话发送文本 / 回复 | Web 已可查询；Feishu 有已保存 `message_id` |
| 文件类 `share_mode` | 查询接口返回受控文件描述；下载由带认证的服务端路由解析 `file_ref`，不返回物理路径 | PA-08 resolver → Gateway 上传 → 可见文件消息（按 PA-08 share mode） | 上传与所需可见消息阶段分别成功并落库 |
| 未知 / 尚未支持的模式 | 不把引用伪装成可下载链接 | 不发送原始 `file_ref` | 记录不支持 / blocked，等待 PA-08 契约，不降级为裸路径或文本猜测 |

Persistent Agent 工作空间的最终文件源路径遵循 F_14/JM-14：Agent 将需要交付的文件复制或移动到当前 Session 的 `sessions/<session_id>/output/<文件名>`，再通过 `share_file` 以工作空间相对路径引用。文件交付与下载定位均保留 Session ID，避免跨 Session 解析。

二维码 PNG 等现有 `_is_image_file` 支持的图片通过既有 `image.create` 接口上传，并发送 `msg_type=image`，直接在聊天内展示；PPT、PDF 等继续上传和发送普通文件。复用 JM-09 现有 `file_key` 回执字段保存平台上传标识：图片保存原始 `image_key`，普通文件保存原始 `file_key`；重试时按 Feishu 图片标识的 `img_` 前缀还原图片消息类型，无需重新读取工作空间文件。升级前已按普通文件上传的 PNG 仍复用其旧文件 key 按文件发送，不把旧文件 key 当图片 key 使用。图片上传失败时返回既有上传失败结果，不自动另发文件；图文说明、稳定 UUID 和未知结果规则保持。此调整仅作用于 `send_persistent_result`，个人版图片、文件发送流程不变，不增加工具、配置或数据库字段。平台消息格式见[飞书图片消息说明](https://open.feishu.cn/document/server-docs/im-v1/message-content-description/create_json)。

本方案最初设计由宿主将文件复制到内部 `outputs/`；该复制设计已由 **2026-10-21 JM-09 实施调整**替代。当前不再创建或读取宿主 `outputs/`：AgentServer 在接收文件候选和终态时核验来源文件的大小与 SHA-256；Web 文件视图及 Gateway 投递使用 `namespace_id/agent_id/sessions/<session_id>/output/<文件名>` 逻辑 key，在同一个 Agent 工作空间中重新解析并核验原文件。绝对本机路径不进入 Gateway 消息。Web 下载 URL 指向该 Session 原文件，不创建副本；Feishu 上传成功后保留平台 `file_key`，后续重试可直接复用，不要求重新读取源文件。Agent 根目录旧 `output/` 及历史 `outputs/` 不会被代码自动迁移或删除，新文件工具和投递解析不将其视为 Session 交付目录。

直接使用 Session 源文件意味着它不是不可变归档：如果 Agent 后续覆盖或删除同名文件，重新生成 Web 文件视图或执行尚未上传的 Feishu 投递时会因摘要或大小不匹配而失败关闭；已经上传并记录的 Feishu `file_key` 仍可用于后续发送。已签发的 Web 下载 URL 当前携带的是受签名保护的文件路径，不携带内容摘要；如果文件在签发后被覆盖，旧 URL 可能读到新内容。需要保留历史版本时，应使用不同文件名；Web URL 的下载时内容校验留作后续增强，不恢复 `outputs/` 副本。

这个目录约定本身不等于 PA-08 `file_ref` 解析、Web 下载、飞书上传或文件消息投递已完成；这些仍按上表的授权解析和分阶段投递契约验收。

如果 JM-09 实施时尚无按 Request 授权解析 `file_ref` 的服务端接口，文件 Web 下载与 Feishu 文件发送应保持关闭；不能为了“闭环”绕过 PA-08 或 PA-14 的权限边界。

#### JM-08 已完成的 JM-09 前置适配

1. **入站路由快照持久化。** JM-08 在绑定与事件校验成功后、调用 JM-07 受理 Request 时写入宿主 `RequestRouteSnapshot`：`app_id`、`chat_id`、来源 `message_id`、`reply_to`。快照落入 `RequestRecord`，旧 Request 缺快照时兼容读取但按不可安全路由处理，不从当前绑定补猜。
2. **Gateway 出站及 ACK。** 新增 JM-09 专用 E2A server-push / ACK 路径，包含 `delivery_id`、阶段和固定 `app_id`；Gateway 使用现有凭据与精确匹配的 `FeishuChannel` 执行发送并返回平台回执。只进入 `_robot_messages` 不作为交付证据。
3. **专用文本发送适配。** `FeishuChannel.send_persistent_result` 支持文本发送 / 回复、稳定请求 UUID，并返回真实 Feishu `message_id`；群接力标记只在动态群成员校验后映射为目标 Bot 原生 @。文件上传和 `file_key` 尚未实现。发送超时或 ACK 不确定时维持 `unknown`，不自动换键重发。
4. **个人版隔离。** 新能力仅由 JM-09 E2A / 新版 delivery route 触发；个人版既有 `MessageHandler` 和通用 `FeishuChannel.send()` 保持原样。个人版消息路由与附件用例已纳入本次聚焦回归。

这些改动已同步到 [F_08](../../../../implementation-records/F_20261014_jiuwenmate-im-ingress-delivery_feishu-group-fanout.md) 的入站快照责任边界和验证证据。JM-08 仍待真实 Feishu 应用 / 群联合验收；本次不改变架构文档定义的 Gateway / AgentServer 职责。

#### 群内 Agent 接力

接力是终态群消息的一种受限渲染方式，不是后台 Agent 调用，也不需要新的协作工具。执行上下文只展示当前群内处于有效绑定状态且已发布的员工，并说明群内交接必须通过公开消息完成。输出必须明确提出交接并指向名单中的唯一成员；宿主将显示名解析成内部员工 ID，投递负载仅携带解析出的 ID。Gateway 结合绑定配置中的员工 ID 与 Bot `open_id` 生成飞书原生 `<at>`，用户可见文本保留可读名称。

解析必须 fail closed：不在当前群名单、多个同名候选、发送者自身、私聊、缺少 Bot `open_id` 或无有效群绑定时不构造原生 @；不根据近似匹配猜测目标。消息仍按 JM-09 原有 app / chat / source-message 快照发送并回 ACK。目标 Bot 收到群消息后按 JM-08 事件归档、@ 映射及 PA-07 自身响应路径继续执行，随后可用同一机制接力给下一位动态成员。目标不可用时由飞书发送或目标入站链路体现失败，不由后台绕过消息再次调用。

普通 Bot 公开消息只归档，不自动触发其他 Agent。只有飞书原生 @ 当前目标 Bot，或 `continue_handoff` 校验已投递消息及指定接收者后构造的明确 @ 事件，才继续 JM-08 受理；引用回复、正文提及名称不等于交接。交接重投仍按目标 Agent 与平台消息 ID 幂等，不为普通结束语新增后台调用。

#### 旧版实现取舍

旧版参考仓 `C:\yzj\files\cyc_jiuwenswarm\jiuwenswarm\server\runtime\persistent_agents` 中的 `execution_result_handler.py`、`conversation_archive.py`、`agent_manager.py`、`group_collaboration_tools.py` 及 Gateway 文件 ACK 路径，结论如下：

| 旧版做法 | 处理 | 原因 |
| --- | --- | --- |
| `GroupResponseAccumulator` 等到成功终态再对群输出 | 复用“final-only、不外泄 reasoning / 工具过程”的语义；新版以 core `final.output_refs` 作为唯一输出来源 | 新版已经有更明确的候选与终态协议，不复制旧累积器作为事实来源 |
| 飞书发送后读取 `message_id`、文件上传后读取 `file_key`，再记录对外结果 | 复用“真实平台回执”语义；改为写入 JM-04 SQLite 投递账本和阶段状态 | JSONL archive 写失败只记日志，不能证明可靠恢复 |
| `persistent_file_route` + 随机 delivery ID + 进程内 `asyncio.Future` 等 ACK | 仅复用“请求与 ACK 关联”的思路；改为持久 outbox、稳定幂等键与可恢复状态 | Future 在进程重启后丢失，不能作为最终状态 |
| Runtime 直接持有飞书客户端发协作消息 | 不迁移；统一由 Gateway 的渠道实例和凭据执行 | 避免 AgentServer 绕过 Gateway 边界；旧代码还会丢弃 `reply_to_message_id` |

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序


实施进度：I-01～I-07 的宿主实现已完成，自动化验证通过；文件投递直接使用 Agent 工作空间 `output/`，新路径不依赖宿主 `outputs/` 副本。真实 Web 下载、Feishu 文件上传与 Agent 端到端验收仍待执行；当前直接读取 Gateway 侧同一数据根下的 workspace，分机部署若无共享挂载需另建受控文件传输接口。新能力只装配到新版 JM 服务，不改变个人版通用发送 / 附件语义。

兼容核对结论：新增 JM 表和 Request 路由元数据只服务新版 JiuwenMate；现有请求记录须支持缺少新路由字段的读取。旧记录缺少接收 `app_id` 时不补猜测、不自动投递飞书。新增 JM-09 专用 Feishu 发送适配，避免修改个人版通用 `send()` 的返回类型、重试和消息过滤语义。

### 6.2 文档同步

- spec：投递状态和 E2A 消息为草案；评审并实现稳定后再建立 / 更新对应 spec，不能把本文草案当正式跨仓协议。
- 架构 / 模块约定：本次未修改架构文档；durable outbox 由 AgentServer / JM-04 持有、Gateway 返回平台 ACK 的实现边界及后续文档同步，仍按架构设计确认流程处理。
- 开发计划：JM-09 负责人、实现状态、验证证据与剩余前置已同步到计划条目；组件通过不等于 Web / Feishu 全范围交付完成。
- 其他入口：JM-08 的 Request 路由快照已同步到 F_08；PA-08 文件契约及 JM-09 直读 `output/` 的实现边界已记录于本文 §5.10 和 §8.2。

## 7. 兼容与迁移

本特性不迁移旧版 persistent-agent 的 JSONL archive、内存 ACK 或旧 route 数据。新版继续使用 JM 数据库；数据库变更仅新增投递表 / 宿主路由字段。已有 Request 若没有来源 Bot 快照，不自动补写或发送；旧个人版消息与 FeishuChannel 调用保持原行为。Feishu JM-09 通过专用适配调用，不改写个人版通用 `send()` 语义，并用个人版回归验证。

### 8.1 验证设计与通过条件

沿用开发计划的 JM-09-V-01～V-03，不重复建立第二套验收清单：


JM-09-V-01 的群接力通过终态 final 消息承载，自动化验证证明映射和入站链路边界，不等同于真实 Feishu 群验收。JM-09-V-02 的文件场景只有 PA-08 文件候选、resolver 和目标 `share_mode` 明确后才验收。个人版回归须覆盖普通 Feishu `send()` 和旧 Web / AgentServer 路由，不把新路径的 stub 测试解释为个人版兼容证明。

