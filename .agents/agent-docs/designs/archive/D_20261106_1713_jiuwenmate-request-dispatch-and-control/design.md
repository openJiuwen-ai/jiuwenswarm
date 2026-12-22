---
id: D-20261106-1713-jiuwenmate-request-dispatch-and-control
type: D
slug: jiuwenmate-request-dispatch-and-control
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 请求产生、执行与恢复运行时
status: shipped
stage: archive
updated: '2026-11-06'
scope: 交互及定时请求的来源、发生身份和幂等受理，与配置快照、Core 宿主端口、Session 调度、执行控制及遗留结清统一维护；定时计划的独立兼容和验收条件保留。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
related:
- agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
- agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-28'
  action: merge-documents
  basis: 用户授权合理合并 JiuwenMate D；维护范围承接 D-20261106-1713-jiuwenmate-request-recovery。日期仅为文档管理操作，原归档、实施及验收依据分别保留。
- date: '2026-11-30'
  action: merge-documents
  basis: 用户继续授权合并 JiuwenMate D；承接 Core 宿主契约设计 D-20261106-1641-jiuwenmate-persistent-agent-host-integration。此日期仅为文档管理操作，原审批、归档及验收依据按各范围保留。
- date: '2026-11-30'
  action: merge-documents
  basis: 用户授权继续合理合并；定时发生、普通请求受理及执行恢复由同一 D 维护。原日期、负责人及验收事实保留，日期仅为文档管理。
supersedes:
- D-20261106-1713-jiuwenmate-request-recovery
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
- D-20261106-1713-jiuwenmate-scheduled-requests
related_history:
- date: '2026-11-28'
  action: merge-design-references
  previous:
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  - D-20261106-1713-jiuwenmate-request-recovery
  - agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
  basis: 用户授权合并 JiuwenMate D；当前关联指向承接设计，原关联完整保留。
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  - agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
path_topic: jiuwenmate-request-dispatch-and-control
source_path_date: null
source_path_date_note: 原设计输入 F_03_session-request、F_07_execution-driver、F_12_execution-control 未提供唯一原日期。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-request-dispatch-and-control
---

# JiuwenMate 请求产生、执行与恢复运行时

## 定时来源与请求生命周期的进一步合并

本次承接 [JiuwenMate 定时任务与到期请求派发（D-20261106-1713-jiuwenmate-scheduled-requests）](../D_20261106_1713_jiuwenmate-scheduled-requests/design.md)，沿用 D-20261106-1713-jiuwenmate-request-dispatch-and-control。合并依据是发生身份与 Request 去重共同约束到期、重启和重复扫描的结果；ScheduleService 直接经 SessionScheduler.accept 产生普通 scheduled Request，和其他请求使用同一执行及收尾规则。下文完整承接计划管理、时间计算、有界补发、手动运行和页面验证，原全文与附件继续保留。

原归档状态只保持原各子范围已有结论。2026-11-30 是本次文档管理日期，原实施、验收日期、作者和负责人不改。JM-19 的原编号、执行状态及 S2b 条件仍独立维护，本次不新增整体验收或通过数。


<a id="merge-scheduled-intake"></a>
## 定时发生与普通请求受理的统一机制

```mermaid
flowchart LR
    A[保存员工计划、时区与启停状态] --> B[有界到期扫描]
    B --> C[计划与发生时间生成稳定来源]
    M[手动运行：独立 manual 发生身份] --> D[普通 Request 受理及来源去重]
    C --> D
    D --> E[固定发布快照、输入及回复路由]
    E --> F[SessionScheduler 排队]
    F --> G[既有 Core 入口与宿主端口]
    G --> H[实际终态、收尾与遗留核对]
    D --> I[保存发生与 Request 对应关系]
    I --> J[推进下一发生时间]
    H --> K[按实际执行记录展示结果]
```

### 计划、发生与业务结果分别确认

| 记录 | 权威与身份 | 范围 |
|---|---|---|
| ScheduledPlan | 员工与 namespace 下持久化的安排 | cron/周期、时区、有效期、提示词和启停由服务端验证，页面文本不代替时间计算 |
| 自动发生点 | 计划 ID 与 scheduled_for 对应的稳定 source_ref | 同一发生点重扫经普通受理去重，不能因为发生记录晚写就制造第二个业务请求 |
| 手动运行 | 带独立 manual UUID 的来源 | 用户再次立即运行可形成新的请求，不将同刻手动运行合并为自动触发 |
| Request 与路由 | SessionScheduler.accept 固定的发布快照、输入、Access 和 Web 会话回复目标 | 计划后续编辑不替换已受理 Request 的输入或 Spec，既有请求继续按原版本执行 |
| scheduled_fires、下一发生时间与执行记录 | 发生保存、时间游标、Request/Execution 各自持久化 | 派发和排队不能显示为模型工作完成，实际结果从请求历史核对 |

### 并发、重启与失败边界

自动扫描对同一发生时间使用稳定来源，受理、发生记录和下一时间推进按原顺序维护。请求可能已经受理而发生记录尚未保存，重扫仍需依据持久化来源去重核对。计划保存、受理、发生写入及模型执行不构成一个全局事务；进程内 claim 也不代表跨进程独占。

扫描只处理仍有效的自动计划，每轮追赶有上限；长期停机不承诺一次扫描补齐。员工停用时，当前扫描实现跳过该期间发生并推进游标，不能宣称重新启用后自动补跑所有停用期间任务。手动运行具有独立入口和发生身份，按该入口的员工及计划校验处理；计划启停、删除和已受理请求的控制分别判断。

非法时间、字段、员工或未发布配置不能靠页面缓存绕过。扫描或受理失败保留实际错误与可核对记录，不能先标业务成功；单计划失败不抹掉其他计划的事实。删除员工沿现有清理入口处理计划，取消未来安排不自动等同于已受理执行已停止。

### 原有取舍与兼容义务

复用普通受理、预算和执行路径可以统一行为，但定时来源不能绕过发布状态或 Core 门禁。有界补发保护扫描公平性，代价是较长停机需要分轮处理。计划、发生和实际执行分开保存增加查询责任，却避免把时间到期或排队当成任务完成。

计划继续保存于员工数据库，只复用通用时间表达式辅助，不迁移个人版 cron 或旧版数据，不建立第二套 Core 执行循环。具体时区、有效期、手动运行、历史展示及错误处理的完整旧决定仍保留在原设计和附件。

### 实施与联合验收

F_19 继续保存定时任务的原实施、确认、测试和遗留；JM-19-V-01～V-03 保持原编号与适用范围。结合当前运行时核对到期与重扫、接受后发生写入失败、重启、有界追赶、员工/计划启停与删除、手动和自动触发区分，以及排队/失败/完成的真实页面展示。Core 模型运行、预算、结果投递及恢复仍按对应实施证据与 S2b 等原节点条件验证。

原浏览器、真实模型及渠道未验项继续保留。本次整理只调整文档职责与导航，组件测试或源码存在不能充当新的联合验收结果。

## 本次承接的原稿与实施入口

- [F_19 定时任务实施记录](../../../feature-impl/F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md)
- [定时任务 D 的完整原文与元数据](../D_20261106_1713_jiuwenmate-scheduled-requests/design.md)
- [原附件 jiuwenmate-f-19-scheduled-requests-design.md](../../../feature-impl/F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)

<details>
<summary>定时来源合并前的承接 D 完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-request-dispatch-and-control
type: D
slug: jiuwenmate-request-dispatch-and-control
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 请求执行、Core 宿主适配与恢复
status: shipped
stage: archive
updated: '2026-11-06'
scope: 配置快照、Core 调用上下文及提交/窗口/预算端口，与请求受理、调度、控制和遗留结清统一维护；渠道送达、通用审批和 Core 正式续做仍保留各自边界。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
related:
- agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
- agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-request-dispatch-and-control
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-28'
  action: merge-documents
  basis: 用户授权合理合并 JiuwenMate D；维护范围承接 D-20261106-1713-jiuwenmate-request-recovery。日期仅为文档管理操作，原归档、实施及验收依据分别保留。
- date: '2026-11-30'
  action: merge-documents
  basis: 用户继续授权合并 JiuwenMate D；承接 Core 宿主契约设计 D-20261106-1641-jiuwenmate-persistent-agent-host-integration。此日期仅为文档管理操作，原审批、归档及验收依据按各范围保留。
path_date: null
path_date_note: "原设计输入 F_03_session-request、F_07_execution-driver、F_12_execution-control 未提供唯一原日期。"
supersedes:
- D-20261106-1713-jiuwenmate-request-recovery
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
related_history:
- date: '2026-11-28'
  action: merge-design-references
  previous:
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  - D-20261106-1713-jiuwenmate-request-recovery
  - agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
  basis: 用户授权合并 JiuwenMate D；当前关联指向承接设计，原关联完整保留。
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  - agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
`````

</details>

## 定时来源合并前的承接 D 完整原文

以下保留本次合并前全部正文和既有历史入口，原范围排除按对应版本解释。

# JiuwenMate 请求执行、Core 宿主适配与恢复

## 宿主运行时的进一步合并

本次把 [JiuwenMate Core 宿主契约适配（D-20261106-1641-jiuwenmate-persistent-agent-host-integration）](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 并入现有请求执行设计，沿用稳定 ID D-20261106-1713-jiuwenmate-request-dispatch-and-control。AgentManager 同时创建执行驱动、提交队列、预算端口和窗口后端，ExecutionDriver 在派发时调用 build_invocation 并绑定这些端口，退出时清理候选和悬挂预留；二者共同决定一次 Execution 是否具备可信输入、可靠记账与安全退出条件。

本次沿用原各设计已有的归档范围，合并不记录新的批准或整体验收。2026-11-30 只表示文档管理操作；原日期、作者、附件、验收编号及 F 证据均保留，文件名继续使用原记录精度。JM-01、JM-03～JM-07、JM-12、JM-13 作为同一 D 下的原子项维护，分别保留原负责人、状态及剩余条件。


<a id="merge-core-host-runtime"></a>
## 配置、端口与执行生命周期的统一方案

### 总体链路与职责

```mermaid
sequenceDiagram
    participant R as 请求仓库与发布快照
    participant A as AgentManager / SessionScheduler
    participant D as ExecutionDriver
    participant C as Core 公共执行入口
    participant P as 提交 / 窗口 / 预算端口
    R->>A: 固定 Request、Spec、Access 与来源
    A->>D: 本 Session 可派发的 Execution
    D->>D: 重载 ConfigSnapshot 并 build_invocation
    D->>P: 绑定当前员工 / Session / Execution 范围
    D->>C: 执行或既有确认恢复入口
    C->>P: 事件提交、窗口读写、admit/report
    P-->>C: 各端口的实际确认或失败
    C-->>D: 实际终态与流收尾
    D->>A: 清理并结算后释放运行占用
    Note over R,P: 端口返回、宿主结清、真实平台完成分别判断
```

配置发布在受理前确认，已受理 Request 固定原 Spec；后续发布不替换当前运行配置。ConfigSnapshot 重载核对指纹、能力、知识根及员工归属，build_execution_context 使用持久化 Request/Execution 身份。非法快照或绑定在调用 Core 前拒绝，不能由页面文本、缓存对象或客户端键扩张权限。

AgentManager 持有共享的 CommitQueue 及端口实例，ExecutionDriver 为每次尝试绑定正确范围。不同 Session 在容量内并行，同 Session 串行；队列排空、窗口保留期清理和预算悬挂预留回收必须与其原有生命周期配合，不把一个组件的成功等同为整个 Execution 已提交或已经退出。

### 状态权威与提交边界

| 对象 | 权威与键 | 合并后必须保持的边界 |
|---|---|---|
| ConfigSnapshot / Core Invocation | 发布配置与可信 Request/Execution 身份 | Spec 指纹、能力、知识根和员工一致，不重新选择另一发布版本 |
| HostCommitPort / CommitQueue | 稳定事件身份、执行仓库和队列顺序 | 普通事件排队与关键事件落盘分别确认；重交不生成新业务结果，提交失败不伪造回执 |
| SessionWindowBackend | 绑定 namespace、Session 的 KV 范围 | 不从任意客户端键放大访问；编解码或存储失败不解释为不存在，生产后端与 Core 格式责任分开 |
| HostBudgetPort / BudgetRepository | 同一模型调用身份的预留与报告 | 拒绝准入不调用模型，重报不重复结算，未知用量保持未知，回收预留不凭空产生真实计量 |
| Session 运行占用及 RequestRecovery | 调度句柄、终态/控制与当前恢复引用 | 真实收尾后释放；已保存 final 不因清理失败重跑，待续做登记不等于 Core 正式续做开放 |

提交队列、SQLite 事务、KV 及预算存储各自有确认范围，不把整个执行描述为跨存储事务。关键事件提交失败、KV 不可读、预算拒绝或回报异常分别按原契约暴露；普通日志缺口不能证明工具未执行。Core 事件流结束、资源清理和 Session 释放按真实顺序核对。

### 取舍、兼容与失败收尾

薄适配继续复用 Core 公共契约，避免在宿主重复模型循环，代价是部署版本、真实公共 DTO 及返回语义必须核实。提交、窗口和预算保留独立适配器与故障测试，代价是不能承诺全局原子性。快照自校验能够发现配置漂移，仍不证明真实 provider 用量、持久化介质或平台可靠性。

不同员工/Session 的端口键、请求快照和预算主体分别隔离验证。停止或取消先保存宿主控制事实，再等待底层真正收尾；流提前结束、关键记账失败及清理异常进入既有结清路径，不能通过开启第二个执行者修补不确定状态。重启时核对最近终态、控制和未确认工具调用，恢复机制继续见下方已有的请求/恢复合并章节。

本次合并只承接 Swarm 宿主适配，不合并 Core 仓的执行引擎、窗口算法或权限设计。正式 continuation 支持、审批恢复、真实预算数据及渠道送达仍分别核对相关 Core D、权限 D 和投递 D，不由一次宿主契约组件测试推断通过。

### 实施单元与整体验收

| 原子项与实施记录 | 独立验证范围 | 汇合时核对 |
|---|---|---|
| JM-01 / F_01 | 发布快照、真实 Core 公共类型、指纹与能力拒绝 | 与 JM-03 固定请求、JM-07 构造调用使用同一身份 |
| JM-04 / F_04 | 事件重交、关键/普通提交失败、候选与终态 | 队列启停、流结束、候选清理及遗留日志核对的顺序 |
| JM-05 / F_05 | 绑定 KV、Session 隔离、重开与保留期 | 与执行注入、删除清理和恢复读取保持相同绑定 |
| JM-06 / F_06 | admit/report、并发预留、重复报告及未知用量 | 执行异常、无 report 与悬挂回收不产生重复记账 |
| JM-03/JM-07/JM-12/JM-13 | 受理、调度、控制与恢复 | 固定 Spec、同 Session 串行、真实退出、故障结清及续做门禁 |

完整验收条件继续采用原两份 D 第 8 节、附件和 P 中原 JM 验收编号。本节补齐同一运行时的汇合关系，不改变 S0 的组件验证与 S1/S2c 的真实执行/恢复联合条件。真实模型、生产介质和部署组合的原待验范围保持各自来源；本次没有新增业务测试通过数或验收结论。

## 新承接的实施与原稿入口

- [F_06_budget-port / F_20261013_jiuwenmate_request-dispatch-and-control_budget-port.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_budget-port.md)
- [F_04_commit-port / F_20261013_jiuwenmate_request-dispatch-and-control_commit-port.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md)
- [F_01_core-contract / F_20261013_jiuwenmate_request-dispatch-and-control_core-contract.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_core-contract.md)
- [F_05_window-backend / F_20261013_jiuwenmate_request-dispatch-and-control_window-backend.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_window-backend.md)
- [Core 宿主原设计全文、原元数据和全部附件](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md)
- [原附件 jiuwenmate-f-01-core-contract-design.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_core-contract.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)
- [原附件 jiuwenmate-f-04-commit-port-design.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)
- [原附件 jiuwenmate-f-05-window-backend-design.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_window-backend.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)
- [原附件 jiuwenmate-f-06-budget-port-design.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_budget-port.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)

<details>
<summary>进一步合并前的承接 D 完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-request-dispatch-and-control
type: D
slug: jiuwenmate-request-dispatch-and-control
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 请求受理、调度控制与遗留恢复
status: shipped
stage: archive
updated: '2026-11-06'
scope: JiuwenMate 请求受理、调度控制与遗留恢复；合并说明承接原各设计的独立机制、失败边界及验收范围。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
related:
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
- agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
- agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-request-dispatch-and-control
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-28'
  action: merge-documents
  basis: 用户授权合理合并 JiuwenMate D；维护范围承接 D-20261106-1713-jiuwenmate-request-recovery。日期仅为文档管理操作，原归档、实施及验收依据分别保留。
path_date: null
path_date_note: "原设计输入 F_03_session-request、F_07_execution-driver、F_12_execution-control 未提供唯一原日期。"
supersedes:
- D-20261106-1713-jiuwenmate-request-recovery
related_history:
- date: '2026-11-28'
  action: merge-design-references
  previous:
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  - D-20261106-1713-jiuwenmate-request-recovery
  - agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
  basis: 用户授权合并 JiuwenMate D；当前关联指向承接设计，原关联完整保留。
`````

</details>

## 进一步合并前的承接 D 完整原文

以下逐段保留本次合并前全文，包括上轮合并、历史元数据及原稿，原范围排除说明按当时版本解释。

# JiuwenMate 请求受理、调度控制与遗留恢复

## 合并依据与阅读入口

本次按用户授权合并设计维护范围，沿用 D-20261106-1713-jiuwenmate-request-dispatch-and-control，承接 [JiuwenMate 遗留请求结清与恢复调度（D-20261106-1713-jiuwenmate-request-recovery）](../D_20261106_1713_jiuwenmate-request-recovery/design.md)。旧 D 保留全文、历史元数据、原锚点和附件，并以 superseded 双向定位本文。原 shipped 仅沿用双方各自既有归档范围，合并不新增批准、交付或整体验收结果。

计划子项 JM-03、JM-07、JM-12、JM-13 保留原编号、负责人、状态和证据；现行主条目由承接 D 维护，旧主条目作为历史子项入口。2026-11-28 只记录文档管理，文件名按原记录精度；来源日期不一致的合并范围省略后缀。

## 合并后的总体方案与职责

本专题统一维护一个 Request 从受理、派发、控制、真实退出到遗留结清的生命周期。RecoveryService 消费同一请求仓库、调度器和控制事实，其目标是完成这条生命周期的异常末段。原恢复 D 的日志核对、幂等判定、失败隔离和旧执行退出要求均由本节承接，全部原稿及附件继续可查。

```mermaid
flowchart LR
    A[可信来源与发布快照] --> B[受理 Request / 定位 Session]
    B --> C[SessionScheduler 派发 Execution]
    C --> D[ExecutionDriver 消费 Core 事件并收尾]
    E[停止或取消控制事实] --> D
    D --> F[真实退出后释放占用]
    G[启动扫描或异常] --> H[核对最近 Execution 终态与控制]
    E --> H
    D --> H
    H --> I[按已知结果结清或登记 awaiting_continuation]
    I --> J[唤醒 Session 并重新检查调度条件]
```

最后一步只推进宿主检查。Core 正式续做、权限审批恢复与宿主遗留核对分别遵守原门禁，待续做记录不表示任务已继续执行。

### 请求、控制与恢复的状态权威

| 对象 | 生产与消费 | 必须保持的条件 |
|---|---|---|
| Request、Spec、来源和权限快照 | 受理仓库生成，调度与恢复消费 | 多次 Execution 沿用原请求身份与固定配置 |
| 运行占用和句柄 | SessionScheduler、ExecutionDriver | 同 Session 串行，真实退出并完成收尾后释放；超时或租期不能证明旧执行已退 |
| final、paused、候选和控制事实 | Core 提交端口、控制服务 | 已持久化终态优先，控制接受不等于工具停止；已存 final 不因清理失败重跑 |
| RequestRecovery、pending_continuation_ref | RecoveryService、执行仓库 | 重核最近 Execution、归属及引用，过期决定不再次派发，登记不等于执行 |

<a id="merge-request-recovery"></a>
### 遗留结清与续做登记的统一机制

启动和异常路径先区分排队请求、活跃执行与上一进程的遗留尝试，再读取最近 Execution 的可靠终态及停止/取消记录。有 final/paused 时按保存结果结清，主动控制按其事实处理；无可靠结局时保存 awaiting_continuation 和未核实工具调用。只有意图没有结果的写操作先查证，不从日志缺口推断未执行。

保存恢复决定前重核 Request/Execution，防止扫描、控制和审批恢复交错产生第二个执行者。单项记录损坏、日志读取失败或归属不符时保留错误并隔离处理，不能伪造成功。唤醒 Session 后仍检查旧执行退出和 Core continuation_support；条件未改变不反复续做。

原取舍全部保留：优先使用持久化终态与控制事实，代价是缺口需要核实；登记与实际续做分离，代价是页面必须表达待处理状态；保存可追溯且幂等的恢复决定，仍不能承诺任意进程的精确接管。Core 日志整理与正式续做算法继续由 Core 设计维护。

### 实施、兼容与整体验收

F_03、F_07、F_12、F_13 分别保存受理、执行、控制和恢复的真实实施。联合条件覆盖同 Session 并发、停止与完成竞争、重启时已有 final、控制与崩溃分流、未确认工具结果、过期引用、单项扫描失败、清理失败不重跑，以及续做门禁关闭时的行为。原各 D 第 8 节和 P 中 JM-03/JM-07/JM-12/JM-13 验收编号继续适用各自范围，本次不增加通过结论。

## 当前实施与原稿导航

- [F_20261014_jiuwenmate_request-dispatch-and-control_execution-commands.md](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md)
- [F_20261014_jiuwenmate_request-dispatch-and-control_execution-driver.md](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md)
- [F_20261013_jiuwenmate_request-dispatch-and-control_session-intake.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_session-request.md)
- [F_20261015_jiuwenmate_request-dispatch-and-control_settle-and-requeue.md](../../../feature-impl/F_20261015_jiuwenmate-request-dispatch-and-control_recovery.md)

- [被承接 D 的完整原文与附件](../D_20261106_1713_jiuwenmate-request-recovery/design.md)
- [原附件 jiuwenmate-f-13-recovery-design.md](../../../feature-impl/F_20261015_jiuwenmate-request-dispatch-and-control_recovery.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)

<details>
<summary>承接 D 合并前完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-request-dispatch-and-control
type: D
slug: jiuwenmate-request-dispatch-and-control
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 请求受理、会话调度与执行控制
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含会话定位、请求持久化、SessionScheduler、ExecutionDriver 和控制记录；重启后的遗留判断另归恢复专题。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
related:
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
- D-20261106-1713-jiuwenmate-request-recovery
- agent-core/D-20261106-1713-persistent-agent-execution-and-confirmation
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-request-dispatch-and-control
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
path_date: null
path_date_note: "原设计输入 F_03_session-request、F_07_execution-driver、F_12_execution-control 未提供唯一原日期。"
`````

</details>

## 承接 D 合并前完整原文

以下保留全部原文、锚点及原日期；原范围排除和旧标题按当时版本解释，当前共同边界以本文合并章节及原稿对应关系为准。

# JiuwenMate 请求受理、会话调度与执行控制

## 1. 设计定位与阅读说明

让每个已受理请求携带固定配置和可信路由，在同一 Session 内串行执行，并能追溯停止或取消如何影响真实执行。

本专题以独立目标、职责和验收边界组织 3 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

来自多个入口的 Request 可能落到同一 Session，也可能同时收到停止或取消。受理快照、会话排队、执行句柄及控制记录必须保持因果关联，才能在真实调用退出后释放会话。

### 2.2 范围与非目标

包含会话定位、请求持久化、SessionScheduler、ExecutionDriver 和控制记录；重启后的遗留判断另归恢复专题。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 本仓身份规约：[S_02_agent-user-identity](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_02_agent-user-identity.md)。执行与确认恢复的调用边界见[对应 Core D](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-execution-and-confirmation/design.md)。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_03](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_session-request.md) | ExecutionRepository.resolve_session 与 accept_request 管理会话定位、请求受理和执行归属快照。 | 受理记录不等于已经执行；正式派发和跨仓模式限制仍由调度器及 Core 入口决定。 |
| [F_07](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md) | SessionScheduler 管理会话排队，ExecutionDriver 通过正式 Core 执行入口运行请求。 | 宿主能排队或构造 Request 不会绕过 Core 对续做、task-loop 和子代理的拒绝门禁。 |
| [F_12](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md) | ExecutionControlService 和 SessionScheduler 提供请求控制、停止或取消的宿主接线。 | 控制请求已记录不等于底层工具、原生流及外部进程已经收敛。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

ExecutionRepository 根据可信会话来源定位 Session 并受理 Request，冻结配置、权限和路由快照。SessionScheduler 控制同一 Session 的待处理与运行任务，ExecutionDriver 为一次尝试构造 Core 调用并消费事件。ExecutionControlService 保存控制事实并通知运行句柄；最终状态仍依据实际事件及执行收尾，而不是仅依据控制 RPC 已返回。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 按 Session 串行保留上下文因果，同时允许其他 Session 并行，避免用全局单队列限制吞吐。
2. 控制记录和底层 abort 分开，便于恢复时核实用户意图，但不能把控制接受等同于工具已停止。
3. 使用正式 Core 入口保留模式门禁，不因宿主已有 Request 就绕开 task-loop、子代理或续做拒绝。

### 4.3 正常链路与完成条件

1. 验证来源和员工发布版本，定位 Session 并保存请求及其快照。
2. 调度器只在本 Session 可执行时派发，创建新的 Execution 记录和运行句柄。
3. 驱动器调用正式 Core execute/resume，并将事件交回宿主提交与投递路径。
4. 停止/取消先形成宿主控制事实，再通知句柄，等待原生流收尾并释放 Session。

```mermaid
sequenceDiagram
  participant U as 用户或渠道
  participant R as 请求仓库
  participant S as SessionScheduler
  participant D as ExecutionDriver
  participant C as Core 正式入口
  U->>R: 受理并冻结请求快照
  R->>S: 排入对应 Session
  S->>D: 当前 Session 可执行时派发
  D->>C: 使用固定配置执行或确认恢复
  C-->>D: 实际事件与收尾
  D-->>S: 退出后释放运行占用
  Note over S,C: 控制接受不等于底层已经退出
```

## 5. 详细设计

### 5.1 数据、身份与状态权威

SessionRecord、RequestRecord、ExecutionRecord 与路由/Access 快照分开持久化。一个 Request 可有多次尝试，但 Spec 和业务身份必须沿用固定来源；队列状态、运行句柄和公开展示不是同一权威。

### 5.2 错误、失败与副作用

受理失败不进入执行，非法来源或配置不能由页面文字补齐。驱动器异常、流提前结束或缺终态须交给明确结清逻辑；主动停止/取消不能被当成普通崩溃自动重跑。控制传递失败要保留实际状态和错误。

### 5.3 并发、顺序与提交边界

同一 Session 的运行标记与释放必须与真实任务退出对应；停止与正常完成竞争按宿主记录和 Core 的结局截止判断。不用超时自动推定旧执行已经退出，也不以新队列项覆盖旧句柄。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/execution_repository.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_repository.py) | ExecutionRepository | F_03 |
| [jiuwenswarm/server/jiuwenmate/execution_models.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_models.py) | AccessSnapshot、RequestRecord、ExecutionRecord、SessionRecord、build_execution_context | F_03 |
| [jiuwenswarm/server/jiuwenmate/execution_driver.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_driver.py) | outcome_of、ExecutionHandle、ExecutionDriver | F_07 |
| [jiuwenswarm/server/jiuwenmate/session_scheduler.py](../../../../../jiuwenswarm/server/jiuwenmate/session_scheduler.py) | SchedulerLimits、SessionScheduler | F_07, F_12 |
| [jiuwenswarm/server/jiuwenmate/agent_manager.py](../../../../../jiuwenswarm/server/jiuwenmate/agent_manager.py) | ReplyDraft、reply_draft、RequestView、AgentManager | F_07 |
| [jiuwenswarm/server/jiuwenmate/execution_control_service.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_control_service.py) | RequestControl、ControlStore、ExecutionControlService | F_12 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_03 | [F_03 JiuwenMate 会话定位与请求受理：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_session-request.md) | [test_request_routing.py](../../../../../tests/unit_tests/server/jiuwenmate/test_request_routing.py)、[test_session_scheduler.py](../../../../../tests/unit_tests/server/jiuwenmate/test_session_scheduler.py) |
| F_07 | [F_07 JiuwenMate 同事管理器、Session 排队器与执行驱动：实施与决策记录](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md) | [test_session_scheduler.py](../../../../../tests/unit_tests/server/jiuwenmate/test_session_scheduler.py)、[test_persistent_agent_service.py](../../../../../tests/unit_tests/server/jiuwenmate/test_persistent_agent_service.py) |
| F_12 | [F_12 JiuwenMate 执行控制服务：实施与决策记录](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md) | [test_execution_control_service.py](../../../../../tests/unit_tests/server/jiuwenmate/test_execution_control_service.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate Core 宿主契约适配](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md)、[JiuwenMate 遗留请求结清与恢复调度](../D_20261106_1713_jiuwenmate-request-recovery/design.md)、[Persistent Agent 执行入口与原生确认恢复](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-execution-and-confirmation/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保持现有 Request/Session 标识和路由快照，普通私聊、群聊、定时请求复用受理入口。新增专题不改变个人版队列，也不扩大 Core 允许的执行模式。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 受理与串行 | 对同一 Session 连续受理两个请求，同时对另一 Session 提交请求。 | 同 Session 不并发执行，不同 Session 不互相阻塞，快照与路由不串用。 |
| 控制竞争 | 在 Core 返回、工具调用和流收尾阶段分别交错 stop/cancel。 | 控制事实可追溯，旧执行退出后才释放，不由 RPC 成功推断外部进程收敛。 |
| 入口拒绝与异常 | 派发不支持模式、错误配置或中断的事件流。 | 正式 Core 门禁仍生效，宿主不会重复盲派发或伪造业务完成。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

跨进程互斥、外部进程终止和真实渠道投递不能只靠本地调度组件证明。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-03、JM-07、JM-12 及 [F_03_session-request](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_session-request.md)、[F_07_execution-driver](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md)、[F_12_execution-control](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md)，仅校准已有专题的管理阶段。请求受理、会话调度、正式 Core 调用和中止已有组件或本地集成证据；原计划和 F 仍待联合验收，控制入口的浏览器、飞书路由等范围内条件未全部确认，整体交付依据不足。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：请求仓库、SessionScheduler、ExecutionDriver 与 ExecutionControlService 均有实现，管理器已装配并调用正式 Core 执行和恢复入口。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_03_session-request | [F_03_session-request.md](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_session-request.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_03 JiuwenMate 会话定位与请求受理：实施与决策记录](../../../feature-impl/F_20261013_jiuwenmate-request-dispatch-and-control_session-request.md) |
| F_07_execution-driver | [F_07_execution-driver.md](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_07 JiuwenMate 同事管理器、Session 排队器与执行驱动：实施与决策记录](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md) |
| F_12_execution-control | [F_12_execution-control.md](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_12 JiuwenMate 执行控制服务：实施与决策记录](../../../feature-impl/F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


## 补整理时的来源核对

### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_03_session-request.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_03_session-request.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_07_execution-driver.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_07_execution-driver.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_12_execution-control.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_12_execution-control.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
