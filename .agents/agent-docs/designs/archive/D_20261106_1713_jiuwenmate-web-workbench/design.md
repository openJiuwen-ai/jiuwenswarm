---
id: D-20261106-1713-jiuwenmate-web-private-conversations
type: D
slug: jiuwenmate-web-private-conversations
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate Web 会话工作台与管理观测
status: shipped
stage: archive
updated: '2026-11-06'
scope: JiuwenMate Web 会话工作台与管理观测；合并说明承接原各设计的独立机制、失败边界及验收范围。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-web-private-conversations
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-web-workbench
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-28'
  action: merge-documents
  basis: 用户授权合理合并 JiuwenMate D；维护范围承接 D-20261106-1713-jiuwenmate-management-observability。日期仅为文档管理操作，原归档、实施及验收依据分别保留。
supersedes:
- D-20261106-1713-jiuwenmate-management-observability
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
  - D-20261106-1713-jiuwenmate-request-dispatch-and-control
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
source_path_date: null
source_path_date_note: 承接 Web 私聊原记录 2026-10-14 和管理查询原记录 2026-10-16，合并范围无唯一原日期；原日期与文件名见合并前元数据。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-web-private-conversations
---

# JiuwenMate Web 会话工作台与管理观测

## 合并依据与阅读入口

本次按用户授权合并设计维护范围，沿用 D-20261106-1713-jiuwenmate-web-private-conversations，承接 [JiuwenMate 管理查询与执行统计（D-20261106-1713-jiuwenmate-management-observability）](../D_20261106_1713_jiuwenmate-management-queries-and-stats/design.md)。旧 D 保留全文、历史元数据、原锚点和附件，并以 superseded 双向定位本文。原 shipped 仅沿用双方各自既有归档范围，合并不新增批准、交付或整体验收结果。

计划子项 JM-10 私聊/历史子范围、JM-16 保留原编号、负责人、状态和证据；现行主条目由承接 D 维护，旧主条目作为历史子项入口。2026-11-28 只记录文档管理，文件名按原记录精度；来源日期不一致的合并范围省略后缀。

## 合并后的总体方案与职责

本专题统一维护 Web 工作台对会话、请求结果与活动事实的读取、重连补查及管理展示。私聊历史与管理统计共同消费同员工/命名空间的持久化请求、事件和渠道事实，统一解释页面投影与执行状态的关系。统计接口、时间语义、分页及旧响应兼容仍独立分节保留。

```mermaid
flowchart LR
    A[当前员工与命名空间] --> B[会话列表 / 历史 / 请求查询]
    A --> C[活动及渠道查询]
    B --> D[响应归属 / 实时事件与历史去重]
    C --> E[按 Request、时段和实际平台聚合]
    D --> F[工作台 / 频道 / 活跃数据]
    E --> F
    G[切换或断线] --> B
```

### 会话与管理投影的状态权威

| 数据 | 权威 | 页面规则 |
|---|---|---|
| 会话标题、未读、当前选择 | WebConversationStore 与导航状态 | 不从会话标题推断每条任务，迟到响应核对员工及会话 |
| Request/Execution、消息与终态 | 请求仓库、持久化 Core 事件 | 页面 idle、清空输入框或推送到达不能证明执行退出或平台送达 |
| 时长、任务数、Token、渠道数 | ActivityQuery / ChannelRecords 的派生结果 | Token 统计不确认预算账单；短任务取整为零分钟仍可能有任务 |
| 平台归属和完整性 | 真实路由与已存渠道事实 | 按实际 IM 平台聚合，Web 不作为独立 IM 平台，缺字段不伪造名称 |

<a id="merge-management-projection"></a>
### 管理查询与统计的统一机制

会话读取先限定员工和命名空间，历史与实时事件按请求/输出标识去重并补偿；切换、关闭或删除会话后，拒绝迟到响应污染新视图。重连补查本身不创建执行。

管理查询在相同可信范围读取已保存的请求、事件与渠道记录，按时间区间计算活动。每条 Request 优先采用自身输入形成标题，渠道按实际平台归并，任务数与分钟分别表达，保留旧响应缺字段的展示兼容。时间和分页边界避免重复/漏计；迟到事件可能改变后续统计，不承诺所有表的全局实时快照。

权限不符、记录不可读或缺少平台名时保留错误或可解释标识，不用其他员工数据补齐，不把加载错误伪装成没有历史。统计刷新只读事实；控制、恢复、审批和预算继续读取各自权威记录。办公室任务中心按原范围排除，合并不扩大成已交付功能。

原取舍均承接：事件及时性与历史补偿结合，代价是来源核对和去重；从事实派生管理统计，代价是迟到及缺字段影响；按 Request 标题与实际平台呈现，代价是兼容旧响应。本工作台不建立第二套执行状态机或预算计量。

### 实施、兼容与整体验收

F_10_02 和 F_16 保留会话接线与管理查询各自执行证据。联合条件覆盖员工/会话切换、迟到事件、断线补查、只读刷新、长短任务、Request 标题、渠道归并、缺字段、权限与时段/分页边界和个人版回归。采用原各 D 第 8 节及 JM-10 私聊/历史子范围、JM-16 条件；历史静态 UI 草稿保持独立，任务中心和真实模型/平台待验范围继续按原证据解释。

## 当前实施与原稿导航

- [F_20261016_jiuwenmate_web-workbench_office-activity.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_16_management-query.md)
- [F_20261014_jiuwenmate_web-workbench_history-and-state.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md)

- [被承接 D 的完整原文与附件](../D_20261106_1713_jiuwenmate-management-queries-and-stats/design.md)
- [原附件 jiuwenmate-f-16-management-query-design.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_16_management-query.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)

<details>
<summary>承接 D 合并前完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-web-private-conversations
type: D
slug: jiuwenmate-web-private-conversations
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate Web 私聊会话与历史交互
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含 WebConversationStore、私聊 RPC、请求提交、历史与断线恢复的页面接线；不替代后端执行权或审批状态权威。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-web-private-conversations
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: web-private-chat
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
path_date: "2026-10-14"
path_date_note: "原设计输入摘自 F_10_02_web-private-chat，来源记录日期一致。"
`````

</details>

## 承接 D 合并前完整原文

以下保留全部原文、锚点及原日期；原范围排除和旧标题按当时版本解释，当前共同边界以本文合并章节及原稿对应关系为准。

# JiuwenMate Web 私聊会话与历史交互

## 1. 设计定位与阅读说明

让 Web 用户在员工私聊中创建、切换和恢复会话，显示真实请求历史及状态，同时避免慢响应覆盖当前会话。

本专题以独立目标、职责和验收边界组织 1 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

用户可以切换员工和会话，而历史加载与实时事件仍在返回。私聊需要同时核对当前员工、会话和请求来源，避免慢响应覆盖新视图，并在断线后从后端事实恢复展示。

### 2.2 范围与非目标

包含 WebConversationStore、私聊 RPC、请求提交、历史与断线恢复的页面接线；不替代后端执行权或审批状态权威。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 本专题没有新增一份 S；现有服务/DTO 的真实定义及相关 F 的源码入口是契约核对依据。本次不为文档拆分补造协议或状态。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_10_02](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md) | WebConversationStore、Web 适配器与 AgentManager 实现私聊会话管理、请求提交和历史查询接线。 | 加载历史、断线重连与真实模型结果需要分别验证；旧验证仅支持各自版本和范围。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

WebConversationStore 维护属于当前员工与命名空间的会话元数据，WebAdapter/AgentManager 提供会话列表、历史和请求提交。前端 usePrivateChat/useConversations 按当前员工和会话读取结果，实时事件与补查历史共同恢复视图。页面切换只改变当前投影，不能把旧请求的响应、草稿或活动状态套到另一个会话。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 会话元数据与实际执行历史分开，便于排序、标题和未读处理，但不能用标题推断每条任务内容。
2. 事件提供及时性、历史提供补偿，两者需去重，不能仅依赖长连接永不丢失。
3. 复用既有员工配置和请求入口，不为页面建立第二套执行状态机。

### 4.3 正常链路与完成条件

1. 核对员工与命名空间，打开已有会话或通过服务创建新会话。
2. 加载该会话持久化历史并订阅对应事件，绑定请求和输出来源。
3. 发送文本经宿主受理，不以输入框清空或临时消息代替后端确认。
4. 切换或重连时核对响应归属并补查历史，保留服务端请求和审批状态。

## 5. 详细设计

### 5.1 数据、身份与状态权威

会话标识、当前选择、未读/标题等是页面导航与元数据；Request/Execution、消息和终态来自后端。员工和会话必须同时参与响应核对，不能仅按一段聊天文本判断来源。

### 5.2 错误、失败与副作用

历史加载失败要保留明确错误或重试入口，不用空列表伪装没有历史。切换后迟到响应、断线和已删除/关闭会话应按当前归属拒绝更新；错误不自动触发重复执行。

### 5.3 并发、顺序与提交边界

不同会话的请求和订阅可能并发，前端只接收匹配当前归属的投影更新。服务端仍负责同 Session 串行；页面显示 idle 不意味着 Core 已退出。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/web_conversations.py](../../../../../jiuwenswarm/server/jiuwenmate/web_conversations.py) | default_title、WebConversation、WebConversationStore | F_10_02 |
| [jiuwenswarm/server/jiuwenmate/web_adapter.py](../../../../../jiuwenswarm/server/jiuwenmate/web_adapter.py) | configured_model_catalog、StreamPublisher、JiuwenMateWebAdapter | F_10_02 |
| [jiuwenswarm/server/jiuwenmate/agent_manager.py](../../../../../jiuwenswarm/server/jiuwenmate/agent_manager.py) | ReplyDraft、reply_draft、RequestView、AgentManager | F_10_02 |
| [jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/usePrivateChat.ts](../../../../../jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/usePrivateChat.ts) | usePrivateChat：请求、实时事件与历史补查 | F_10_02 |
| [jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/useConversations.ts](../../../../../jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/useConversations.ts) | useConversations：员工会话列表与当前选择 | F_10_02 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_10_02 | [F_10_02 JiuwenMate Web 私聊、历史与状态接入：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md) | [test_web_private_chat.py](../../../../../tests/unit_tests/server/jiuwenmate/test_web_private_chat.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 员工配置发布与连接身份](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md)、[JiuwenMate 请求受理、会话调度与执行控制](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留既有私聊会话标识、已保存历史和 API 形状，不把静态 UI 演示稿当成后端完成证据。真实模型与部署 WebSocket 路由另行验证。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 会话切换与发送 | 打开两个员工或会话，分别加载历史、发送消息并观察服务端受理。 | 消息、草稿和活动状态属于正确会话，不因切换重新派发任务。 |
| 慢请求和断线 | 延迟历史响应，切换会话后再返回，并断开重连事件流。 | 旧响应不覆盖当前会话，补查历史与实时消息不重复、不伪造成功。 |
| 错误与历史修订 | 构造不存在/已删除会话和多 Request 共用标题的历史。 | 错误可解释；每条请求事实和展示标题的来源保持分离。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

浏览器实际交互、网络中断及真实模型响应需要与后端联合验收，已有页面测试只支持其覆盖范围。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-10 私聊子范围 及 [F_10_02_web-private-chat](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md)，仅校准已有专题的管理阶段。会话、流式及历史补查已有组件和真实 Core/替代模型证据，F_10_02 还保留后续历史加载修复；真实模型的浏览器操作、流式与 Markdown 联合验收未完成，没有专题整体交付确认。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：WebConversationStore、私聊 RPC、历史与请求状态查询均有实现，usePrivateChat/useConversations 已由工作区页面消费。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_10_02_web-private-chat | [F_10_02_web-private-chat.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_10_02 JiuwenMate Web 私聊、历史与状态接入：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


## 补整理时的来源核对

下列原入口涉及后续类型或配套专题，当前保留原定位及边界，交付后补可用链接。

- `../../../../history/develop-sync-b2e37c55e/retired-2c312ba82009541000fc.md`


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_10_02_web-private-chat.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_10_02_web-private-chat.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
