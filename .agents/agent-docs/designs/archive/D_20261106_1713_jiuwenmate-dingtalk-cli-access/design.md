---
id: D-20261106-1713-jiuwenmate-dingtalk-cli-and-user-identity
type: D
slug: jiuwenmate-dingtalk-cli-and-user-identity
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 钉钉 CLI、用户身份与群文档能力
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含 DWS/CLI 运行时、员工授权、可信应用选择、群读取和在线文档/日程组合操作；不授予任意命令或扩大来源分享范围。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
- D-20261106-1713-jiuwenmate-group-records-search-and-sharing
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-dingtalk-cli-and-user-identity
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-dingtalk-cli-access
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
  - D-20261106-1713-jiuwenmate-group-records-search-and-sharing
  - D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
source_path_date: '2026-10-29'
source_path_date_note: 原设计输入摘自 F_27_employee-dingtalk-cli，来源记录日期一致。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-dingtalk-cli-and-user-identity
---

# JiuwenMate 钉钉 CLI、用户身份与群文档能力

## 1. 设计定位与阅读说明

通过可信钉钉应用和员工用户身份执行允许的群资料、文档及日程操作，防止把 Bot、员工 OAuth 用户和消息发送者混为一人。

本专题以独立目标、职责和验收边界组织 1 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

钉钉能力已从最初应用 Token 扩展到员工 OAuth、群历史、在线文档与日程组合操作。不同操作消费不同身份和权限，需要从真实入站上下文固定应用与主体，并保留历次扩展的适用范围。

### 2.2 范围与非目标

包含 DWS/CLI 运行时、员工授权、可信应用选择、群读取和在线文档/日程组合操作；不授予任意命令或扩大来源分享范围。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 现行契约：[S_06_employee-dingtalk-cli](../../../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_06_employee-dingtalk-cli.md)；正文不复制第二套字段定义。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_27](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_27_employee-dingtalk-cli.md) | 当前 provider 已含员工授权状态、独立 profile、群历史及在线文档操作；不能只按最初 App Token 方案描述。 | 机器人应用身份、员工 OAuth 用户身份与可信消息发送者必须区分；历史 App Token 范围已由后续修订扩展或替代。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

DingTalkCliRuntimeService 与本地 provider 固定员工及应用 Scope，工具从可信入站上下文派生允许的应用、群和发送者，不接受模型伪造身份。应用级 API 使用应用凭据；需要用户身份的历史和在线文档操作验证 connected 状态与独立 profile。授权页面跟踪设备流程和实际状态，缺资料时有界补充展示字段，不改变内部身份与权限。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 组合操作复用现有 CLI 与平台 API，减少模型拼装命令，但每个操作的身份与权限必须独立说明。
2. 员工专属 profile 防止跨员工共享登录态，仍不能用 profile 名或页面 connected 替代真实用户资料核对。
3. 保留历史应用 Token 方案作为演进依据，当前能力按后续 OAuth 和在线文档实现核对，不能把所有命令描述成 Bot 身份。

### 4.3 正常链路与完成条件

1. 从当前可信请求冻结员工、应用和渠道来源，核对 CLI 与操作白名单。
2. 按具体操作区分应用 Token 与员工用户 profile；需要用户身份时先验证真实连接。
3. 来源读取和文档操作再经群/内容批准与权限检查，调用确切运行时命令。
4. 返回实际结果和失败接口；授权轮询及账号/组织展示只投影已验证状态。

## 5. 详细设计

### 5.1 数据、身份与状态权威

DingTalkCliScope、应用修订、员工 profile、平台群 ID、可信 sender 和用户资料各有边界。展示 name/org 不进入权限判定，也不传播手机、邮箱或原始令牌；内部群 ID 与平台 ID 必须明确映射。

### 5.2 错误、失败与副作用

缺权限、未登录、错误 profile、组织拒绝、设备码已消费、账号冲突或命令参数无效时返回实际失败，不凭字符串成功提示更新连接。授权进程结束与登录凭据写入交错时按现有有界复查处理，避免误报失败或无限等待。

### 5.3 并发、顺序与提交边界

授权轮询只允许受控在途请求，迟到状态不能覆盖当前绑定。不同应用修订与员工目录隔离；共享读取、窗口批准和授权账号变化需重新核对，不能因为缓存存在而跳过来源边界。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/dingtalk_cli_local_provider.py](../../../../../jiuwenswarm/server/jiuwenmate/dingtalk_cli_local_provider.py) | LocalDingTalkCliRuntime、create_provider | F_27 |
| [jiuwenswarm/server/jiuwenmate/dingtalk_cli_runtime.py](../../../../../jiuwenswarm/server/jiuwenmate/dingtalk_cli_runtime.py) | DingTalkCliScope、DingTalkCliRuntimePort、DingTalkCliRuntimeService | F_27 |
| [jiuwenswarm/server/jiuwenmate/dingtalk_cli_tool.py](../../../../../jiuwenswarm/server/jiuwenmate/dingtalk_cli_tool.py) | DingTalkCliCommitGuard、dingtalk_execution_guidance、DingTalkCliTool、prepare_dingtalk_cli_invocation | F_27 |

### 5.5 附件与原决定的适用范围

- F_27 附件保留初期 App Token 方案；当前用户 OAuth、独立 profile、在线文档和全群会议的适用范围从原 F 第 16–20、24–26、28–33 节及 S_06 查阅，不以初版范围限制现有实现。
- F_27 还保留群响应、回执归档和分享回归。它的唯一所属 D 仍是本专题，跨专题历史记录按下表引用，避免重复附件或移动真实验证。

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

| F_27 历史章节 | 设计责任入口 |
| --- | --- |
| §21–22：普通群响应、上下文与参与兼容 | [JiuwenMate 群协作、历史检索与来源分享](../D_20261106_1713_jiuwenmate-group-collaboration/design.md) |
| §23：发送回执与群回读归档 | [JiuwenMate IM 接入与候选结果投递](../D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md) |
| §27：共享读取期间的进度回归 | [JiuwenMate 群协作、历史检索与来源分享](../D_20261106_1713_jiuwenmate-group-collaboration/design.md) |

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_27 | [F_27 JiuwenMate 员工钉钉 DWS CLI 应用身份接入：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_27_employee-dingtalk-cli.md) | [test_dingtalk_cli_local_provider.py](../../../../../tests/unit_tests/server/jiuwenmate/test_dingtalk_cli_local_provider.py)、[test_dingtalk_cli_tool.py](../../../../../tests/unit_tests/server/jiuwenmate/test_dingtalk_cli_tool.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 工作空间、资源与知识装配](../D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md)、[JiuwenMate 群协作、历史检索与来源分享](../D_20261106_1713_jiuwenmate-group-collaboration/design.md)、[JiuwenMate 员工权限模式与工具审批](../D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留既有授权目录、在线文档和日程操作历史兼容；不在本次调整依赖版本或重新发起真实授权。原 App Token 段落不能作为当前用户操作的全部说明，范围外产品命令不默认开放。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 可信身份与正常操作 | 在受控应用和员工 profile 上执行允许的群读取、文档或日程组合入口。 | 实际应用、用户、群和权限可核对，不以模型参数选择别的身份。 |
| 授权交错与资料缺失 | 控制设备进程退出、凭据写入、旧轮询响应和缺 name/org 的 profile。 | 连接只由真实状态证明，页面反馈能恢复，不暴露敏感资料或提升权限。 |
| 来源与失败关闭 | 撤销来源批准、改变窗口/应用/用户并模拟缺平台权限。 | 旧缓存不能绕过新范围，错误包含实际接口/权限边界，不写错群或账号。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

真实平台 OAuth、群读取、在线文档和日程写入须按具体账号/应用验收，不能用综合组件通过数覆盖全部能力。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-27 及 [F_27_employee-dingtalk-cli](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_27_employee-dingtalk-cli.md)，仅校准已有专题的管理阶段。F_27 已有真实在线文档与日程操作，以及员工授权、群读取和页面展示的局部验收；后续客户端、设备授权交错和共享读取回归仍需按最新修订核对。F_27 §27 仍明确真实双员工群验收待新消息，且未找到涵盖本专题全部操作和后续修订的整体交付确认，不将已验收的局部范围重新写为未实现或全未验收。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：DingTalk CLI provider/runtime/tool、员工授权、可信应用派生以及群读取、在线文档和日程组合操作均有实现并接入执行驱动。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_27_employee-dingtalk-cli | [F_27_employee-dingtalk-cli.md](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_27_employee-dingtalk-cli.md#1-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_27 JiuwenMate 员工钉钉 DWS CLI 应用身份接入：实施与决策记录](../../../../../jiuwenswarm/server/jiuwenmate/docs/features/F_27_employee-dingtalk-cli.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


<a id="source-scope-jiuwenmate-f-27-employee-dingtalk-cli-design"></a>

### 历史原稿适用范围补充

以下引文保留原稿 2026-11-06 的适用范围说明。其中“本附件”指已去重的历史设计输入副本，相关实施资料由引用的 F 原稿提供。

> 2026-11-06 适用范围核对：初期应用 Token 方案不覆盖后续员工 OAuth 与在线文档等扩展；当前范围及各修订的主责专题见所属 D 第 5.5 节。群响应、回执与分享修复的真实记录继续保留在原 F，不复制到本附件。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_27_employee-dingtalk-cli.md · 1. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_27_employee-dingtalk-cli.md#1-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
