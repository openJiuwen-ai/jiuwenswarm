---
id: D-20261106-1713-jiuwenmate-agent-mail-runtime
type: D
slug: jiuwenmate-agent-mail-runtime
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 员工 Agent Mail 授权与邮件工具
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含本地 provider、OAuth 操作生命周期、邮箱映射、邮件工具门控与员工删除清理；不保证第三方 Keychain 的隔离或真实邮件投递。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-agent-mail-runtime
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-agent-mail
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
  - D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
source_path_date: '2026-10-23'
source_path_date_note: 依据 JiuwenSwarm 原提交 44baae50c 同次新增的 F_25_agent-mail.md 和开发计划 JM-25 条目。计划明确记载 2026-10-23 改为无 Docker 的本地 CLI 运行时，并链接该原方案；本专题仅归集
  F_25，日期保留到日。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-agent-mail-runtime
---

# JiuwenMate 员工 Agent Mail 授权与邮件工具

## 1. 设计定位与阅读说明

为每个员工提供隔离的本地邮件 CLI 环境和可恢复的授权状态，只在真实连接成立后开放允许的邮件操作。

本专题以独立目标、职责和验收边界组织 1 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

员工邮件连接涉及本地 CLI、异步 OAuth、实际邮箱资料与页面轮询。授权窗口结束或页面显示 connected 都不足以证明连接有效，运行时须核对真实状态并保持目录与员工归属。

### 2.2 范围与非目标

包含本地 provider、OAuth 操作生命周期、邮箱映射、邮件工具门控与员工删除清理；不保证第三方 Keychain 的隔离或真实邮件投递。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 本专题没有新增一份 S；现有服务/DTO 的真实定义及相关 F 的源码入口是契约核对依据。本次不为文档拆分补造协议或状态。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_25](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_25_agent-mail.md) | 本地 Agent Mail provider、运行时服务和工具提供员工级 CLI 环境、授权状态及邮件操作入口。 | 目录与进程隔离不代表操作系统 Keychain 已按员工隔离；真实邮箱授权及写操作不能凭组件测试宣称通过。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

LocalAgentMailRuntime 使用固定版本 CLI，在按 namespace/agent 派生的私有目录内运行，并固定相关环境和 AGENTLY_WORKSPACE。授权进程后台执行，返回外部验证 URL；运行时服务核对实际 auth status 与邮箱资料后才设为 connected。工具仅在当前员工连接有效时装配或执行，将有限操作映射为固定参数，并按现有规则处理二次确认与删除语义。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 本地固定版本 CLI 避免依赖 Docker 与全局安装，但仍依赖 Node/npm、第三方授权和凭据行为。
2. 目录和进程按员工隔离，不能据此声称 OS Keychain 一定按员工隔离。
3. 连接判断同时验证状态与资料，增加查询成本但避免只凭成功文案判断授权。

### 4.3 正常链路与完成条件

1. 为员工绑定私有目录和稳定工作区，检查缓存 CLI 或按固定版本获取运行入口。
2. 启动、轮询或取消授权，窗口关闭与超时必须最终终止遗留操作。
3. 验证登录状态和邮箱资料，再维护邮箱归属映射并开放允许操作。
4. 执行工具后保留实际结果；断开、邮箱转绑或删除员工沿既有状态和目录清理规则处理。

## 5. 详细设计

### 5.1 数据、身份与状态权威

员工 Scope、授权 operation、连接状态、邮箱地址归属和工具请求是不同记录。私有目录派生、缓存、OAuth 进程及固定 workspace 必须一致，邮箱转绑不能仅改页面状态。

### 5.2 错误、失败与副作用

缺运行时、授权过期、关闭窗口、无效轮询 ID 或邮箱查询失败都应回到真实可解释状态。未知工具操作拒绝；工具说明要求仅在用户明确请求时写入；CLI 写命令按现有二次确认规则处理，这不等于程序已经验证自然语言授权意图，删除仅按当前受支持语义，不开放不可逆永久删除。

### 5.3 并发、顺序与提交边界

授权、状态查询、断开与页面轮询可交错；旧操作响应不能覆盖较新的连接状态。邮箱转绑与员工删除须处理原映射和遗留进程，外部服务令牌吊销不与本地事务构成原子操作。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/agent_mail_local_provider.py](../../../../../jiuwenswarm/server/jiuwenmate/agent_mail_local_provider.py) | LocalAgentMailRuntime、create_provider | F_25 |
| [jiuwenswarm/server/jiuwenmate/agent_mail_runtime.py](../../../../../jiuwenswarm/server/jiuwenmate/agent_mail_runtime.py) | AgentMailScope、AgentMailRuntimeStore、AgentMailRuntimeService | F_25 |
| [jiuwenswarm/server/jiuwenmate/agent_mail_tool.py](../../../../../jiuwenswarm/server/jiuwenmate/agent_mail_tool.py) | AgentMailTool、prepare_agent_mail_invocation、build_agent_mail_tool | F_25 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_25 | [F_25 JiuwenMate 员工 Agent Mail 本地接入：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_25_agent-mail.md) | [test_agent_mail_local_provider.py](../../../../../tests/unit_tests/server/jiuwenmate/test_agent_mail_local_provider.py)、[test_agent_mail_runtime.py](../../../../../tests/unit_tests/server/jiuwenmate/test_agent_mail_runtime.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 员工配置发布与连接身份](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md)、[JiuwenMate 工作空间、资源与知识装配](../D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md)、[JiuwenMate 员工权限模式与工具审批](../D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留历史目录/workspace 兼容与固定 CLI 版本规则，不在本次升级依赖。旧 Docker 方案只保留来源；已有员工连接不能因专题拆分被重新授权或清空。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 真实连接门控 | 用隔离目录和可控 CLI 返回执行授权、status 和邮箱资料核对。 | 两类核对都成立才为 connected，未连接时工具不能越过门控。 |
| 取消与交错 | 交错授权完成、窗口关闭、轮询失效、断开和旧响应返回。 | 遗留进程可结清，旧响应不把已连接状态回退或把失败伪装成功。 |
| 转绑与操作边界 | 对两个员工转绑同一邮箱并测试允许/未知写操作及删除员工。 | 映射和目录归属可追溯，未知操作拒绝，真实邮件写入另行验收。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

真实 OAuth、跨邮箱/员工授权、邮件读写和 OS Keychain 行为须用受控账号另行验收。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-25 及 [F_25_agent-mail](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_25_agent-mail.md)，仅校准已有专题的管理阶段。本地 CLI、授权状态、邮箱资料核对及工具已有实现和本地验证；F_25 明确腾讯 OAuth 与真实邮箱读写待人工验收，尚无整个专题的交付确认。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：本地 provider、OAuth 生命周期、邮箱映射和邮件工具门控均有实现，已由 AgentManager 与 ExecutionDriver 接线。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_25_agent-mail | [F_25_agent-mail.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_25_agent-mail.md#%E8%83%8C%E6%99%AF%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_25 JiuwenMate 员工 Agent Mail 本地接入：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_25_agent-mail.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_25_agent-mail.md · 背景与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_25_agent-mail.md#%E8%83%8C%E6%99%AF%E4%B8%8E%E8%8C%83%E5%9B%B4)。
