---
id: D-20261106-1713-jiuwenmate-group-records-search-and-sharing
type: D
slug: jiuwenmate-group-records-search-and-sharing
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 群协作、历史检索与来源分享
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含群归档、搜索/游标、回复协作策略、来源分享批准与窗口失效；不代替平台用户 OAuth 或普通工具安全许可。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
- agent-core/D-20261106-1713-persistent-agent-group-history-and-sharing
- agent-core/D-20261106-1713-persistent-agent-group-participation
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-group-records-search-and-sharing
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-group-collaboration
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - agent-core/D-20261106-1713-persistent-agent-group-history-and-sharing
  - agent-core/D-20261106-1713-persistent-agent-group-participation
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
source_path_date: null
source_path_date_note: 原设计输入 F_11_group-public-records、F_21_03_group-sharing-approval、F_21_cross-group-search、F_23_group-reply-mode 未提供唯一原日期。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-group-records-search-and-sharing
---

# JiuwenMate 群协作、历史检索与来源分享

## 1. 设计定位与阅读说明

在当前群成员与来源权限下保存和查找群事实，并让跨群正文、文件和在线文档的释放遵守可追溯的业务批准。

本专题以独立目标、职责和验收边界组织 4 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

已观测群消息、跨群搜索命中与实际可释放正文具有不同边界。群回复策略只决定参与方式，不能扩大读取范围；归档、检索和来源批准在同一数据释放链路内定义，实施仍分四个 F。

### 2.2 范围与非目标

包含群归档、搜索/游标、回复协作策略、来源分享批准与窗口失效；不代替平台用户 OAuth 或普通工具安全许可。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 宿主现行规约：[S_01_group-public-records](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_01_group-public-records.md)。群检索与分享确认协作见[对应 Core D](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-group-search-and-share/design.md)。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_11](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_11_group-public-records.md) | ConversationArchive、ChannelRecords 与 HostGroupChatPort 提供群归档、展示和宿主历史读取适配。 | 归档事实不自动授予跨群或来源内容授权；当前权限须在读取时核对。 |
| [F_21_03](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_03_group-sharing-approval.md) | GroupSharingService、GroupShareRepository 和 CLI 分享处理维护来源审批、窗口状态及内容释放。 | 普通工具许可不等于跨群业务批准；原迁移设计缺失说明、窗口撤销及真实平台未验收项保留。 |
| [F_21](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_cross-group-search.md) | HostGroupChatPort、ConversationSearch 与分享服务共同承担跨群搜索、游标和授权过滤。 | 命中摘要、读取正文和分享投递有不同权限边界；不能以搜索结果存在代替批准。 |
| [F_23](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_23_group-reply-mode.md) | 员工配置、群协作提示与群入站路径共同维护群回复与参与行为。 | 业务回复策略、Core 群参与判断及平台入站接线分别核对，不能用某一层结果替代真实渠道验收。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

ConversationArchive/ConversationSearch 保存并搜索已观测群事实，HostGroupChatPort 按可信 Agent 与平台范围提供结果。GroupSharingService 和 GroupShareRepository 将来源群、数据类型、请求及窗口状态绑定到审批和可释放内容；GuardedGroupChatPort/CLI 分享预检在真正读取前核对授权。群回复策略与协作名册只决定如何参与，不扩大资料范围，也不把 Bot 转述的人类身份当作审批依据。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 群公开事实和私有会话历史分开，避免用可检索性推导无限读取权限。
2. 摘要搜索与正文释放分层，增加审批往返但防止读取后再征求同意。
3. 复用原 Bash 的业务审批需核验确切命令与来源，不能把整个 shell 会话视为已批准。

### 4.3 正常链路与完成条件

1. 归档已接收或已确认送达的群消息，保留平台、应用、群和来源身份。
2. 按 Agent 当前群访问关系搜索，结果区分摘要、完整性和可读取正文。
3. 跨群来源内容先形成批准请求，收到可信决定后仍核对当前窗口和来源范围。
4. 在受控工具或原 Bash 路径释放允许内容；窗口切换、撤销、过期及失败应阻断后续复用。

```mermaid
flowchart LR
  Q[可信查询与来源范围] --> S[群事实检索]
  S --> G[正文或文件释放前预检]
  G --> A{当前来源批准有效?}
  A -->|是| R[核对窗口与确切工具调用后读取]
  A -->|否| W[形成专用业务分享等待或拒绝]
  W --> V[可信决定及当前范围复核]
  V --> G
```

## 5. 详细设计

### 5.1 数据、身份与状态权威

群事实、搜索快照、游标、来源授权、批准记录和窗口 generation 分别定义读取视图与有效期。平台群 ID、内部群 ID 和用户应用身份不得混用；批准仅覆盖精确来源及内容类型。

### 5.2 错误、失败与副作用

未知成员关系、错误平台、命令不匹配、批准过期或窗口授权撤销时失败关闭。搜索空、扫描不完整和后端不可用分别展示；拒绝单个来源不自动抹去所有历史或放行其他来源。

飞书核验不确定时按本次读取失败处理：成员 unknown 不授权且不落库为 left；消息整批或逐条 unknown 的返回视图清空正文与附件并标记 unavailable，原归档不变。当前群读取、跨群搜索与分享来源检查须共同消费这一成员核验结果；排队触发消息不可读时不得进入 core。后续明确的平台结果可重新放行，拒绝本次读取不等于擦除历史或撤回已开始的模型调用。钉钉与 WeLink 保持各自原接线，本批不以飞书语义覆盖其他平台。具体当前契约见[群公共记录 S §1.1](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_01_group-public-records.md)，故障执行证据见B（原入口待配套交付）。

钉钉成员证据另由当前员工、精确连接 app 的 OAuth 群机器人名单提供，不能以历史回调 active 或轮询曾成功代替端口本次核验。明确匹配才放行；无 OAuth、provider 缺能力、超时或不完整缺席为 unknown，拒绝本次读取并保留历史事实。只有名单自身具有完整性证据时，缺席才是可持久化的 left；迟到结果还须核对当前绑定和关系。该严格策略意味着未授权的钉钉群任务无法进入 Core，不能静默回退默认应用或共享登录态。

钉钉消息刷新与飞书查询分流；成员授权成功不等于已核实平台消息最新状态，存档仍只代表已观测历史，不保证实时发现编辑、撤回。轮询复用同一名单判定，未知员工的边界与积压进度保持，其他已确认员工可以继续推进。WeLink 保持独立策略。此段细化前段“钉钉保持原接线”的历史适用范围；当前契约见[钉钉 S](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_06_employee-dingtalk-cli.md)，故障与实际回归证据见钉钉 B（原入口待配套交付）。

### 5.3 并发、顺序与提交边界

审批决定、当前窗口、私有缓存复用与实际读取之间必须重核关联，不能把缓存命中当作授权。数据库记录不与外部平台读取构成一个事务，消费崩溃间隙和迟到回复须保留明确边界。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/conversation_archive.py](../../../../../jiuwenswarm/server/jiuwenmate/conversation_archive.py) | ArchivePage、ConversationArchive、message_reference、time_micros | F_11 |
| [jiuwenswarm/server/jiuwenmate/channel_records.py](../../../../../jiuwenswarm/server/jiuwenmate/channel_records.py) | trace_rows、present_sender、ChannelRecords | F_11 |
| [jiuwenswarm/server/jiuwenmate/ports/group_chat.py](../../../../../jiuwenswarm/server/jiuwenmate/ports/group_chat.py) | unavailable_membership、HostGroupChatPort | F_11, F_21 |
| [jiuwenswarm/server/jiuwenmate/group_sharing_service.py](../../../../../jiuwenswarm/server/jiuwenmate/group_sharing_service.py) | GroupSharingService、GuardedGroupChatPort | F_21_03, F_21 |
| [jiuwenswarm/server/jiuwenmate/group_share_repository.py](../../../../../jiuwenswarm/server/jiuwenmate/group_share_repository.py) | GroupShareRepository | F_21_03 |
| [jiuwenswarm/server/jiuwenmate/cli_group_sharing.py](../../../../../jiuwenswarm/server/jiuwenmate/cli_group_sharing.py) | preview_directory、verified_cli_rows、verify_cli_snapshot、CliGroupSharing | F_21_03 |
| [jiuwenswarm/server/jiuwenmate/conversation_search.py](../../../../../jiuwenswarm/server/jiuwenmate/conversation_search.py) | GroupSearchSnapshot、GroupSearchPage、ConversationSearch | F_21 |
| [jiuwenswarm/server/jiuwenmate/models.py](../../../../../jiuwenswarm/server/jiuwenmate/models.py) | CapabilitySelection、ColleagueSettings、ConnectionRecord | F_23 |
| [jiuwenswarm/server/jiuwenmate/group_collaboration.py](../../../../../jiuwenswarm/server/jiuwenmate/group_collaboration.py) | is_pure_greeting、greeting_respondent、build_group_execution_guidance、build_group_collaboration_guidance | F_23 |
| [jiuwenswarm/server/jiuwenmate/feishu_group_fanout.py](../../../../../jiuwenswarm/server/jiuwenmate/feishu_group_fanout.py) | FeishuInboundEvent、FeishuBinding、InboundDisposition、configured_feishu_bindings | F_23 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

补充历史证据：[F_27 的 §21–22、§27](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_27_employee-dingtalk-cli.md) 保留普通群响应、上下文兼容和共享读取回归；只引用相关章节，F_27 的主要归属与附件仍在钉钉 CLI 专题。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_11 | [F_11 JiuwenMate 群公共记录与搜索：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_11_group-public-records.md) | [test_group_chat_port.py](../../../../../tests/unit_tests/server/jiuwenmate/test_group_chat_port.py) |
| F_21_03 | [F_21_03 JiuwenMate 跨群分享审批：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_03_group-sharing-approval.md) | [test_group_sharing_service.py](../../../../../tests/unit_tests/server/jiuwenmate/test_group_sharing_service.py)、[test_sharing_cache_revocation.py](../../../../../tests/unit_tests/server/jiuwenmate/test_sharing_cache_revocation.py) |
| F_21 | [F_21 JiuwenMate 跨群搜索：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_cross-group-search.md) | [test_cross_group_search.py](../../../../../tests/unit_tests/server/jiuwenmate/test_cross_group_search.py) |
| F_23 | [F_23 JiuwenMate 员工群聊回复模式：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_23_group-reply-mode.md) | [test_group_collaboration.py](../../../../../tests/unit_tests/server/jiuwenmate/test_group_collaboration.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate IM 接入与候选结果投递](../D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md)、[JiuwenMate 员工权限模式与工具审批](../D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md)、[Persistent Agent 群历史检索与分享确认](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-group-search-and-share/design.md)、[Persistent Agent 群消息参与判断](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-group-participation/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留现有来源批准和原生分享等待契约，不把 full_access、群内普通工具同意或公开接力提升为数据源批准。缺失原迁移设计继续保留路径与待核实说明。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 归档、搜索与批准 | 用真实本地数据库保存多平台群事实，搜索后批准精确来源并读取。 | 命中范围、完整性、平台与批准主体可核对，未批准前没有正文泄漏。 |
| 缓存与窗口失效 | 同一查询命中缓存后切换窗口、撤销批准或替换来源群。 | 旧缓存不能绕过新窗口和当前来源授权；拒绝只影响匹配范围。 |
| 真实工具与身份 | 交错受控工具、原 Bash、普通工具许可与跨应用审批消息。 | 只有匹配命令和可信来源可恢复，平台/应用身份不被合并，协作策略不扩大读取权限。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

真实群目录、CLI 返回结构、平台用户授权与投递仍须部署验收；历史缺失资料不能由相似文档冒充。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-11、JM-21、JM-23 及 [F_11_group-public-records](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_11_group-public-records.md)、[F_21_03_group-sharing-approval](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_03_group-sharing-approval.md)、[F_21_cross-group-search](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_cross-group-search.md)、[F_23_group-reply-mode](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_23_group-reply-mode.md)，仅校准已有专题的管理阶段。归档、跨群检索、来源批准与回复策略已有实施和本地证据；F_21 的批量关键词验证、F_21_03 的真实平台审批与窗口失效、F_23 的渠道及浏览器验收未全部关闭，整体交付仍未确认。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：群归档、搜索游标、协作策略、来源分享服务与窗口失效处理均有实现，并由群端口和管理器消费。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_11_group-public-records | [F_11_group-public-records.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_11_group-public-records.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_11 JiuwenMate 群公共记录与搜索：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_11_group-public-records.md) |
| F_21_03_group-sharing-approval | [F_21_03_group-sharing-approval.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_03_group-sharing-approval.md#2-%E8%83%8C%E6%99%AF%E4%B8%8E%E7%9B%AE%E6%A0%87) | [F_21_03 JiuwenMate 跨群分享审批：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_03_group-sharing-approval.md) |
| F_21_cross-group-search | [F_21_cross-group-search.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_cross-group-search.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_21 JiuwenMate 跨群搜索：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_cross-group-search.md) |
| F_23_group-reply-mode | [F_23_group-reply-mode.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_23_group-reply-mode.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_23 JiuwenMate 员工群聊回复模式：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_23_group-reply-mode.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


## 补整理时的来源核对

下列原入口涉及后续类型或配套专题，当前保留原定位及边界，交付后补可用链接。

- `../../../specs/S_20261030_jiuwenmate-group-public-records.md#11-现行实现安全要求与未闭合差异`
- `../../../bugfix/B_20261123_1746_jiuwenmate-feishu-group-verification.md`
- `../../../bugfix/B_20261123_1913_jiuwenmate-dingtalk-group-verification.md`


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_11_02_group-directory-attachment.md · 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_11_02_group-directory-attachment.md#%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_11_group-public-records.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_11_group-public-records.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_21_03_group-sharing-approval.md · 2. 背景与目标](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_21_03_group-sharing-approval.md#2-%E8%83%8C%E6%99%AF%E4%B8%8E%E7%9B%AE%E6%A0%87)。
- [F_21_cross-group-search.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_21_cross-group-search.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_23_group-reply-mode.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_23_group-reply-mode.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
