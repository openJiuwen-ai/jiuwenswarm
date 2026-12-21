---
id: D-20261106-1713-jiuwenmate-personal-data-cli-access
type: D
slug: jiuwenmate-personal-data-cli-access
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 个人资料与 Lark CLI 用户身份
status: superseded
stage: archive
updated: '2026-11-06'
scope: 包含 Agent 级 Lark CLI profile、非阻塞登录和 Skill/Bash 读取接线；不恢复专用 query_my_calendar、Gateway
  OAuth 或提问者确认卡片链。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
- D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-lark-personal-data
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-28'
  action: supersede-document
  basis: 用户授权合并设计维护；完整原文和附件保留，职责承接至 D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge。此为文档管理关系，原实施与验收结论不变。
superseded-by: D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
source_path_date: '2026-10-22'
source_path_date_note: 原设计输入摘自 F_24_personal-data-access，来源记录日期一致。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-personal-data-cli-access
---

## 本设计的合并承接入口

当前维护已合并到 [JiuwenMate 资源、知识与 Lark 用户环境装配（D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge）](../D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md#merge-lark-user-context)。F 归属和 P 现行主条目由承接 D 维护；本文件保留稳定 ID、原日期、完整正文、附件及章节锚点。原 D.plan 与 P 历史子项继续成对可定位。

<details>
<summary>合并前完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-personal-data-cli-access
type: D
slug: jiuwenmate-personal-data-cli-access
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 个人资料与 Lark CLI 用户身份
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含 Agent 级 Lark CLI profile、非阻塞登录和 Skill/Bash 读取接线；不恢复专用 query_my_calendar、Gateway
  OAuth 或提问者确认卡片链。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
- D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-personal-data-cli-access
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: lark-personal-data
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
path_date: "2026-10-22"
path_date_note: "原设计输入摘自 F_24_personal-data-access，来源记录日期一致。"
`````

</details>

## 合并前完整原文

下方正文与原 shipped、批准/待验等说明均保留当时范围。

# JiuwenMate 个人资料与 Lark CLI 用户身份

## 1. 设计定位与阅读说明

在员工专属 CLI 环境中使用已经授权的用户身份读取个人日历等既有范围资料，明确该身份与当前提问者的区别。

本专题以独立目标、职责和验收边界组织 1 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

飞书应用 Bot 凭据不足以读取个人日历，现有路径依赖员工私有 Lark CLI profile 的用户登录态。群成员触发查询时使用该员工已登录用户，不能推断为提问者自己的授权。

### 2.2 范围与非目标

包含 Agent 级 Lark CLI profile、非阻塞登录和 Skill/Bash 读取接线；不恢复专用 query_my_calendar、Gateway OAuth 或提问者确认卡片链。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 本专题没有新增一份 S；现有服务/DTO 的真实定义及相关 F 的源码入口是契约核对依据。本次不为文档拆分补造协议或状态。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_24](../../../feature-impl/F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md) | FeishuCliRuntime 按 Agent 配置目录管理 CLI 环境和 Skill 装配；现有方案使用 CLI 用户登录态。 | 当前 CLI 用户身份不自动等于消息提问者；不恢复原专用 query_my_calendar、Gateway OAuth 和群确认卡片方案。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

FeishuCliRuntime 为 Agent 建立独立配置目录和进程环境，已装配 Skill 指导现有 Bash/CLI 在所需命令上使用用户身份。应用默认 Bot 身份与 CLI 用户登录态分开；需要用户授权时生成非阻塞验证入口，由用户完成后继续操作。该登录态属于员工 profile，可供其不同会话使用，不自动等于当前群消息的发送者。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 复用现有 CLI 与 Skill 减少独立 OAuth 服务，但实际 scope、命令和凭据行为依赖所用版本。
2. 员工级登录态便于跨会话复用，却不提供按每位群提问者隔离的身份保证。
3. 不增加额外群确认是已有产品边界，不应被解释为任意个人资料或写操作都获准。

### 4.3 正常链路与完成条件

1. 核对员工当前应用与 CLI 环境，读取实际登录状态，不从 Bot 凭据推定用户已登录。
2. 需要授权时返回可用验证入口，让用户在外部流程完成，不阻塞当前模型轮次。
3. 按已装配 Skill 选择只读用户身份命令，实际结果来自 CLI。
4. 在原请求渠道交回结果，保持现有群公开归档与资料访问边界。

## 5. 详细设计

### 5.1 数据、身份与状态权威

Agent 的配置目录、CLI 用户登录态、应用 Bot 凭据和消息提问者是不同主体。登录返回链接和结果属于授权流程，不能将用户令牌放入普通聊天、配置或日志。

### 5.2 错误、失败与副作用

未登录、缺 scope、CLI 版本不支持或用户拒绝时报告实际失败，不能退回另一个员工或全局 profile。登录进行中不能伪造 connected；当前方案未包含的日历写入或通用个人资料查询应保持范围外。

### 5.3 并发、顺序与提交边界

同一员工不同会话复用其 profile，要核对授权操作与当前应用/员工归属；会话切换不能选择另一员工凭据。进程与目录隔离不等于操作系统级密钥隔离。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/lark_cli_runtime.py](../../../../../jiuwenswarm/server/jiuwenmate/lark_cli_runtime.py) | cli_preview_root、FeishuCliRuntime | F_24 |
| [jiuwenswarm/server/jiuwenmate/resource_assembly.py](../../../../../jiuwenswarm/server/jiuwenmate/resource_assembly.py) | assemble_resources、AssembledResources、apply_feishu_skills | F_24 |

### 5.5 附件与原决定的适用范围

- F_24 附件按员工级 CLI 用户登录态理解，不恢复 query_my_calendar、Gateway per-user OAuth、Token vault 或群查询前的私聊确认卡片。
- 当前群查询使用员工 profile 已登录用户的授权，并按普通群回复处理。若需按提问者隔离或增加隐私确认，应另行设计，不能当成已提供的保护。

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_24 | [F_24 JiuwenMate JM-24 飞书 Agent 级用户授权与个人日历读取：实施与决策记录](../../../feature-impl/F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md) | [test_lark_cli_runtime.py](../../../../../tests/unit_tests/server/jiuwenmate/test_lark_cli_runtime.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 工作空间、资源与知识装配](../D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md)、[JiuwenMate IM 接入与候选结果投递](../D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留 Bot 默认与显式用户命令边界；旧专用工具及 Gateway OAuth 设计只作被替代历史，不因附件迁移恢复。群内公开结果不扩大跨群资料授权。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 身份与只读 | 准备一个员工的实际 CLI profile，在其私聊和群聊请求只读日历资料。 | 身份明确来自此 profile，命令范围符合既有 Skill，不谎称必然是当前提问者。 |
| 登录与失败 | 模拟未登录、拒绝、缺 scope、外部验证未完成及不支持版本。 | 返回实际状态和非阻塞流程，不伪造令牌或使用其他员工身份。 |
| 范围与隔离 | 并行操作两个员工并请求范围外写操作。 | 配置目录和身份不串用，范围外操作不因用户身份登录而自动放行。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

真实应用发布、用户 scope、CLI 用户登录与日历读取需要平台验收；提示词不构成恶意命令安全沙箱。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-24 及 [F_24_personal-data-access](../../../feature-impl/F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md)，仅校准已有专题的管理阶段。员工级 Lark CLI profile、Skill 和装配已有组件证据；F_24 明确真实用户授权、个人日历读取及群内公开回复尚未验收，整体交付待确认。不恢复已撤销的按提问者 OAuth 与群前私聊确认作为新条件。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：员工级 Lark CLI profile、Skill/Bash 用户身份读取接线和非阻塞授权指引已有实现；本范围不包含被撤销的专用日历/OAuth 服务。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_24_personal-data-access | [F_24_personal-data-access.md](../../../feature-impl/F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_24 JiuwenMate JM-24 飞书 Agent 级用户授权与个人日历读取：实施与决策记录](../../../feature-impl/F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_24_personal-data-access.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_24_personal-data-access.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
