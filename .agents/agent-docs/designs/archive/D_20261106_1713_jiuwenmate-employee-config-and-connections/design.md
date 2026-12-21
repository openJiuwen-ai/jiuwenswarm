---
id: D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
type: D
slug: jiuwenmate-colleague-configuration-and-connections
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 员工配置发布与连接身份
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含员工定义、配置保存与发布、连接聚合和 Web 管理入口；不定义执行调度、用户 OAuth 或来源分享批准。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261123-1247-jiuwenmate-welink-office
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-employee-config-and-connections
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261123-1247-jiuwenmate-welink-office
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  - D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
source_path_date: null
source_path_date_note: 原设计输入 F_02_02_colleague-connections、F_02_colleague-management、F_10_web-colleague-management 未提供唯一原日期。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
---

# JiuwenMate 员工配置发布与连接身份

## 1. 设计定位与阅读说明

把员工设置、不可变发布版本和渠道连接身份分开维护，使管理页修改不会静默改变已受理请求的运行配置。

本专题以独立目标、职责和验收边界组织 3 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

<a id="current-welink-scope"></a>

现行范围补注：前文及附件保留员工发布和历史三渠道聚合的原始记录；WeLink 当前绑定与办公连接设置见 [§5.6](#welink-binding-and-office-settings)，入站及候选投递由[IM 接入 D](../D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md#welink-ingress-and-delivery)维护。本次不改变稳定 ID、生命周期或三份 F 的归属，也不把早期验证记录改写为 WeLink 验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

管理页可以修改员工草稿、发布配置并建立渠道连接。页面展示的同事与渠道运行 Agent 不是所有平台都一一对应，须沿现有持久化归属解释连接，并保证已受理请求继续引用原发布版本。

### 2.2 范围与非目标

包含员工定义、配置保存与发布、连接聚合和 Web 管理入口；不定义执行调度、用户 OAuth 或来源分享批准。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 现行契约：[S_04_colleague-connections](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_04_colleague-connections.md)、[S_03_model-refresh](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_03_model-refresh.md)；正文不复制第二套字段定义。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_02_02](../../../feature-impl/F_20261026_jiuwenmate-employee-config-and-connections_colleague-connections.md) | 连接记录、连接归属查询和员工发布处理均已存在，另有三渠道共用身份的专门回归入口。 | 原第 11 节 canonical Agent 草稿不能代替第 12 节及当前连接实现；不按历史草稿新建绑定表。 |
| [F_02](../../../feature-impl/F_20261013_jiuwenmate-employee-config-and-connections_colleague-management.md) | PersistentAgentService、PersistentAgentRepository 与 ColleagueSettings 维护员工设置和发布配置。 | 保存设置、发布版本及任务执行完成是不同状态；真实用户入口验收仍看原记录。 |
| [F_10](../../../feature-impl/F_20261014_jiuwenmate-employee-config-and-connections_web-colleague-management.md) | JiuwenMateWebAdapter.handle 和员工服务提供 Web 管理 RPC 与配置操作。 | 管理 API 存在不证明原计划中所有浏览器交互已验收，也不复用静态 UI 设计作为真实后端完成证据。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

PersistentAgentService 通过仓库维护员工定义、设置和连接，发布时由现有 Spec 装配形成配置快照与指纹。Request 固定其受理时的 config_version；管理页读写草稿、启停、发布和连接展示不能代替任务完成事实。连接必须沿当前 repository/service 的归属处理，不按照 F_02_02 第 11 节已被后续实现取代的 canonical 草稿新建另一套绑定表。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 草稿与发布快照分离便于审计和重复执行，但 UI 必须明确保存不等于发布。
2. 同一业务身份的连接聚合复用现有仓库，避免把历史中间方案的绑定表变成新权威。
3. 管理 API 复用服务契约而不把页面状态当成数据库事实，需处理慢响应和并发编辑。

### 4.3 正常链路与完成条件

1. 管理端在可信 namespace 下读取或修改员工设置，设置保存和运行发布分开。
2. 发布时校验能力与资源，形成可重载的 Spec 快照和配置指纹。
3. 连接操作校验平台、当前归属和已发布员工关系，展示同一业务员工的当前连接。
4. 新请求冻结配置版本；已受理请求继续原快照，管理端显示未发布变化及实际状态。

## 5. 详细设计

### 5.1 数据、身份与状态权威

ColleagueDefinition、ColleagueSettings、ConnectionRecord 与配置版本分别承担员工身份、可编辑设置、平台连接和运行快照。namespace、agent_id、config_version 与 Spec 指纹不能由客户端任意替换；认证凭据不进入普通配置展示。

### 5.2 错误、失败与副作用

未知资源、非法配置、错误连接归属或发布失败应拒绝生效，不能半发布后继续接受新配置请求。删除员工要沿既有结束/清理流程处理；未退出执行和未完成工作不能被页面删除状态掩盖。

### 5.3 并发、顺序与提交边界

连接变更、发布和请求受理有各自的数据库或服务边界，不承诺一个全局事务。请求已经固定的快照不被稍后发布覆盖；重复连接请求以当前持久化归属重新核对。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/repository.py](../../../../../jiuwenswarm/server/jiuwenmate/repository.py) | PersistentAgentRepository、TemplateStore | F_02_02, F_02 |
| [jiuwenswarm/server/jiuwenmate/service.py](../../../../../jiuwenswarm/server/jiuwenmate/service.py) | PersistentAgentService | F_02_02, F_02, F_10 |
| [jiuwenswarm/server/jiuwenmate/models.py](../../../../../jiuwenswarm/server/jiuwenmate/models.py) | CapabilitySelection、ColleagueSettings、ConnectionRecord | F_02_02, F_02 |
| [jiuwenswarm/server/jiuwenmate/web_adapter.py](../../../../../jiuwenswarm/server/jiuwenmate/web_adapter.py) | configured_model_catalog、StreamPublisher、JiuwenMateWebAdapter | F_10 |
| [jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/pages/ColleagueProfilePage.tsx](../../../../../jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/pages/ColleagueProfilePage.tsx) | ColleagueProfilePage：设置、资源和连接管理页面 | F_10 |

### 5.5 附件与原决定的适用范围

> **历史适用范围说明：** 下条原句中“钉钉连接仍可建立专属运行 Agent”保留的是旧记录语境，不再作为新绑定的现行规则。当前新式飞书、钉钉绑定返回配置 canonical Agent；历史独立运行 Agent 保留兼容。当前约束查阅[连接 S 的不变量](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_04_colleague-connections.md#3-不变量)，WeLink 的实际身份及连接设置另见[§5.6](#welink-binding-and-office-settings)。不以本注重写 F_02_02 原文、改变其归属或补认历史验收。

- F_02_02 的 canonical Agent 第 11 节是历史草稿；当前三渠道归属按原 F 第 12 节和 S_04 核对。Web 配置员工与飞书连接复用 agent_id，钉钉连接仍可建立专属运行 Agent，不能把“同一同事”解释成所有连接始终使用同一个运行 Agent。
- F_10 承担员工管理页面与配置服务交互；Web 私聊消息和历史交互归私聊专题，不在此维护第二套会话状态。

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

<a id="welink-binding-and-office-settings"></a>

### 5.6 WeLink 绑定身份与办公连接设置的现行边界

本节补充已接入的管理与身份链路；历史三渠道表述及 F_02_02 的演进记录保留，不据此推断 WeLink 必须另建员工或所有历史连接都共用一个运行 Agent。

**读取账号、助手与员工身份。** configured_welink_reader 要求 cli_authorized、account 和 reader_credential_dir；它表示 CLI 读取账号。configured_welink_bindings 还要求渠道未显式禁用，单项 enabled、persistent_agent_id、assistant_credential_id、assistant_secret 和 credential_dir 完整，并排除员工 ID 或助手凭据 ID 在绑定列表中重复的项。reader_credential_dir 与 credential_dir 分别承担读取账号和助手凭据角色，多绑定配置可使用不同目录；历史单凭据配置仍由 normalize_welink_section 兼容为读取目录，不能把两个目录物理不同写成所有历史配置的受理条件。办公 CLI 按 reader_credential_dir 取凭据，不能仅凭字段名或目录相同将账号与助手身份混为一体。configured_welink_binding 仅在恰有一个有效绑定时返回该项，多员工必须按 welink_binding_for_agent 选择，不任取首项。

config_id 表示管理页员工配置，agent_id 表示实际运行员工；welink_connection_key 将账号去空白并 casefold，可带配置 ID 后缀。PersistentAgentService.attach_connection 对已存在且键匹配的 WeLink 连接复用其运行 Agent，否则在未完成工作的重绑检查后返回当前配置 Agent。入站还复核 connection_of、连接键、config_id 及快照 agent_id，兼容有明确持久化归属的历史专用运行 Agent；不能只根据页面上的同事名称或 event.expected_agent_id 建立归属。账号比较按具体边界执行：连接键、办公账号采用 casefold，当前入站事件与绑定账号按去空白后的字符串精确核对。

**Web 办公连接的选择与持久化。** JiuwenMateWebAdapter._run 处理 jiuwenmate.welink_office.status/connect/disconnect，先验证 WEB_NAMESPACE 下的管理配置并读取其连接，再从当前有效 WeLink 绑定中匹配直接配置绑定或连接键一致的历史绑定；仅唯一匹配才提供 binding，否则按未绑定处理。管理页使用 config_id 定位，WelinkOfficeSettings 则按选定 binding.agent_id 在 manager.db_path 的 welink_office_settings 表中保存 account、email、enabled，不将连接状态写成新的员工发布版本。

status 在无绑定时返回 unavailable/WELINK_NOT_BOUND；有绑定但无启用记录或账号已变化时返回 not_connected，只有存储账号与当前绑定账号相符且 enabled 才返回 connected。该查询读取本地持久化设置，不重新执行 CLI auth_status；connected 不证明当前登录凭据仍有效。connect 先检查邮箱格式与长度，再使用 reader_credential_dir 的 CLI 登录态核对账号，检查 mail send、calendar list/create 命令能力并执行 mail autodiscover；这些步骤通过后才写入启用记录。登录、命令能力或邮箱发现失败时不写入新的启用记录，也不会自动清除此前已启用的记录；不能把一次重连失败等同于已断开。该流程校验配置及当前 CLI 能力，不是新增 OAuth 授权，也不证明真实邮件或日历写入已经验收。

disconnect 只将该运行员工的办公设置 enabled 置为 0，不删除邮箱记录、注销 CLI、解除 IM 助手绑定或撤销员工发布。办公连接是可撤销的独立设置：ConfiguredOfficeRuntime 每次执行前重读设置，通过设置检查后再复核当前绑定账号和 reader_credential_dir；绑定缺失或这些值变化时返回 WELINK_BINDING_CHANGED，避免继续使用旧账号。邮件与日历需要 connected；meeting.create 在当前代码中豁免邮箱连接，但仍复核绑定，因此不能声称断开邮箱会同时禁止全部 WeLink 办公能力。各办公操作的参数、副作用回执和重试规约不在本 D 扩展为完整设计；此处只明确设置与身份边界。

| 代码与既有验证入口 | 本次核对范围 |
| --- | --- |
| [welink_inbound.py](../../../../../jiuwenswarm/server/jiuwenmate/welink_inbound.py)、[service.py](../../../../../jiuwenswarm/server/jiuwenmate/service.py) | 读取账号、助手绑定、连接键、配置与运行身份复用 |
| [web_adapter.py](../../../../../jiuwenswarm/server/jiuwenmate/web_adapter.py)、[welink_office_settings.py](../../../../../jiuwenswarm/server/jiuwenmate/welink_office_settings.py) | 唯一绑定选择、状态查询、连接预检和断开持久化 |
| [welink_office_tool.py](../../../../../jiuwenswarm/server/jiuwenmate/welink_office_tool.py) | ConfiguredOfficeRuntime 的即时撤权检查及 meeting.create 例外 |
| [ColleagueProfilePage.tsx](../../../../../jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/pages/ColleagueProfilePage.tsx)、[jiuwenmateApi.ts](../../../../../jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/jiuwenmateApi.ts) | 员工页 WeLinkOfficeCard 与办公连接 RPC |
| [test_welink_office_settings.py](../../../../../tests/unit_tests/server/jiuwenmate/test_welink_office_settings.py)、[test_welink_multi_inbound.py](../../../../../tests/unit_tests/server/jiuwenmate/test_welink_multi_inbound.py)、[test_welink_office_tool.py](../../../../../tests/unit_tests/server/jiuwenmate/test_welink_office_tool.py) | 已有身份隔离、失败不启用、持久化断开及执行前复核断言；本次未运行，不新增验证结果 |

WeLink 办公操作的运行契约与持久化回执由[《JiuwenMate WeLink 邮件、日历与会议》](../D_20261123_1247_jiuwenmate-welink-office/design.md)统一说明。本文继续维护绑定及办公连接设置，不在此重复维护操作状态机。本链接不改变历史 F 归属或已有验证记录。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_02_02 | [F_02_02 JiuwenMate 同事配置与连接聚合：实施与决策记录](../../../feature-impl/F_20261026_jiuwenmate-employee-config-and-connections_colleague-connections.md) | [test_colleague_connections.py](../../../../../tests/unit_tests/server/jiuwenmate/test_colleague_connections.py)、[test_three_channel_shared_agent.py](../../../../../tests/unit_tests/server/jiuwenmate/test_three_channel_shared_agent.py) |
| F_02 | [F_02 JiuwenMate 同事定义与配置发布：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-employee-config-and-connections_colleague-management.md) | [test_core_contract.py](../../../../../tests/unit_tests/server/jiuwenmate/test_core_contract.py)、[test_web_adapter.py](../../../../../tests/unit_tests/server/jiuwenmate/test_web_adapter.py) |
| F_10 | [F_10 JiuwenMate Web 同事管理接入：实施与决策记录](../../../feature-impl/F_20261014_jiuwenmate-employee-config-and-connections_web-colleague-management.md) | [test_web_adapter.py](../../../../../tests/unit_tests/server/jiuwenmate/test_web_adapter.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate Core 宿主契约适配](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md)、[JiuwenMate 工作空间、资源与知识装配](../D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留已发布配置的读取与指纹检查、现有三渠道连接规则及稳定员工身份。旧草稿只保留设计依据，不恢复独立渠道复制员工的旧约束；不修改个人版管理路径。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 设置与发布 | 修改岗位或资源但暂不发布，再发布并受理新旧请求。 | 草稿和发布版本可区分；旧请求继续原快照，新请求使用实际发布版本。 |
| 连接归属 | 通过现有 Web RPC 建立、查询和移除不同平台连接，并重试同一操作。 | 归属由仓库确定，页面不制造额外员工或未持久化连接事实。 |
| 失败与删除 | 注入资源校验、发布保存和员工清理失败。 | 不暴露凭据、不产生可运行的半发布版本，未完成执行的处理可追溯。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

组件与 RPC 具备不代表所有管理页面、平台连接和部署数据迁移均已验收。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-02、JM-10 管理子范围 及 [F_02_02_colleague-connections](../../../feature-impl/F_20261026_jiuwenmate-employee-config-and-connections_colleague-connections.md)、[F_02_colleague-management](../../../feature-impl/F_20261013_jiuwenmate-employee-config-and-connections_colleague-management.md)、[F_10_web-colleague-management](../../../feature-impl/F_20261014_jiuwenmate-employee-config-and-connections_web-colleague-management.md)，仅校准已有专题的管理阶段。配置服务、发布及连接管理已有组件和部分真实页面证据；F_02_02 的三渠道身份与连接联合验收、F_10 的管理入口完整验收仍未关闭，局部页面验证不替代专题交付确认。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：员工定义、配置保存发布、连接记录与 Web 管理 RPC 均有实现，管理页面已有对应调用入口。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_02_02_colleague-connections | [F_02_02_colleague-connections.md](../../../feature-impl/F_20261026_jiuwenmate-employee-config-and-connections_colleague-connections.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_02_02 JiuwenMate 同事配置与连接聚合：实施与决策记录](../../../feature-impl/F_20261026_jiuwenmate-employee-config-and-connections_colleague-connections.md) |
| F_02_colleague-management | [F_02_colleague-management.md](../../../feature-impl/F_20261013_jiuwenmate-employee-config-and-connections_colleague-management.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_02 JiuwenMate 同事定义与配置发布：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-employee-config-and-connections_colleague-management.md) |
| F_10_web-colleague-management | [F_10_web-colleague-management.md](../../../feature-impl/F_20261014_jiuwenmate-employee-config-and-connections_web-colleague-management.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_10 JiuwenMate Web 同事管理接入：实施与决策记录](../../../feature-impl/F_20261014_jiuwenmate-employee-config-and-connections_web-colleague-management.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


<a id="source-scope-jiuwenmate-f-02-02-colleague-connections-design"></a>

### 历史原稿适用范围补充

> 2026-11-06 适用范围核对：附件第 11 节 canonical Agent 仍为历史草稿；现行三渠道身份按原 F 第 12 节及 S_04 解释，尤其钉钉专属运行 Agent 不能被改写为所有渠道始终复用一个 agent_id。归属边界见所属 D 第 5.5 节。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_02_02_colleague-connections.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_02_02_colleague-connections.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_02_colleague-management.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_02_colleague-management.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_10_web-colleague-management.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_10_web-colleague-management.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
