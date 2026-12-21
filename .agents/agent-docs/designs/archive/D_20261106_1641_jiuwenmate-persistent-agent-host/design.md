---
id: D-20261106-1641-jiuwenmate-persistent-agent-host-integration
type: D
title: JiuwenMate Core 宿主契约适配
slug: jiuwenmate-persistent-agent-host-integration
status: superseded
stage: archive
author: henry hu
reviewers: []
created: '2026-11-06'
updated: '2026-11-06'
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
scope: 包含 ConfigSnapshot、Core 执行上下文、HostCommitPort、SessionWindowBackend 和 HostBudgetPort；不承担请求调度策略或真实渠道投递。
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- agent-core/D-20261106-1713-persistent-agent-construction-and-isolation
- agent-core/D-20261106-1641-persistent-agent-execution-and-context
- agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-persistent-agent-host
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-30'
  action: supersede-document
  basis: 用户授权进一步合并，宿主配置和端口设计由 D-20261106-1713-jiuwenmate-request-dispatch-and-control 统一维护；完整原文、附件及独立验证边界保留，日期仅为文档管理。
superseded-by: D-20261106-1713-jiuwenmate-request-dispatch-and-control
source_path_date: '2026-10-13'
source_path_date_note: 原设计输入摘自 F_01_core-contract、F_04_commit-port、F_05_window-backend、F_06_budget-port，来源记录日期一致。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1641-jiuwenmate-persistent-agent-host-integration
---

## 宿主契约的合并承接入口

当前维护已合并到 [JiuwenMate 请求执行、Core 宿主适配与恢复（D-20261106-1713-jiuwenmate-request-dispatch-and-control）](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md#merge-core-host-runtime)。本文件保留原 ID、原日期、全文、锚点及全部附件；原 D.plan 和 P 历史子项继续定位原关系。原 shipped 只代表当时归档范围，原合同和验证条件由承接设计完整保留。

<details>
<summary>宿主 D 合并前完整元数据</summary>

`````yaml
id: D-20261106-1641-jiuwenmate-persistent-agent-host-integration
type: D
title: JiuwenMate Core 宿主契约适配
slug: jiuwenmate-persistent-agent-host-integration
status: shipped
stage: archive
author: henry hu
reviewers: []
created: '2026-11-06'
updated: '2026-11-06'
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
scope: 包含 ConfigSnapshot、Core 执行上下文、HostCommitPort、SessionWindowBackend 和 HostBudgetPort；不承担请求调度策略或真实渠道投递。
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1641-jiuwenmate-persistent-agent-host-integration
files: []
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- agent-core/D-20261106-1713-persistent-agent-construction-and-isolation
- agent-core/D-20261106-1641-persistent-agent-execution-and-context
- agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: persistent-agent-host
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
path_date: "2026-10-13"
path_date_note: "原设计输入摘自 F_01_core-contract、F_04_commit-port、F_05_window-backend、F_06_budget-port，来源记录日期一致。"
`````

</details>

## 宿主 D 合并前完整原文

以下保留全部原文和历史证据，当前统一范围见上方承接章节。

# JiuwenMate Core 宿主契约适配

## 1. 设计定位与阅读说明

以可核对的宿主适配契约，把发布配置、执行归属、事件提交、窗口存储和预算接口交给 Persistent Agent，而不另写执行内核。

本专题以独立目标、职责和验收边界组织 4 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

Core 消费宿主发布快照、执行上下文及提交、窗口和预算端口。适配职责共享同一执行身份，但各存储确认范围独立，故集中定义边界并由对应 F 独立验证，不复制 Core 模型循环。

### 2.2 范围与非目标

包含 ConfigSnapshot、Core 执行上下文、HostCommitPort、SessionWindowBackend 和 HostBudgetPort；不承担请求调度策略或真实渠道投递。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 宿主提供会话、存储和权威端口，并消费 Core 运行事件。构造与绑定边界见[对应 Core D](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-construction-and-isolation/design.md)，该设计也列出运行事件与结果交接的本仓规约入口。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_01](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_core-contract.md) | ConfigSnapshot.load_spec 和 build_execution_context 核对发布 Spec、配置指纹及执行归属。 | 本地组件及已发布依赖版本需要区分；不以类型适配宣称真实 Core 执行闭环完成。 |
| [F_04](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md) | HostCommitPort、CommitQueue 与执行仓库承担事件提交、队列交接及日志查询。 | 事件接收、数据库保存、候选确认与平台送达分别判断，不把普通显示事件与关键事件等同。 |
| [F_05](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_window-backend.md) | WindowBackendStore 和 SessionWindowBackend 提供绑定会话的 KV 适配及键操作。 | 适配器存在不代表生产存储可靠性、崩溃一致性或任意 Core 功能都已验证。 |
| [F_06](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_budget-port.md) | HostBudgetPort.admit/report 对接 BudgetRepository 的预算预留和结算。 | 预算账本与模型实际计量依赖真实 provider 回报；不能把替身结果当成线上用量准确性。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

ConfigSnapshot 重载时重新验证 Spec、agent_id、指纹、能力快照及知识根。build_execution_context 根据已持久化的 Request/Execution 组装 Core 归属。HostCommitPort 经 CommitQueue 与执行仓库存储和读取事件；SessionWindowBackend 把通用 KV 操作限定到绑定范围；HostBudgetPort 将 admit/report 映射为预算预留与结算。各端口分别确认自己的事实，不把队列接收当成所有外部系统已经提交。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 薄适配复用 Core 公共契约，避免在宿主复制模型执行流程；代价是部署依赖版本必须可核对。
2. 提交、KV 与预算分开实现，便于各自验证，但没有跨三类存储的天然原子性。
3. 发布快照自校验能检测配置漂移，不能证明真实 provider 用量、持久化介质或平台可靠性。

### 4.3 正常链路与完成条件

1. 从发布版本重载 Spec 并核对指纹、能力与员工归属。
2. 根据宿主持久化的请求和执行记录构造可信 Core 上下文，注入绑定端口。
3. Core 通过提交、窗口与预算接口交换事件、状态和计量，各适配器核对本次范围。
4. 宿主保存记录并按契约返回结果；其他消费者从已保存事实派生展示和投递。

## 5. 详细设计

### 5.1 数据、身份与状态权威

ConfigSnapshot、RequestRecord、ExecutionRecord 与 Core InvocationRef 保持归属一致；事件身份负责重交关联，预算预留与结算身份负责同一次模型调用。WindowBackend 只能解释自己的键范围，不能根据任意客户端键扩张访问。

### 5.2 错误、失败与副作用

错误指纹、能力快照或归属拒绝构造；提交失败按 Core 的关键/普通事件语义返回，不伪造回执。预算准入拒绝不能被回报接口改成允许；未知用量保留未知，KV 编解码异常不能降级成不存在的状态。

### 5.3 并发、顺序与提交边界

CommitQueue 排序、数据库事务、预算结算和 KV 操作的覆盖范围以各组件为准，不能把整个 Execution 描述成一个事务。重交和结算按稳定身份处理；多个 Session 的键及预算主体需独立验证。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/spec_provider.py](../../../../../jiuwenswarm/server/jiuwenmate/spec_provider.py) | model_identity、model_identity_prompt、core_features、ConfigSnapshot | F_01 |
| [jiuwenswarm/server/jiuwenmate/execution_models.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_models.py) | AccessSnapshot、RequestRecord、ExecutionRecord、SessionRecord、build_execution_context | F_01 |
| [jiuwenswarm/server/jiuwenmate/ports/commit.py](../../../../../jiuwenswarm/server/jiuwenmate/ports/commit.py) | CommitQueue、HostCommitPort | F_04 |
| [jiuwenswarm/server/jiuwenmate/execution_repository.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_repository.py) | ExecutionRepository | F_04 |
| [jiuwenswarm/server/jiuwenmate/ports/window_backend.py](../../../../../jiuwenswarm/server/jiuwenmate/ports/window_backend.py) | WindowBackendStore、SessionWindowBackend | F_05 |
| [jiuwenswarm/server/jiuwenmate/ports/budget.py](../../../../../jiuwenswarm/server/jiuwenmate/ports/budget.py) | HostBudgetPort | F_06 |
| [jiuwenswarm/server/jiuwenmate/budget_repository.py](../../../../../jiuwenswarm/server/jiuwenmate/budget_repository.py) | BudgetRepository | F_06 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_01 | [F_01 JiuwenMate 核心契约适配：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_core-contract.md) | [test_core_contract.py](../../../../../tests/unit_tests/server/jiuwenmate/test_core_contract.py) |
| F_04 | [F_04 JiuwenMate 事件提交端口：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md) | [test_commit_port.py](../../../../../tests/unit_tests/server/jiuwenmate/test_commit_port.py) |
| F_05 | [F_05 JiuwenMate 窗口持久化后端：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_window-backend.md) | [test_window_backend.py](../../../../../tests/unit_tests/server/jiuwenmate/test_window_backend.py) |
| F_06 | [F_06 JiuwenMate 模型预算端口：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_budget-port.md) | [test_budget_port.py](../../../../../tests/unit_tests/server/jiuwenmate/test_budget_port.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 员工配置发布与连接身份](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md)、[JiuwenMate 请求受理、会话调度与执行控制](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md)、[Persistent Agent 构造、协议与调用隔离](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-construction-and-isolation/design.md)、[Persistent Agent 上下文、窗口与会话历史](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1641_persistent-agent-execution-context/design.md)、[Persistent Agent 执行入口与原生确认恢复](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-execution-and-confirmation/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保持现有 Core DTO、发布快照和端口协议，不补造新字段或替代 Core 类型。宿主组件测试使用的本地 Core 与部署固定依赖必须区分；升级时先验证公开契约和旧记录。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 真实契约适配 | 加载实际发布快照，以本地 Core DTO 调用提交、窗口和预算适配器。 | Spec 指纹、身份与返回类型匹配，状态只落到绑定范围。 |
| 故障与重交 | 注入队列提交、KV 编解码、预算回报异常，并重交相同事件或调用身份。 | 不伪造完成/用量，不把重交变成新业务结果；错误按契约暴露。 |
| 持久化与隔离 | 用真实本地 SQLite/KV 适配重开仓库，交错不同员工和 Session。 | 已有记录可核对且范围不串用；生产介质和部署版本另行联合验收。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

适配契约成立不等于正式续做开放、真实预算计量准确或渠道送达；这些由各自专题维护。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

原标识 D-20261106-1641-jiuwenmate-persistent-agent-host-integration、作者及创建日期保持不变。原题名为“JiuwenMate 基于 Persistent Agent 的宿主闭环设计（历史整理稿）”，此前覆盖 27 份 F；本次将其范围收窄为“JiuwenMate Core 宿主契约适配”。其余目标拆到以下专题，不将原方案整体标为已交付、被否定或重新批准。

| 拆分后专题 | 继承的实施单元 |
| --- | --- |
| [JiuwenMate 员工配置发布与连接身份](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md) | F_02, F_02_02, F_10 |
| [JiuwenMate Core 宿主契约适配](design.md) | F_01, F_04, F_05, F_06 |
| [JiuwenMate 请求受理、会话调度与执行控制](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) | F_03, F_07, F_12 |
| [JiuwenMate 遗留请求结清与恢复调度](../D_20261106_1713_jiuwenmate-request-recovery/design.md) | F_13 |
| [JiuwenMate IM 接入与候选结果投递](../D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md) | F_08, F_09, F_21_02 |
| [JiuwenMate Web 私聊会话与历史交互](../D_20261106_1713_jiuwenmate-web-workbench/design.md) | F_10_02 |
| [JiuwenMate 群协作、历史检索与来源分享](../D_20261106_1713_jiuwenmate-group-collaboration/design.md) | F_11, F_21, F_21_03, F_23 |
| [JiuwenMate 工作空间、资源与知识装配](../D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md) | F_14, F_22 |
| [JiuwenMate 定时任务与到期请求派发](../D_20261106_1713_jiuwenmate-scheduled-requests/design.md) | F_19 |
| [JiuwenMate 管理查询与执行统计](../D_20261106_1713_jiuwenmate-management-queries-and-stats/design.md) | F_16 |
| [JiuwenMate 个人资料与 Lark CLI 用户身份](../D_20261106_1713_jiuwenmate-lark-personal-data/design.md) | F_24 |
| [JiuwenMate 员工 Agent Mail 授权与邮件工具](../D_20261106_1713_jiuwenmate-agent-mail/design.md) | F_25 |
| [JiuwenMate 钉钉 CLI、用户身份与群文档能力](../D_20261106_1713_jiuwenmate-dingtalk-cli-access/design.md) | F_27 |
| [JiuwenMate 员工权限模式与工具审批](../D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md) | F_26 |

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-01、JM-04～JM-06 及 [F_01_core-contract](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_core-contract.md)、[F_04_commit-port](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md)、[F_05_window-backend](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_window-backend.md)、[F_06_budget-port](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_budget-port.md)，仅校准已有专题的管理阶段。发布快照、提交、KV 和预算适配已有源码与组件证据；四份 F 和开发计划均保留联合验收待完成的结论，没有找到覆盖本专题全部端口的交付确认。已有后续接线不应再说成全部未实现，但也不据此推断验收完成。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：ConfigSnapshot、执行上下文、HostCommitPort、SessionWindowBackend 和 HostBudgetPort 均有实现；ExecutionDriver 已注入实际宿主端口。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_01_core-contract | [F_01_core-contract.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_core-contract.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_01 JiuwenMate 核心契约适配：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_core-contract.md) |
| F_04_commit-port | [F_04_commit-port.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_04 JiuwenMate 事件提交端口：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md) |
| F_05_window-backend | [F_05_window-backend.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_window-backend.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_05 JiuwenMate 窗口持久化后端：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_window-backend.md) |
| F_06_budget-port | [F_06_budget-port.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_budget-port.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_06 JiuwenMate 模型预算端口：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_budget-port.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。

<!-- 保留原整理稿章节锚点，原范围分拆见第 10 节。 -->
<a id="11-参考与交接"></a>
<a id="jiuwenmate-基于-persistent-agent-的宿主闭环设计历史整理稿"></a>


## 补整理时的来源核对

### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_01_core-contract.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_01_core-contract.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_04_commit-port.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_04_commit-port.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_05_window-backend.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_05_window-backend.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_06_budget-port.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_06_budget-port.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
