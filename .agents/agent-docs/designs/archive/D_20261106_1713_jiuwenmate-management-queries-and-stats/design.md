---
id: D-20261106-1713-jiuwenmate-management-observability
type: D
slug: jiuwenmate-management-observability
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 管理查询与执行统计
status: superseded
stage: archive
updated: '2026-11-06'
scope: 包含 ActivityQuery、ChannelRecords、时长/任务/Token 和渠道/标题投影；不新增执行事件、预算账本或模型计量机制。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-management-observability
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-management-queries-and-stats
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-28'
  action: supersede-document
  basis: 用户授权合并设计维护；完整原文和附件保留，职责承接至 D-20261106-1713-jiuwenmate-web-private-conversations。此为文档管理关系，原实施与验收结论不变。
superseded-by: D-20261106-1713-jiuwenmate-web-private-conversations
source_path_date: '2026-10-16'
source_path_date_note: 原设计输入摘自 F_16_management-query，来源记录日期一致。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-management-observability
---

## 本设计的合并承接入口

当前维护已合并到 [JiuwenMate Web 会话工作台与管理观测（D-20261106-1713-jiuwenmate-web-private-conversations）](../D_20261106_1713_jiuwenmate-web-workbench/design.md#merge-management-projection)。F 归属和 P 现行主条目由承接 D 维护；本文件保留稳定 ID、原日期、完整正文、附件及章节锚点。原 D.plan 与 P 历史子项继续成对可定位。

<details>
<summary>合并前完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-management-observability
type: D
slug: jiuwenmate-management-observability
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 管理查询与执行统计
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含 ActivityQuery、ChannelRecords、时长/任务/Token 和渠道/标题投影；不新增执行事件、预算账本或模型计量机制。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-management-observability
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: management-queries-and-stats
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
path_date: "2026-10-16"
path_date_note: "原设计输入摘自 F_16_management-query，来源记录日期一致。"
`````

</details>

## 合并前完整原文

下方正文与原 shipped、批准/待验等说明均保留当时范围。

# JiuwenMate 管理查询与执行统计

## 1. 设计定位与阅读说明

从已保存请求、事件和渠道记录派生可解释的办公室活动与执行历史，不让统计视图变成任务状态权威。

本专题以独立目标、职责和验收边界组织 1 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

管理页从 Request、Execution、事件及渠道事实派生活动、标题和统计。短任务、同会话多请求、迟到事件与旧响应缺字段会影响展示，需要说明取值来源及降级口径。

### 2.2 范围与非目标

包含 ActivityQuery、ChannelRecords、时长/任务/Token 和渠道/标题投影；不新增执行事件、预算账本或模型计量机制。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 本专题没有新增一份 S；现有服务/DTO 的真实定义及相关 F 的源码入口是契约核对依据。本次不为文档拆分补造协议或状态。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_16](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_16_management-query.md) | ActivityQuery 与 ChannelRecords 组装管理统计、渠道及执行历史视图。 | 这些是已保存事件的派生视图，不作为执行状态权威；历史修订中的统计口径继续保留。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

查询按命名空间和员工限定读取持久化事实，ActivityQuery 组装活动维度，ChannelRecords 投影消息与执行轨迹。每个 Request 的标题优先依据自身输入，不仅使用共享会话标题；时段活动可使用任务数而不只向下取整的分钟。渠道统计按实际 IM 平台聚合，Web 与群会话内部类型不被错误当作独立 IM 平台。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 从已有事实派生避免维护第二套执行台账，但会受迟到事件和数据完整性影响。
2. 任务数与分钟分别表示活动和时长，不用取整后的零分钟推断没有执行。
3. 按 Request 标题与实际平台归属减少误导，代价是要保留旧响应缺字段的展示兼容。

### 4.3 正常链路与完成条件

1. 校验查询范围和时间区间，从已保存事实读取请求、事件和渠道数据。
2. 按每条请求及真实平台归属组装标题、活动与渠道维度。
3. 输出稳定的查询响应供办公室和详情视图消费，保留未知或缺省的实际含义。
4. 前端只展示派生结果；控制、恢复及预算判断仍读取各自权威记录。

## 5. 详细设计

### 5.1 数据、身份与状态权威

活动卡片、热力格、标题、渠道数与轨迹都是投影。Request 输入、事件时间、模型使用回报与平台归属是不同来源，不能以统计 Token 反向确认预算结算或账单。

### 5.2 错误、失败与副作用

错误范围、不可读记录或缺少平台名称应明确处理，不使用别的员工数据补齐。短任务和缺字段不能被当作无任务；没有群名时展示可解释标识，不伪造名称。

### 5.3 并发、顺序与提交边界

查询只读已保存视图，事件迟到会改变之后的查询结果，不承诺跨所有表的实时全局快照。分页和时间边界要防止重复或漏计，刷新不触发任务执行。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/activity_query.py](../../../../../jiuwenswarm/server/jiuwenmate/activity_query.py) | assemble_activity、ActivityQuery | F_16 |
| [jiuwenswarm/server/jiuwenmate/channel_records.py](../../../../../jiuwenswarm/server/jiuwenmate/channel_records.py) | trace_rows、present_sender、ChannelRecords | F_16 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_16 | [F_16 JiuwenMate 管理查询：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_16_management-query.md) | [test_management_query.py](../../../../../tests/unit_tests/server/jiuwenmate/test_management_query.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate Core 宿主契约适配](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md)、[JiuwenMate 请求受理、会话调度与执行控制](../D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留旧响应字段缺失时的降级，原历史统计修订继续在 F 中可见。新增设计专题不改数据库或前端 API，不能用新口径抹去旧版本执行证据。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 多任务与短任务 | 构造同一会话多个 Request、短于一分钟的任务和不同 IM 平台会话。 | 标题、活动和渠道按实际事实派生，短任务不因分钟取整丢失活动。 |
| 迟到与缺字段 | 延迟事件入库，移除旧响应的任务数或展示名称。 | 降级可解释且不伪造结果，后续查询可反映新增事实。 |
| 隔离与只读 | 查询不同 namespace/员工并观察数据库和调度状态。 | 不跨范围暴露记录，也不因管理查询写入业务状态或触发任务。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

统计完整性受原事件与平台资料完整性限制；管理视图不能替代生产账单、执行结局或平台送达证明。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-16 及 [F_16_management-query](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_16_management-query.md)，仅校准已有专题的管理阶段。活动、渠道、标题和短任务统计已有实现及定向证据；F_16 和计划仍为进行中，没有该管理视图专题的整体交付确认。任务中心已明确排除，不把它作为本次未归档的理由。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：ActivityQuery 与 ChannelRecords 已实现活动、渠道、标题和短任务投影，Web 管理入口已调用对应查询。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_16_management-query | [F_16_management-query.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_16_management-query.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_16 JiuwenMate 管理查询：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_16_management-query.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_16_management-query.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_16_management-query.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
