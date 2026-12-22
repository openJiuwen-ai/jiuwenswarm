---
id: D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
type: D
slug: jiuwenmate-employee-permissions-and-approvals
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 员工权限模式与工具审批
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含权限快照、EmployeePermissionRailFactory、审批持久化、Web/IM 回复、超时与重启处理；跨群业务分享批准由独立专题维护。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261123-1247-jiuwenmate-welink-office
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
- agent-core/D-20261106-1713-persistent-agent-group-history-and-sharing
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-permissions-and-approvals
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
related_history:
- date: '2026-11-28'
  action: merge-design-references
  previous:
  - D-20261123-1247-jiuwenmate-welink-office
  - D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
  - D-20261106-1713-jiuwenmate-request-dispatch-and-control
  - D-20261106-1713-jiuwenmate-request-recovery
  - agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
  - agent-core/D-20261106-1713-persistent-agent-group-history-and-sharing
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 用户授权合并 JiuwenMate D；当前关联指向承接设计，原关联完整保留。
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261123-1247-jiuwenmate-welink-office
  - D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
  - D-20261106-1713-jiuwenmate-request-dispatch-and-control
  - agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
  - agent-core/D-20261106-1713-persistent-agent-group-history-and-sharing
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
source_path_date: '2026-10-24'
source_path_date_note: 原设计输入摘自 F_26_employee-permission-profiles，来源记录日期一致。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
---

# JiuwenMate 员工权限模式与工具审批

## 1. 设计定位与阅读说明

把员工发布的工具权限模式应用到精确执行，并将可信人类决定恢复到原工具调用，而不混淆来源分享批准或接力主体。

本专题以独立目标、职责和验收边界组织 1 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

员工权限模式会随版本发布，而工具 ask 可能跨越消息、渠道和重启等待回复。审批需要固定原调用、可信人类来源及路由，避免一次同意放行其他调用或覆盖独立的来源分享批准。

### 2.2 范围与非目标

包含权限快照、EmployeePermissionRailFactory、审批持久化、Web/IM 回复、超时与重启处理；跨群业务分享批准由独立专题维护。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 确认与续做由 Core 交付精确调用恢复，员工模式、审批路由及审批状态由宿主负责。设计交接见[对应 Core D](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-execution-and-confirmation/design.md)。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_26](../../../feature-impl/F_20261024_jiuwenmate-permissions-and-approvals_employee-permission-profiles.md) | EmployeePermissionRailFactory、审批仓库和 IM 回复处理维护权限模式、审批决定与原请求交接。 | 工具许可、跨群分享批准及接力来源身份是不同边界；宿主决定不能提升 Core 原请求权限。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

员工配置的默认、智能审批或完全访问随发布版本固定到 Request/Spec，运行时工厂生成相应原生权限 Rail。ask 产生精确工具调用的原生等待，宿主审批仓库保存决定、主体与路由，IMPermissionReplies 等入口验证可信来源后交回 Core ConfirmReply。Agent 接力只采用宿主保存并核验的 permission_origin，找不到可信人类来源时按当前拒绝规则处理，不接受消息正文声称身份。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 复用原生权限判断与恢复，避免再造工具中断状态机；宿主必须维护可靠身份和路由。
2. 权限模式随发布固定，避免等待期间配置漂移，代价是新设置不会追溯修改旧请求。
3. 工具许可与来源分享分开，避免完全访问或一次普通同意释放跨群资料。

### 4.3 正常链路与完成条件

1. 发布权限配置，受理请求时冻结该员工版本和 Access，不从个人版全局设置临时覆盖。
2. 原生权限判定产生 allow/ask/deny；ask 保存精确调用和宿主审批路由。
3. 验证当前应用、原人类来源、审批标识及有效期，持久化一个可追溯决定。
4. 通过原 Request 的确认恢复入口继续或拒绝调用；重启恢复按已有状态重建，不自动扩大批准范围。

## 5. 详细设计

### 5.1 数据、身份与状态权威

权限配置快照、PermissionApproval、工具调用 ID、原请求路由与 permission_origin 属于不同事实。执行 agent_id 与接收审批的应用/员工主体可以不同，但必须由可信接力链证明，不能跨应用直接比较用户 ID。

### 5.2 错误、失败与副作用

错误或过期审批标识、无可信人类来源、身份不符、未受理或普通业务输入不得进入恢复队列。超时与拒绝保持其语义，不能把路由失败视为允许。来源业务分享仍需自己的批准，即使普通工具判断为 full_access。

### 5.3 并发、顺序与提交边界

重复、迟到和多渠道回复应按当前有效审批记录裁决，不能产生多次工具执行。审批决定持久化与 Core 实际恢复有边界；进程重启后重建等待与已决记录时仍核对原 Request 和当前路由。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/permission_runtime.py](../../../../../jiuwenswarm/server/jiuwenmate/permission_runtime.py) | EmployeePermissionRailFactory | F_26 |
| [jiuwenswarm/server/jiuwenmate/permission_approval_repository.py](../../../../../jiuwenswarm/server/jiuwenmate/permission_approval_repository.py) | PermissionApproval、PermissionApprovalRepository | F_26 |
| [jiuwenswarm/server/jiuwenmate/permission_replies.py](../../../../../jiuwenswarm/server/jiuwenmate/permission_replies.py) | approval_instructions、IMPermissionReplies | F_26 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

WeLink 本人邮件、日历与会议的工具身份门控和操作回执由[《JiuwenMate WeLink 邮件、日历与会议》](../D_20261123_1247_jiuwenmate-welink-office/design.md)统一说明。本文继续维护员工通用审批；工具指引要求明确意图，不等同于已有逐操作强制人工确认协议。本链接不改变历史 F 归属或已有验证记录。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_26 | [F_26 JiuwenMate 员工权限模式与审批闭环：实施与决策记录](../../../feature-impl/F_20261024_jiuwenmate-permissions-and-approvals_employee-permission-profiles.md) | [test_permission_approvals.py](../../../../../tests/unit_tests/server/jiuwenmate/test_permission_approvals.py)、[test_handoff_permission_origins.py](../../../../../tests/unit_tests/server/jiuwenmate/test_handoff_permission_origins.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 员工配置发布与连接身份](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md)、[JiuwenMate 请求受理、会话调度与执行控制](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md)、[JiuwenMate 遗留请求结清与恢复调度](../D_20261106_1713_jiuwenmate-request-recovery/design.md)、[Persistent Agent 执行入口与原生确认恢复](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-execution-and-confirmation/design.md)、[Persistent Agent 群历史检索与分享确认](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-group-search-and-share/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留现有权限字段、三模式和原生 ConfirmReply 语义，不修改个人版全局权限或服务进程 OS 权限。接力失败时当前不提供所有者 Web 私聊自动回退，不能因新设计正文而扩大恢复行为。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 三模式与精确恢复 | 发布不同权限模式，构造 allow/ask/deny 的实际工具调用并完成一次可信审批。 | 模式属于固定员工版本，只恢复原调用，拒绝不执行工具。 |
| 来源与跨应用身份 | 用可信接力、伪造正文、外部 Bot 和错误应用用户 ID 回复。 | 只有宿主可核验的人类来源能够裁决，不合并不同应用身份。 |
| 重复与重启 | 交错重复同意、超时、迟到决定和进程恢复。 | 最多消费当前有效决定，不重复执行，不以普通许可覆盖跨群业务批准。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

真实 IM 身份、消息投递、部署重启和外部工具副作用需独立验收；full_access 不是 OS 沙箱或来源授权。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-26 及 [F_26_employee-permission-profiles](../../../feature-impl/F_20261024_jiuwenmate-permissions-and-approvals_employee-permission-profiles.md)，仅校准已有专题的管理阶段。权限模式、精确调用审批与可信接力来源已有实现和组件证据；F_26 仍保留真实飞书/钉钉审批、当前等待记录及部署重启的验收缺口，尚无本专题整体交付确认。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：权限 Rail 工厂、审批持久化与 IM 回复处理均有实现；Web 审批和原调用恢复已接入管理器与执行驱动。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_26_employee-permission-profiles | [F_26_employee-permission-profiles.md](../../../feature-impl/F_20261024_jiuwenmate-permissions-and-approvals_employee-permission-profiles.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_26 JiuwenMate 员工权限模式与审批闭环：实施与决策记录](../../../feature-impl/F_20261024_jiuwenmate-permissions-and-approvals_employee-permission-profiles.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


## 补整理时的来源核对

<a id="source-scope-jiuwenmate-f-26-employee-permission-profiles-design"></a>

### 历史原稿适用范围补充

实现顺序和验收记录见 [JM-26 计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)。agent-core 的执行契约及 PA-09 进展见 `F_24`（历史实施标识），执行与审批的交接见[本设计主文档](design.md)。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_26_employee-permission-profiles.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_26_employee-permission-profiles.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
