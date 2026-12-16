---
id: D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
type: D
slug: jiuwenmate-im-ingress-and-result-delivery
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate IM 接入与候选结果投递
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含飞书/钉钉入站绑定、群分发、候选保存、文件核验、投递任务及回执；不定义群来源批准或普通工具权限。
domain: core
modules:
- jiuwenmate
- agent-server
module_note: "以首项 jiuwenmate 作为设计及目录命名归属，负责 IM 请求受理、群分发、候选保存和结果投递；agent-server 协作承担 AgentWebSocketServer._handle_welink_inbound 的事件解析、绑定账号及助手身份核对、交给 JiuwenMate fanout 的入站转交和 disposition 响应编码发送。两模块没有共同职责父链，不将 JiuwenMate 改为 AgentServer 子模块。调整前 modules=[jiuwenmate]，原路径及稳定标识不变，既有历史模块引用和验证记录保留。"
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenmate
related:
- D-20261123-1247-jiuwenmate-welink-office
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- D-20261106-1713-jiuwenmate-group-records-search-and-sharing
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-im-ingress-delivery
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261123-1247-jiuwenmate-welink-office
  - D-20261106-1713-jiuwenmate-request-dispatch-and-control
  - D-20261106-1713-jiuwenmate-group-records-search-and-sharing
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - agent-core/D-20261106-1713-persistent-agent-output-and-file-handoff
  - agent-core/D-20261106-1713-persistent-agent-group-participation
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
source_path_date: null
source_path_date_note: 原设计输入 F_08_feishu-group-fanout、F_09_web-and-feishu-result-delivery、F_21_02_dingtalk-direct-message 未提供唯一原日期。
related_pending:
- agent-core/D-20261106-1713-persistent-agent-output-and-file-handoff
- agent-core/D-20261106-1713-persistent-agent-group-participation
related_note: 这些专题原稿的身份已核实，待配套专题落地后补正式 related；本次仅保留可独立核验的当前关联。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
---

# JiuwenMate IM 接入与候选结果投递

## 1. 设计定位与阅读说明

把可信 IM 入站消息交给对应员工和 Session，并把 Core 候选按授权路由送达，保持接收、业务完成与平台送达的区别。

本专题以独立目标、职责和验收边界组织 3 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

<a id="current-welink-scope"></a>

现行范围补注：本文早期 scope、三份 F 和附件保留飞书/钉钉阶段的历史范围；当前代码已接入 WeLink，入站及候选投递边界见 [§5.6](#welink-ingress-and-delivery)。新增说明不改变既有 F 归属，也不把历史验证外推为 WeLink 真实平台验收；绑定身份与办公连接设置由[员工配置发布与连接身份 D](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md#welink-binding-and-office-settings)维护。

## 2. 背景、目标与范围

### 2.1 背景与问题

平台回调可能重送，候选可能重交，外部发送也可能超时后才有回执。入站身份和结果路由贯穿同一消息链，但接收、保存、授权与送达须分别确认，不能重跑任务来补偿发送失败。

### 2.2 范围与非目标

包含飞书/钉钉入站绑定、群分发、候选保存、文件核验、投递任务及回执；不定义群来源批准或普通工具权限。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 现行契约：[S_03_im-direct-message-and-delivery](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_03_im-direct-message-and-delivery.md)；正文不复制第二套字段定义。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_08](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_08_feishu-group-fanout.md) | PersistentGroupFanout 处理已配置绑定的群入站及后续宿主交接，AgentManager 负责执行调度接线。 | 真实飞书身份、应用权限和消息投递需平台验收；组件接线不等于真实渠道闭环。 |
| [F_09](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_09_web-and-feishu-result-delivery.md) | ResultDeliveryService 处理候选观察、投递与回执；WorkspaceOutputFiles 负责输出文件核验。 | 宿主候选、平台回执及用户实际可见结果分开判断；保留原执行计划缺失说明。 |
| [F_21_02](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_02_dingtalk-direct-message.md) | DingTalkInboundHandler 与 AgentManager 提供钉钉消息的宿主接线；当前代码还包含后续群聊处理。 | 保留原私聊阶段边界及后续群聊演进，不能把早期私聊范围表当作当前全部支持范围。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

平台回调先形成可信入站事件并核对当前绑定，再由宿主受理和调度；群分发使用当前可用员工与来源。ResultDeliveryService 观察已保存候选和结局，按路由、内容/来源授权及文件事实形成投递任务。发送检查、平台响应及后续回执分别更新状态，不能从 Core completed 或文件存在直接推断用户已经收到。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 候选和投递分离能重试渠道失败，但增加中间状态与去重要求。
2. 复用平台绑定和宿主路由，不允许模型选择其他应用身份或用户目的地。
3. 真实文件核验与来源检查提高完整性，但已存在文件不意味着平台附件仍可访问。

### 4.3 正常链路与完成条件

1. 验证平台和绑定来源，将消息规范化成可信 Request 输入并按既有规则去重。
2. 群消息分配到当前员工与 Session，普通任务仍经正式调度和 Core 参与判断。
3. 保存候选与引用，核对允许发送、共享来源和文件，再执行对应平台投递。
4. 处理响应、回执和归档对账；重交沿用稳定业务输出身份，不重复生成结果。

## 5. 详细设计

### 5.1 数据、身份与状态权威

入站消息标识、应用/连接身份、Request 路由快照、output_id、delivery job 与平台回执拥有不同去重范围。群聊/私聊路由和应用内身份必须保留，不能因同名用户或消息正文而合并。

### 5.2 错误、失败与副作用

未知绑定、错误平台、授权不明或来源检查失败时不投递。平台失败、回执未知和部分分片到达需要保留实际状态；不能把重试成功覆盖前次实际事实。普通业务文本不能误识别成审批控制消息。

### 5.3 并发、顺序与提交边界

入站去重、候选保存、任务派发和平台发送不是一个事务。重启或超时重交应按输出及投递身份对账，防止回读归档重复和迟到回执覆盖新状态；路由变化仍按已保存请求事实判断。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/feishu_group_fanout.py](../../../../../jiuwenswarm/server/jiuwenmate/feishu_group_fanout.py) | FeishuInboundEvent、FeishuBinding、InboundDisposition、configured_feishu_bindings | F_08 |
| [jiuwenswarm/server/jiuwenmate/agent_manager.py](../../../../../jiuwenswarm/server/jiuwenmate/agent_manager.py) | ReplyDraft、reply_draft、RequestView、AgentManager | F_08, F_21_02 |
| [jiuwenswarm/server/jiuwenmate/delivery_service.py](../../../../../jiuwenswarm/server/jiuwenmate/delivery_service.py) | ResultDeliveryService | F_09 |
| [jiuwenswarm/server/jiuwenmate/output_files.py](../../../../../jiuwenswarm/server/jiuwenmate/output_files.py) | approved_import_path、shared_output_file_name、workspace_output_key、WorkspaceOutputFiles | F_09 |
| [jiuwenswarm/server/jiuwenmate/dingtalk_inbound.py](../../../../../jiuwenswarm/server/jiuwenmate/dingtalk_inbound.py) | DingTalkInboundEvent、DingTalkBinding、configured_dingtalk_bindings、DingTalkInboundHandler | F_21_02 |

### 5.5 附件与原决定的适用范围

- F_21_02 附件保存钉钉私聊接入阶段；当前 dingtalk_inbound 已含后续群聊分支，不能由初版范围表推断现代码只接私聊。
- 来源分享的批准与可释放内容由群协作专题维护；此处只消费批准结果并维护投递状态。

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

补充历史证据：[F_27 的 §23](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_27_employee-dingtalk-cli.md) 保留机器人发送回执和群回读重复归档修复；来源与记录留在原 F，此处只引用其投递验证边界。

<a id="welink-ingress-and-delivery"></a>

### 5.6 WeLink 入站与候选投递的现行边界

本节依据当前宿主代码补齐 WeLink 范围。前文、附件及第 10 节的原阶段判断保留其历史含义；本次没有新增实施记录、审批或平台验收结果。

**接入与身份核对。** AgentWebSocketServer 的 WeLink 入站处理先将事件解析为 WelinkInboundEvent，再核对 expected_agent_id、读取账号 account 与 assistant_credential_id；PersistentGroupFanout 转交 accept_welink_message 后仍复核绑定、持久化连接归属及发布快照。缺失必要字段、错误助手身份或不匹配的连接拒绝受理；禁用员工返回 HANDLED；执行链临时异常返回 RETRYABLE。传输响应 ok=True 只表示返回了 disposition，不代表请求执行完成或平台已送达。具体身份和配置选择规则见[连接身份 D §5.6](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md#welink-binding-and-office-settings)。

**私聊与群聊分别受理。** p2p 使用 ConversationRef.im_direct("welink", chat_id)，助手来源消息不触发私聊请求；群聊使用平台群记录和 ConversationRef.group，先共享归档、核对当前消息及员工可读边界，再逐员工决定是否受理。冲突归档返回 HANDLED；已撤回、不可用或早于可读边界的消息不调度。首次观测携带 visible_from 时可以覆盖首批回读区间，不改写已有消息的原发送时间。mentioned 是入口传来的已识别标志：被提及时按目标员工补 mention_ids；未被提及的助手消息仅归档，人类消息仅在 group_reply_mode=adaptive 时继续受理。HANDLED 也包含无需调度的情况，不能解释成每条群消息都已执行。

受理使用当前快照、`welink:message:<message_id>` 来源和原 chat_id 路由；RequestRouteSnapshot.app_id 保存助手凭据 ID，而非读取账号。私聊初始 scope 为 chat、workspace_read、workspace_knowledge_read，群聊为 chat、workspace_read；后续能力仍受既有权限和来源批准约束，不能从渠道已绑定推导办公写操作权限。下载媒体仅从允许的 WeLink 缓存 incoming 路径复制到员工工作区 `incoming/<message-id>/`，正文改为相对路径；放置失败退回原文本，不因此推断文件已进入工作区。

**候选保存与平台送达。** WeLink 复用 ResultDeliveryService 的候选、文件核验、分享检查和投递任务机制。发送前保存 WeLink 投递任务；超时或异常可能发生在平台副作用之后，按 unknown 保存，不能直接认定失败或已送达。回执必须匹配 delivery_id、stage=send；只有 outcome=delivered 且 external_message_id 为非空字符串才认定送达。unknown 记录不重新进入普通发送认领，而由 reconcile_welink_deliveries 读取持久化任务，以 operation=reconcile 向网关查询历史证据；未取得明确 delivered/failed 结果时保持 unknown，不能把对账请求当成再次发送。群内交接与普通发送分开：WeLink 在对账后的交接流程中重查分享许可、校验 handoff 目标，再调用交接处理器；分享校验未通过、目标校验不确定或处理抛错时保留待处理状态。handoff_target_valid 明确为 False 时记录目标不可用并标记 handoff_done，避免把失效目标无限重试；为 True 时在交接处理器返回后标记完成。此处说明宿主的对账边界，不承诺外部平台恰好一次发送，也不把邮箱办公操作当作候选投递。

| 代码与既有验证入口 | 本次核对范围 |
| --- | --- |
| [agent_ws_server.py](../../../../../jiuwenswarm/server/agent_ws_server.py)、[feishu_group_fanout.py](../../../../../jiuwenswarm/server/jiuwenmate/feishu_group_fanout.py)、[welink_inbound.py](../../../../../jiuwenswarm/server/jiuwenmate/welink_inbound.py) | 入站 disposition、共享归档、逐员工受理、私聊及媒体路径 |
| [delivery_service.py](../../../../../jiuwenswarm/server/jiuwenmate/delivery_service.py)、[execution_repository.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_repository.py) | 任务保存、回执分类、unknown 隔离、WeLink 对账与交接完成状态 |
| [test_welink_multi_inbound.py](../../../../../tests/unit_tests/server/jiuwenmate/test_welink_multi_inbound.py)、[test_welink_media.py](../../../../../tests/unit_tests/server/jiuwenmate/test_welink_media.py) | 已有多员工、私聊、回读、助手身份及媒体断言；这里只列测试入口，本次未运行 |

WeLink 办公操作的工具注入、邮件/日历/会议参数、写回执与重试由[《JiuwenMate WeLink 邮件、日历与会议》](../D_20261123_1247_jiuwenmate-welink-office/design.md)统一说明。本文继续维护入站及候选投递，办公回执不使用 IM delivered 或 reconcile 状态。本链接不改变历史 F 归属或已有验证记录。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_08 | [F_08 JiuwenMate 飞书接入与群内分发：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_08_feishu-group-fanout.md) | [test_feishu_group_production_wiring.py](../../../../../tests/unit_tests/server/jiuwenmate/test_feishu_group_production_wiring.py) |
| F_09 | [F_09 JiuwenMate Web 与飞书结果投递：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_09_web-and-feishu-result-delivery.md) | [test_delivery_sharing_redaction.py](../../../../../tests/unit_tests/server/jiuwenmate/test_delivery_sharing_redaction.py)、[test_output_files.py](../../../../../tests/unit_tests/server/jiuwenmate/test_output_files.py) |
| F_21_02 | [F_21_02 JiuwenMate 钉钉 JiuwenMate 单聊接入：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_02_dingtalk-direct-message.md) | [test_dingtalk_production_wiring.py](../../../../../tests/unit_tests/server/jiuwenmate/test_dingtalk_production_wiring.py)、[test_dingtalk_group_runtime.py](../../../../../tests/unit_tests/server/jiuwenmate/test_dingtalk_group_runtime.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 请求受理、会话调度与执行控制](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md)、[JiuwenMate 群协作、历史检索与来源分享](../D_20261106_1713_jiuwenmate-group-collaboration/design.md)、[JiuwenMate 员工权限模式与工具审批](../D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md)、Persistent Agent 结果与文件交接（原入口待配套交付）、Persistent Agent 群消息参与判断（原入口待配套交付）。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留原私聊阶段与后续群聊扩展记录；当前代码支持范围不由早期私聊标题限制。现有平台依赖、权限、真实应用与连接版本必须在部署验收中核对。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 正常入站到送达 | 使用可信平台替身与真实宿主数据库跑通入站、候选、任务和回执，再进行真实平台验收。 | 各确认点可分别观察，应用/员工/群或私聊路由保持一致。 |
| 失败与重交 | 注入发送失败、回执迟到、同一候选重交及群回读。 | 不重新生成业务结果，不重复归档或以未知回执宣称送达。 |
| 授权与错误路由 | 改变绑定、应用身份、来源批准和文件事实。 | 错误或未知授权不释放内容，不能用普通工具许可代替分享批准。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

组件接线、Mock 回执及前端展示不能替代真实飞书/钉钉应用、附件和重启场景验收。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-08、JM-09、JM-21_02 及 [F_08_feishu-group-fanout](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_08_feishu-group-fanout.md)、[F_09_web-and-feishu-result-delivery](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_09_web-and-feishu-result-delivery.md)、[F_21_02_dingtalk-direct-message](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_02_dingtalk-direct-message.md)，仅校准已有专题的管理阶段。入站、候选投递、文件核验与回执已有本地及部分真实操作证据；飞书完整投递、钉钉群回调及绑定联合验收仍未关闭。F_27 的真实授权或只读群历史验收不能替代本专题入站到送达的整体确认。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：飞书/钉钉入站、群分发、候选观察、文件核验、投递及回执服务均有实现，并接入宿主运行链路。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_08_feishu-group-fanout | [F_08_feishu-group-fanout.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_08_feishu-group-fanout.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_08 JiuwenMate 飞书接入与群内分发：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_08_feishu-group-fanout.md) |
| F_09_web-and-feishu-result-delivery | [F_09_web-and-feishu-result-delivery.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_09_web-and-feishu-result-delivery.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_09 JiuwenMate Web 与飞书结果投递：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_09_web-and-feishu-result-delivery.md) |
| F_21_02_dingtalk-direct-message | [F_21_02_dingtalk-direct-message.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_02_dingtalk-direct-message.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_21_02 JiuwenMate 钉钉 JiuwenMate 单聊接入：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_21_02_dingtalk-direct-message.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


## 补整理时的来源核对

下列原入口涉及后续类型或配套专题，当前保留原定位及边界，交付后补可用链接。

- `../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-result-handoff/design.md`
- `../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-group-participation/design.md`


<a id="source-scope-jiuwenmate-f-21-02-dingtalk-direct-message-design"></a>

### 历史原稿适用范围补充

> 2026-11-06 适用范围核对：初版范围表只描述私聊阶段；当前入站已有后续群聊分支。结合原 F 当前代码核对、F_27 后续修订及所属 D 阅读，不将早期“不包含群聊”当成当前全部能力。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_08_feishu-group-fanout.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_08_feishu-group-fanout.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_09_web-and-feishu-result-delivery.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_09_web-and-feishu-result-delivery.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_21_02_dingtalk-direct-message.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_21_02_dingtalk-direct-message.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
