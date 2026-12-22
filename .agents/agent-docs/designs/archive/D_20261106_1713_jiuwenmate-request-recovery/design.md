---
id: D-20261106-1713-jiuwenmate-request-recovery
type: D
slug: jiuwenmate-request-recovery
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 遗留请求结清与恢复调度
status: superseded
stage: archive
updated: '2026-11-06'
scope: 包含遗留扫描、终态/控制核对、恢复决定及待续做登记；不负责 Core 的日志内容整理或正式续做放行。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
- agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-28'
  action: supersede-document
  basis: 用户授权合并设计维护；完整原文和附件保留，职责承接至 D-20261106-1713-jiuwenmate-request-dispatch-and-control。此为文档管理关系，原实施与验收结论不变。
superseded-by: D-20261106-1713-jiuwenmate-request-dispatch-and-control
path_topic: jiuwenmate-request-recovery
source_path_date: '2026-10-15'
source_path_date_note: 原设计输入摘自 F_13_recovery，来源记录日期一致。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-request-recovery
---

## 本设计的合并承接入口

当前维护已合并到 [JiuwenMate 请求受理、调度控制与遗留恢复（D-20261106-1713-jiuwenmate-request-dispatch-and-control）](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md#merge-request-recovery)。F 归属和 P 现行主条目由承接 D 维护；本文件保留稳定 ID、原日期、完整正文、附件及章节锚点。原 D.plan 与 P 历史子项继续成对可定位。

<details>
<summary>合并前完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-request-recovery
type: D
slug: jiuwenmate-request-recovery
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 遗留请求结清与恢复调度
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含遗留扫描、终态/控制核对、恢复决定及待续做登记；不负责 Core 的日志内容整理或正式续做放行。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
- agent-core/D-20261106-1713-persistent-agent-execution-log-and-continuation
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-request-recovery
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
path_date: "2026-10-15"
path_date_note: "原设计输入摘自 F_13_recovery，来源记录日期一致。"
`````

</details>

## 合并前完整原文

下方正文与原 shipped、批准/待验等说明均保留当时范围。

# JiuwenMate 遗留请求结清与恢复调度

## 1. 设计定位与阅读说明

在重启或执行异常后，根据已保存日志和用户控制事实判定遗留任务，避免把未知执行直接标成成功或自动重复副作用。

本专题以独立目标、职责和验收边界组织 1 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

重启时可能遗留已终结、已主动控制或结局未知的尝试。恢复服务先核对保存事实，再决定结清或登记待续做；登记完成不表示 Core 已允许再次执行业务。

### 2.2 范围与非目标

包含遗留扫描、终态/控制核对、恢复决定及待续做登记；不负责 Core 的日志内容整理或正式续做放行。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 宿主负责遗留请求结清与调度，Core 的执行日志和续做边界见[对应 Core D](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-execution-log-and-resume/design.md)。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_13](../../../feature-impl/F_20261015_jiuwenmate-request-dispatch-and-control_recovery.md) | RecoveryService 按日志或控制结果结清遗留执行，并把待续做请求登记为 awaiting_continuation。 | 登记续做意图与 Core 正式执行放行必须区分；当前 Core continuation_support 仍拒绝，不能宣称跨仓恢复已闭环。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

RecoveryService 从调度器获取遗留 Request，读取最近 Execution 的日志和控制记录。已有 final/paused 时按已保存结果结清，主动控制按其事实结清；没有可靠结局才记录 awaiting_continuation 并通过执行仓库登记后续意图。该登记只是宿主状态，当前 Core continuation_support 仍拒绝正式续做，因此不能把恢复表记录当作任务已继续执行。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 优先采用已持久化终态和控制事实，避免因为日志缺口覆盖真实结局。
2. 登记续做与真正执行分离，允许展示待处理边界，但需要明确当前 Core 尚未开放。
3. 恢复决定保存为记录，便于幂等核对；不提供精确程序恢复或任意进程安全接管。

### 4.3 正常链路与完成条件

1. 重建调度视图并区分待处理请求与已经派发的遗留尝试。
2. 核对最近执行、可信终态及停止/取消记录，不从页面或普通日志推导完成。
3. 保存一次可追溯恢复决定，按已知结果结清或登记 awaiting_continuation。
4. 唤醒相应 Session；若进入未来续做路径，仍须满足 Core 门禁和旧执行退出条件。

## 5. 详细设计

### 5.1 数据、身份与状态权威

RequestRecovery 保存执行标识、恢复判定、结局和未核实工具调用等信息。pending_continuation_ref 必须仍指向本次判定的执行，过期恢复记录不能再次成为运行依据。

### 5.2 错误、失败与副作用

缺执行记录、日志读取异常或归属不符不能伪造成正常完成。只有工具意图无完成时保留未核实状态；主动停止或取消不得被自动续做抹去。恢复服务单项失败保留错误并继续处理其他独立记录，不能制造第二个执行者。

### 5.3 并发、顺序与提交边界

重启扫描与活跃调度、控制请求和审批恢复可能交错，必须重核当前 Request/Execution 关系。数据库 claim 的范围不等于 Core 和外部工具的原子退出；旧进程未收敛不能仅因租期或时间推定可接管。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/recovery_service.py](../../../../../jiuwenswarm/server/jiuwenmate/recovery_service.py) | RequestRecovery、RecoveryStore、unverified_tool_calls、RecoveryService | F_13 |
| [jiuwenswarm/server/jiuwenmate/execution_repository.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_repository.py) | ExecutionRepository | F_13 |
| [jiuwenswarm/server/jiuwenmate/session_scheduler.py](../../../../../jiuwenswarm/server/jiuwenmate/session_scheduler.py) | SchedulerLimits、SessionScheduler | F_13 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_13 | [F_13 JiuwenMate 续做与恢复服务：实施与决策记录](../../../feature-impl/F_20261015_jiuwenmate-request-dispatch-and-control_recovery.md) | [test_recovery_service.py](../../../../../tests/unit_tests/server/jiuwenmate/test_recovery_service.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 请求受理、会话调度与执行控制](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md)、[JiuwenMate 员工权限模式与工具审批](../D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md)、[Persistent Agent 执行日志与续做](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-execution-log-and-resume/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留现有恢复表和 Request 结局语义，不把窗口轮转恢复混成业务任务恢复。Core 将来放行续做时必须同时验证执行链、固定 Spec、状态加载与权限快照，不能只修改宿主显示状态。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 已知终态与控制 | 重启仓库并构造已有 final、paused、stop 和 cancel 的遗留尝试。 | 恢复结论沿用真实终态或控制事实，不重新产生业务执行。 |
| 未知执行 | 构造只有工具意图、没有终态或有断裂日志的尝试。 | 登记可追溯的待续做或未核实结果，不声称副作用未发生。 |
| 登记与正式门禁 | 让宿主形成 awaiting_continuation，再调用当前真实 Core 入口。 | 展示与记录不被当成续做成功；Core 当前拒绝仍可观察且不会重复副作用。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

没有精确崩溃执行恢复、卡死旧进程的自动安全接管或真实生产重启保证。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-13 及 [F_13_recovery](../../../feature-impl/F_20261015_jiuwenmate-request-dispatch-and-control_recovery.md)，仅校准已有专题的管理阶段。遗留执行核对、已知终态结清及待续做登记已有实现；F_13 和计划仍为进行中，未找到本专题重启、控制与调度联合交付确认。正式 Core 续做放行属于明确保留的边界，不把其未开放单独当作本专题的完成条件。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：RecoveryService 已实现遗留扫描、终态/控制核对、恢复决定及待续做登记，管理器启动恢复已有接线；正式 Core 续做放行不在当前范围。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_13_recovery | [F_13_recovery.md](../../../feature-impl/F_20261015_jiuwenmate-request-dispatch-and-control_recovery.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_13 JiuwenMate 续做与恢复服务：实施与决策记录](../../../feature-impl/F_20261015_jiuwenmate-request-dispatch-and-control_recovery.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


## 补整理时的来源核对

### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_13_recovery.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_13_recovery.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
