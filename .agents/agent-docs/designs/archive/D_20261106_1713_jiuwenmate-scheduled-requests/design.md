---
id: D-20261106-1713-jiuwenmate-scheduled-requests
type: D
slug: jiuwenmate-scheduled-requests
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 定时任务与到期请求派发
status: superseded
stage: archive
updated: '2026-11-06'
scope: 包含计划 CRUD、到期计算、扫描、发生记录和管理页面接线；不迁移个人版 cron，也不新增另一套 Core 执行链。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- D-20261106-1713-jiuwenmate-web-private-conversations
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-30'
  action: supersede-document
  basis: 用户授权继续合并；定时发生与请求受理由 D-20261106-1713-jiuwenmate-request-dispatch-and-control 统一维护，原正文、日期及验收条件完整保留。
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
  - D-20261106-1713-jiuwenmate-request-dispatch-and-control
  - D-20261106-1713-jiuwenmate-web-private-conversations
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
superseded-by: D-20261106-1713-jiuwenmate-request-dispatch-and-control
path_topic: jiuwenmate-scheduled-requests
source_path_date: '2026-10-17'
source_path_date_note: 原设计输入摘自 F_19_scheduled-requests，来源记录日期一致。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-scheduled-requests
---

## 定时来源的合并承接入口

现行设计维护已合并到 [JiuwenMate 请求产生、执行与恢复运行时（D-20261106-1713-jiuwenmate-request-dispatch-and-control）](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md#merge-scheduled-intake)。本 D 的稳定 ID、原日期、正文、附件和锚点保留，原 D.plan 继续定位 P 中的历史子项。原实现及验收结论按其原版本和范围解释。

<details>
<summary>定时任务 D 合并前完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-scheduled-requests
type: D
slug: jiuwenmate-scheduled-requests
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 定时任务与到期请求派发
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含计划 CRUD、到期计算、扫描、发生记录和管理页面接线；不迁移个人版 cron，也不新增另一套 Core 执行链。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- D-20261106-1713-jiuwenmate-web-private-conversations
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-scheduled-requests
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
path_date: "2026-10-17"
path_date_note: "原设计输入摘自 F_19_scheduled-requests，来源记录日期一致。"
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
  - D-20261106-1713-jiuwenmate-request-dispatch-and-control
  - D-20261106-1713-jiuwenmate-web-private-conversations
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
`````

</details>

## 定时任务 D 合并前完整原文

以下保留原设计全部内容与证据。

# JiuwenMate 定时任务与到期请求派发

## 1. 设计定位与阅读说明

将员工的持久化定时安排转换为可追溯的普通 Request，避免重启补发重复和把派发成功当成任务完成。

本专题以独立目标、职责和验收边界组织 1 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

计划到期、手动立即运行和重启扫描可能交错。同一发生点须沿普通请求入口受理并保留来源，计划的下一发生时间与实际执行结果分别维护，避免把扫描完成显示为工作完成。

### 2.2 范围与非目标

包含计划 CRUD、到期计算、扫描、发生记录和管理页面接线；不迁移个人版 cron，也不新增另一套 Core 执行链。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 本专题没有新增一份 S；现有服务/DTO 的真实定义及相关 F 的源码入口是契约核对依据。本次不为文档拆分补造协议或状态。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_19](../../../feature-impl/F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md) | ScheduleService 与 ScheduleStore 提供计划管理、到期扫描和请求派发入口。 | 到期派发不等于真实模型完成或渠道送达；界面目标与原浏览器未验收项继续区分。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

ScheduleStore 保存员工计划及发生记录，ScheduleService 使用可控时间计算下一发生点。到期时通过与普通请求相同的宿主受理/调度入口创建 scheduled 请求，保留计划与发生来源；派发和执行历史分别记录。启停、员工未发布及删除等条件在扫描和管理操作中核对，单轮追赶有界而非无限补发。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 复用普通受理与预算路径保持行为一致，但计划触发不能绕过当前发布状态和 Core 门禁。
2. 有界补发保护扫描公平性，较长停机需要多轮追赶，不能承诺一次扫描立即补齐全部任务。
3. 计划、发生和实际执行分开，增加状态展示但避免以到期或排队代表业务成功。

### 4.3 正常链路与完成条件

1. 验证员工与计划字段，持久化安排，页面显示保存后的真实计划。
2. 扫描已到期且允许运行的计划，计算发生身份并检查既有发生记录。
3. 经普通受理路径提交请求，保存发生与下一时间，后续由 SessionScheduler 执行。
4. 查询实际执行历史、启停或删除计划；删除员工沿相同清理入口删除相关安排。

## 5. 详细设计

### 5.1 数据、身份与状态权威

ScheduledPlan、发生身份、Request 来源与历史执行结果属于不同记录。客户端展示的 cron/周期文本不能替代服务端计算时间；平台投递目的地必须来自受理快照。

### 5.2 错误、失败与副作用

非法时间或计划字段拒绝保存；未发布、停用及删除员工不能继续派发。扫描或受理失败保留可核对结果，不先把计划记为业务成功；页面失败不能自动制造重复请求。

### 5.3 并发、顺序与提交边界

扫描、用户立即运行和重启补发可能交错，发生身份与持久化记录用于避免重复。计划保存和模型执行不是一个事务；重复检查仍应依据当前数据库事实。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/scheduled_requests.py](../../../../../jiuwenswarm/server/jiuwenmate/scheduled_requests.py) | ScheduleStore、ScheduleService、ScheduledPlan、source_of | F_19 |
| [jiuwenswarm/server/jiuwenmate/web_adapter.py](../../../../../jiuwenswarm/server/jiuwenmate/web_adapter.py) | configured_model_catalog、StreamPublisher、JiuwenMateWebAdapter | F_19 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_19 | [F_19 JiuwenMate 定时任务：实施与决策记录](../../../feature-impl/F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md) | [test_scheduled_requests.py](../../../../../tests/unit_tests/server/jiuwenmate/test_scheduled_requests.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 员工配置发布与连接身份](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md)、[JiuwenMate 请求受理、会话调度与执行控制](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md)、[JiuwenMate Web 私聊会话与历史交互](../D_20261106_1713_jiuwenmate-web-workbench/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留既有 cron 兼容与后续设计稿的页面范围，是否已验收以 F 为准。个人版 cron 数据不因新专题被搬迁，飞书定时投递不被隐含纳入承诺。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 到期与重启 | 用可控时钟使计划到期，重开本地数据库并重复扫描。 | 同一发生点不会产生重复业务请求，来源与下一发生时间可核对。 |
| 启停与删除 | 交错停用、未发布、立即运行及删除员工。 | 不向无效员工继续派发，已受理请求与未来计划分别处理。 |
| 界面与业务结果 | 在真实管理页保存/编辑安排，延迟或失败下游执行。 | 页面与持久化计划一致，排队或派发不显示为任务已经完成。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

真实模型、浏览器端完整交互和渠道送达仍按各自边界验收；单轮补发上限不是永久遗漏保证。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-19 及 [F_19_scheduled-requests](../../../feature-impl/F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md)，仅校准已有专题的管理阶段。计划保存、到期扫描和普通请求派发已有本地数据库与可控时钟证据；F_19 和计划仍保留运行中浏览器及真实模型执行验收未完成的结论，不能仅以到期派发通过标记整体交付。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：ScheduleStore/Service 已实现计划管理、发生计算、扫描和普通请求受理；Web 对话框、计划面板和历史查看已有接线。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_19_scheduled-requests | [F_19_scheduled-requests.md](../../../feature-impl/F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_19 JiuwenMate 定时任务：实施与决策记录](../../../feature-impl/F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_19_scheduled-requests.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_19_scheduled-requests.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
