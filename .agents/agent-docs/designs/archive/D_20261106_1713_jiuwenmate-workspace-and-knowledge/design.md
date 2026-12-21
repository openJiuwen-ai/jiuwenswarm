---
id: D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
type: D
slug: jiuwenmate-workspace-resources-and-knowledge
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 资源、知识与 Lark 用户环境装配
status: shipped
stage: archive
updated: '2026-11-06'
scope: JiuwenMate 资源、知识与 Lark 用户环境装配；合并说明承接原各设计的独立机制、失败边界及验收范围。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-request-dispatch-and-control
- agent-core/D-20261106-1713-persistent-agent-workspace-and-tool-effects
- agent-core/D-20261106-1641-persistent-agent-execution-and-context
- D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
plan: ../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: jiuwenmate-workspace-and-knowledge
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
- date: '2026-11-28'
  action: merge-documents
  basis: 用户授权合理合并 JiuwenMate D；维护范围承接 D-20261106-1713-jiuwenmate-personal-data-cli-access。日期仅为文档管理操作，原归档、实施及验收依据分别保留。
supersedes:
- D-20261106-1713-jiuwenmate-personal-data-cli-access
related_history:
- date: '2026-11-30'
  action: merge-design-references
  previous:
  - D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
  - D-20261106-1641-jiuwenmate-persistent-agent-host-integration
  - agent-core/D-20261106-1713-persistent-agent-workspace-and-tool-effects
  - agent-core/D-20261106-1641-persistent-agent-execution-and-context
  - D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
  basis: 宿主契约合并到请求执行运行时，当前关联改指承接 D，原 related 列表完整保留。
source_path_date: null
source_path_date_note: 原设计输入 F_14_workspace-read、F_22_employee-knowledge 未提供唯一原日期。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
---

# JiuwenMate 资源、知识与 Lark 用户环境装配

## 合并依据与阅读入口

本次按用户授权合并设计维护范围，沿用 D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge，承接 [JiuwenMate 个人资料与 Lark CLI 用户身份（D-20261106-1713-jiuwenmate-personal-data-cli-access）](../D_20261106_1713_jiuwenmate-lark-personal-data/design.md)。旧 D 保留全文、历史元数据、原锚点和附件，并以 superseded 双向定位本文。原 shipped 仅沿用双方各自既有归档范围，合并不新增批准、交付或整体验收结果。

计划子项 JM-14、JM-22、JM-24 保留原编号、负责人、状态和证据；现行主条目由承接 D 维护，旧主条目作为历史子项入口。2026-11-28 只记录文档管理，文件名按原记录精度；来源日期不一致的合并范围省略后缀。

## 合并后的总体方案与职责

本专题统一维护员工资源发布与执行访问环境的装配。Lark profile、Feishu Skill 和 Bash 接线直接参与同一资源装配链，个人日历只读是已有用户身份消费场景。原个人资料 D 的登录生命周期、身份区分、失败与群回复边界纳入本节，完整原稿及附件保留。

```mermaid
flowchart LR
    A[选择已安装资源与已发布知识] --> B[核对来源并生成发布快照]
    B --> C[固定 Request 的资源和 Access]
    C --> D[工作空间及 Session 路径策略]
    C --> E[员工私有 CLI profile / Bash / Skill]
    E --> F[缺授权时返回非阻塞验证入口]
    F --> G[授权后显式用户身份只读查询]
    E --> G
    G --> H[原请求渠道回复 / 既有群归档与搜索规则]
```

### 资源、内容和凭据的状态权威

| 对象 | 权威及范围 | 消费约束 |
|---|---|---|
| 发布资源与 knowledge_root | ConfigSnapshot 指向副本和声明 | 原页面变动不自动改已受理请求，副本不是不可变文件系统快照 |
| 工作空间权限 | HostWorkspaceAccess、Core 路径策略 | 核对 startup_scope、source_scope、模式与 Session，提示词不能代替授权 |
| Lark 用户登录态 | 员工私有 CLI profile 与实际命令结果 | 员工跨会话复用，不按群提问者自动隔离，不选其他员工或全局 profile |
| 应用 Bot、OAuth 用户、消息发送者 | 各自独立的可信来源 | Bot 凭据不证明用户授权，登录不赋予任意资料或写操作权限 |

<a id="merge-lark-user-context"></a>
### Lark 用户环境与资料读取的统一机制

发布阶段核对资源、普通知识文件与允许根，assemble_resources/apply_feishu_skills 生成资源声明；调用使用员工独立 CLI 环境和现有 Bash。需要用户身份的日历只读命令显式选择用户身份，应用默认 Bot 路径独立核对。

缺登录、scope 不足、CLI 不支持或用户拒绝时返回实际授权入口或错误。登录进行中不伪造 connected，不回退到其他员工、全局 profile 或 Bot 代查。当前应用变化、解绑、清理及并发会话必须重新核对员工与目录归属。进程和目录分离不保证 OS Keychain 隔离。

同员工的私聊和群聊复用其 profile。群查询直接原群公开回复，继续遵守公共记录和跨群来源分享规则；原方案没有按提问者隔离或额外群确认。旧 query_my_calendar、Gateway per-user OAuth、Token vault 和私聊确认卡片的撤销理由及历史边界保存在原稿与附件，不能因合并重新引入。

两组取舍同时保持：资源副本带来版本、清理与可见性责任；复用 CLI/Skill 减少独立 OAuth 服务，但依赖实际 CLI 版本、scope 和凭据行为。知识路径策略、CLI 环境、普通工具审批和群来源分享授权各有权威，不能相互替代。

### 实施、兼容与整体验收

F_14、F_22、F_24 分别保留办公目录/资源、知识副本、用户资料接线的证据。联合条件覆盖发布失败无半成品、员工/Session 隔离、实际读取分支、Bot 与用户身份分离、缺登录/缺 scope/拒绝/失败、跨会话凭据生命周期，以及私聊/群公开回复、归档与搜索闭环。原各 D 第 8 节及 JM-14/JM-22/JM-24 条件仍按原范围使用，真实登录、日历和群链路继续保留原待验范围。

## 当前实施与原稿导航

- [F_20261022_jiuwenmate_workspace-and-knowledge_auth-and-calendar.md](../../../feature-impl/F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md)
- [F_20261017_jiuwenmate_workspace-and-knowledge_knowledge-selection.md](../../../feature-impl/F_20261017_jiuwenmate-workspace-and-knowledge_employee-knowledge.md)
- [F_20261015_jiuwenmate_workspace-and-knowledge_office-files.md](../../../feature-impl/F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md)

- [被承接 D 的完整原文与附件](../D_20261106_1713_jiuwenmate-lark-personal-data/design.md)
- [原附件 jiuwenmate-f-24-personal-data-access-design.md](../../../feature-impl/F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)

<details>
<summary>承接 D 合并前完整元数据</summary>

`````yaml
id: D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
type: D
slug: jiuwenmate-workspace-resources-and-knowledge
author: henry hu
created: '2026-11-06'
reviewers: []
title: JiuwenMate 工作空间、资源与知识装配
status: shipped
stage: archive
updated: '2026-11-06'
scope: 包含资源选择、发布装配、知识内容副本、HostWorkspaceAccess、Bash 与相对路径工具接线；不接入 Core KnowledgePort
  或提供恶意命令 OS 沙箱。
domain: core
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/web/frontend/src/features/jiuwenmate
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1641-jiuwenmate-persistent-agent-host-integration
- agent-core/D-20261106-1713-persistent-agent-workspace-and-tool-effects
- agent-core/D-20261106-1641-persistent-agent-execution-and-context
plan: ../../../development-plans/P_jiuwenmate_development-plan_20261029.md#plan-D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
files: []
archived-date: null
legacy_plan: ../../../implementation-records/jiuwenmate-development-plan.md
path_topic: workspace-and-knowledge
lifecycle_history:
- date: '2026-11-07'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
path_date: null
path_date_note: "原设计输入 F_14_workspace-read、F_22_employee-knowledge 未提供唯一原日期。"
`````

</details>

## 承接 D 合并前完整原文

以下保留全部原文、锚点及原日期；原范围排除和旧标题按当时版本解释，当前共同边界以本文合并章节及原稿对应关系为准。

# JiuwenMate 工作空间、资源与知识装配

## 1. 设计定位与阅读说明

让员工发布版本精确决定可用 Skill、插件、连接器和知识副本，并将宿主授权范围落实到每次 Request 的工作空间访问。

本专题以独立目标、职责和验收边界组织 2 个历史实施单元。正文说明机制和通过条件；附件保存原方案输入，F 保存实际实施、真实确认、验证结果及偏差。本文为历史方案的补整理资产，生命周期按第 10 节的既有实施与交付依据校准；不追认缺失的历史审批或验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

员工选择的资源只有经过发布装配才能进入运行配置。知识副本版本、渠道能力和工作空间授权分别生效：发布时复制了某版本，不意味着所有读取分支都只允许该版本目录。

### 2.2 范围与非目标

包含资源选择、发布装配、知识内容副本、HostWorkspaceAccess、Bash 与相对路径工具接线；不接入 Core KnowledgePort 或提供恶意命令 OS 沙箱。

本次拆分不更改运行代码、持久化结构或公开 API，也不追认真实平台或生产部署已经完成联合验收。原 PA/JM 验收编号和证据继续从相关 F 与附件定位。

## 3. 设计约束、假设与待决问题

- 模块依据：[概览](../../../architecture/jiuwenmate/overview.md)、[架构](../../../architecture/jiuwenmate/architecture.md)。以已核实代码和当前 S 校准设计，不用旧方案覆盖现行接口。
- 宿主负责提供 workspace、资源和知识端口，工具约束与文件副作用边界见[对应 Core D](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-workspace-and-tool-effects/design.md)。
- 第 5 节源码映射和下表是设计输入，不是本次运行测试报告；所有原执行结果仍在 F，未知环境与平台条件不能由替身结果补齐。

| 实施单元 | 当前代码输入 | 适用边界 |
| --- | --- | --- |
| [F_14](../../../feature-impl/F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md) | HostWorkspaceAccess、assemble_resources 和 Bash 运行时负责宿主读写范围、资源装配与工具接线。 | 资源副本、工作空间根、命令执行及权限模式分别生效；提示词不是系统级隔离。 |
| [F_22](../../../feature-impl/F_20261017_jiuwenmate-workspace-and-knowledge_employee-knowledge.md) | 发布装配复制所选知识页面并保存 knowledge_root；仅知识授权分支限定到该版本目录，通用 workspace_read 分支按工作空间授权范围读取。 | 这是宿主发布副本能力，不是 Core KnowledgePort 接入；Core 的 PA-13 知识导航仍拒绝。 |

## 4. 总体方案与设计取舍

### 4.1 机制与责任

资源目录先核对已安装或已发布的选择，assemble_resources 把有效资源装入发布配置。所选知识页面按内容摘要复制到员工办公目录，ConfigSnapshot 保存相对 knowledge_root；Request 固定发布快照。HostWorkspaceAccess 根据本次渠道、权限模式和 Session 给出读写范围，Bash/CLI 与相对路径工具沿各自接线使用这些边界，不能把提示词当成授权后端。

### 4.2 选择、依据与代价

以下整理现有代码和历史方案体现的取舍，不声称本次重新评估或批准了新的候选。原文中真实讨论过的替代方案保留在附件；未记录的候选不补造。

1. 按发布版本复制知识使请求可重复读取，但产生副本保留和清理责任，不能自动同步原页面修改。
2. 统一资源装配避免每个入口临时选择能力，代价是未发布变化不能立即影响已有请求。
3. 工作空间授权与 Bash 环境分别维护，可复用现有工具，但不能宣称系统级隔离或跨命令自动来源批准。

### 4.3 正常链路与完成条件

1. 管理端保存资源名称，发布时核对真实来源、普通文件及允许目录。
2. 复制所选知识到内容摘要目录，保存该发布版本的知识根与工具声明。
3. 受理请求时冻结配置与 Access，构造工作空间和当前 Session 产物/导入路径。
4. 实际读写由宿主 Scope 与 Core 路径策略核验，当前发布副本以外的内容不因旧目录存在而授权。

## 5. 详细设计

### 5.1 数据、身份与状态权威

ResourceCatalog/AssembledResources 表达已核实资源，ConfigSnapshot.knowledge_root 是发布副本范围，Request Access 决定本次渠道能力；文件内容摘要不提供授权，Session 目录不构成新业务身份。

#### 当前读取分支与副本边界

以下分支沿用 [HostWorkspaceAccess.read_scope](../../../../../jiuwenswarm/server/jiuwenmate/ports/workspace_access.py)，能力须同时存在于 startup_scope 与 source_scope。

| 前提 | 实际读取范围 |
| --- | --- |
| 有 workspace_read，且 full_access、未强制 Session 边界 | host_wide 主机路径分支；仍受进程 OS 权限约束。 |
| 有 workspace_read，未满足上述 host_wide 条件 | 员工共享资源根和当前 Session 目录；不会再以 knowledge_root 将该分支缩窄到单个版本。 |
| 无 workspace_read，有 workspace_knowledge_read 且知识副本根有效 | 仅该发布版本的 knowledge_root，不提供当前 Session 目录。 |
| 上述条件均不满足 | forbidden。 |

当前 [飞书入站](../../../../../jiuwenswarm/server/jiuwenmate/feishu_group_fanout.py) 为群聊和私聊授予 workspace_read，私聊另授予 workspace_knowledge_read；[钉钉私聊入站](../../../../../jiuwenswarm/server/jiuwenmate/dingtalk_inbound.py) 也包含两者。因此不能从 F_22 历史限制推断当前飞书私聊只能读一份知识副本。发布快照固定的是副本位置与资源声明，通用读取分支不保证旧副本目录对其他版本不可见；代码没有把副本做成不可变文件系统快照。

### 5.2 错误、失败与副作用

不存在资源、父目录或符号链接来源拒绝发布；知识根与已校验 Spec 不符时拒绝重载。某渠道没有对应读写权时不能靠工具名称或提示文本放行；资源装配部分失败不生成半可运行发布版本。

### 5.3 并发、顺序与提交边界

发布快照与已受理请求固定，后续原页面发布不自动替换本请求指向的内容摘要目录；这不提供对副本文件被授权写入或外部改动的冻结保证。Session 产物和其他 Session 私有目录分离；复制、配置保存与外部 CLI 安装不描述为同一个事务。

### 5.4 代码职责与接口定位

下表只列当前实际存在的职责入口，详细签名和字段以链接代码为准；不把计划文件填成已有实现。

| 源码 | 当前职责入口 | 对应实施单元 |
| --- | --- | --- |
| [jiuwenswarm/server/jiuwenmate/ports/workspace_access.py](../../../../../jiuwenswarm/server/jiuwenmate/ports/workspace_access.py) | WorkspaceStore、HostWorkspaceAccess | F_14, F_22 |
| [jiuwenswarm/server/jiuwenmate/resource_assembly.py](../../../../../jiuwenswarm/server/jiuwenmate/resource_assembly.py) | assemble_resources、AssembledResources、apply_feishu_skills | F_14, F_22 |
| [jiuwenswarm/server/jiuwenmate/bash_runtime.py](../../../../../jiuwenswarm/server/jiuwenmate/bash_runtime.py) | with_bash_tool、refresh_builtin_tools、bind_bash_runtime、close_bash_runtime | F_14 |
| [jiuwenswarm/server/jiuwenmate/spec_provider.py](../../../../../jiuwenswarm/server/jiuwenmate/spec_provider.py) | model_identity、model_identity_prompt、core_features、ConfigSnapshot | F_22 |

### 5.5 附件与原决定的适用范围

附件按原 F 的来源保存历史目标、约束、备选和预期场景，可能包含已被后续修订替代的决定。与当前接口不符时先读本专题的代码输入和相应 F 的演进记录；不能因文件在 proposals 中就重新采用旧草案。

## 6. 影响面与实施设计

### 6.1 独立实施与验证单元

| 实施单元 | 实施记录与独立边界 | 现有回归入口 |
| --- | --- | --- |
| F_14 | [F_14 JiuwenMate 同事办公目录读写访问：实施与决策记录](../../../feature-impl/F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md) | [test_resource_scope.py](../../../../../tests/unit_tests/server/jiuwenmate/test_resource_scope.py)、[test_resource_assembly.py](../../../../../tests/unit_tests/server/jiuwenmate/test_resource_assembly.py) |
| F_22 | [F_22 JiuwenMate 员工知识选择：实施与决策记录](../../../feature-impl/F_20261017_jiuwenmate-workspace-and-knowledge_employee-knowledge.md) | [test_resource_assembly.py](../../../../../tests/unit_tests/server/jiuwenmate/test_resource_assembly.py)、[test_resource_scope.py](../../../../../tests/unit_tests/server/jiuwenmate/test_resource_scope.py) |

最低开发前置是取得本专题实际消费的已有 DTO、可信上下文、配置或端口，可用可控时钟、存储和平台替身独立验证本职责。真实模型、应用凭据或平台条件只在相应联合验收中要求；不把所有关联专题互相列为必须等待的开工条件。

协作与契约阅读入口：[JiuwenMate 员工配置发布与连接身份](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md)、[JiuwenMate Core 宿主契约适配](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md)、[Persistent Agent 工作空间访问与工具副作用](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1713_persistent-agent-workspace-and-tool-effects/design.md)、[Persistent Agent 上下文、窗口与会话历史](../../../../../../agent-core/.agents/agent-docs/designs/archive/D_20261106_1641_persistent-agent-execution-context/design.md)。跨仓契约在其归属仓维护，不把对端内部机制复制成另一份相同方案。

### 6.2 文档与交付同步

进度、负责人和原验收编号由 [既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 维护。本次仅调整 D/F/附件归属和导航；后续实现若改变目标或关键契约须重新确认，实际执行与偏差归 F，契约变化再同步相应 S。

## 7. 兼容与迁移

保留已发布快照的知识根恢复逻辑与当前资源协议。宿主知识副本已经存在不表示 Core PA-13 知识端口开放；对原个人上下文目录不授予隐含读取或写入权。

文件迁移保留 F 的稳定 id、原作者、日期、历史验证和未知关联；附件 source_id、作者与原设计正文保留，路径和所属专题链接随迁移更新。不安装新钩子、不更改部署配置或进行数据迁移。

## 8. 验证设计与通过条件

下表汇总本专题可独立检查的场景，不替代附件和开发计划中的原 PA/JM 编号，也不登记新的通过结果。回归入口见第 6 节；执行版本、命令、失败和真实环境证据只写入对应 F。

| 场景 | 准备与操作 | 通过条件 |
| --- | --- | --- |
| 资源与副本 | 选择知识页面和现有资源后发布，修改原页面并发布新版本，再核对新旧请求的 knowledge_root。 | 请求保持各自发布目录引用；复制本身不反写原件。副本文件后续改写和通用读取其他版本的边界单独检查，不宣称不可变。 |
| 路径与渠道 | 分别构造通用读取、仅知识读取、host_wide 与无授权 Scope，并核对飞书私聊/群聊当前入站能力。 | 结果符合第 5.1 节分支；仅知识读取限定到对应版本，通用读取不被误写成该限制；拒绝真实越界和未授权操作。 |
| 重载与门禁 | 重开存储并从 Spec 重建知识根，同时尝试向 Core 注入 knowledge 端口。 | 快照与允许根一致；宿主副本能力和 Core 当前拒绝的知识导航明确分离。 |

并发、超时和故障场景需控制实际执行顺序并独立观察最终状态或副作用；仅看到返回文案、快照或队列接受不足以判定通过。涉及真实平台、模型、生产存储与部署依赖时，组件验证与真实联调分别记录，不能相互替代。

## 9. 设计风险与已知限制

真实模型如何使用资源、CLI 的实际副作用与生产目录清理需要独立验收，组件装配不能证明全部外部能力可用。

原 F 中已经发现的缺陷、未实现项和验证缺口继续在原处维护；本稿只明确本目标成立的前提和边界。若前提或外部协议变化，先核对对应接口和真实消费者，不由文档整理自动扩大能力范围。

## 10. 按日期记录的评审与设计修订

本专题从 [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](../D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) 原归并范围拆出，继承本页列明的 F 与原设计输入；这项文档关系不表示原阶段已经存在本 D，也不替代 F 中的真实审批或验证事实。

2026-11-06：依据用户“合理拆分、补齐正文并保持代码一致”的授权整理文档范围，明确机制、失败责任和验收条件。此项只确认整理动作的授权，不代表已对本稿逐项设计完成评审；保持 draft，reviewers 为空，不填写批准或交付日期。

### 2026-11-07 生命周期校准

依据用户本次授权，核对[既有开发计划](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)中的 JM-14、JM-22 及 [F_14_workspace-read](../../../feature-impl/F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md)、[F_22_employee-knowledge](../../../feature-impl/F_20261017_jiuwenmate-workspace-and-knowledge_employee-knowledge.md)，仅校准已有专题的管理阶段。资源装配、知识副本和各类工作空间 Scope 已有实现；F_14、F_22 仍保留真实飞书、模型读取及浏览器验收缺口，本专题尚无整体交付确认。Core KnowledgePort 和 OS 沙箱是范围外能力，不列为迁入归档的新增门槛。

实际实施已发生，迁入 active，status 为 in-development；等待验收或交付确认不自动等于 on-hold，本次没有新的暂停决定。原作者、created、历史确认和验证事实保留；不补 approved-date、验收日期或评审人。本次未重跑业务测试，也未重新执行平台验收；2026-11-06 的 draft 记录保留为当日事实，当前阶段以 frontmatter 为准。

### 2026-11-07 按代码实现认定交付

用户明确本次交付标准为“只要代码已经实现就算已经交付”。按本 D 当前 scope 核对第 5 节实现和实际装配、调用路径：资源发布装配、知识副本、HostWorkspaceAccess、Bash 运行环境和授权分支均有实现，已进入发布及执行链路。

据此将本 D 认定为代码已交付，迁入 archive，status 为 shipped；替代本节此前因验收或整体交付确认不足而保持开发阶段的管理判断，原判断及其历史依据保留。archived-date 是本次资产归档管理日期，不追溯原始开发完成日，不补 approved-date 或验收日期。真实平台、浏览器、联调和历史验证缺口继续在原 F/计划中维护，不据 shipped 推断已经验收通过；本次未运行业务测试或平台验收。

## 11. 参考与开发交接

| 原实施标识 | 历史设计输入 | 实际实施与证据 |
| --- | --- | --- |
| F_14_workspace-read | [F_14_workspace-read.md](../../../feature-impl/F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_14 JiuwenMate 同事办公目录读写访问：实施与决策记录](../../../feature-impl/F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md) |
| F_22_employee-knowledge | [F_22_employee-knowledge.md](../../../feature-impl/F_20261017_jiuwenmate-workspace-and-knowledge_employee-knowledge.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4) | [F_22 JiuwenMate 员工知识选择：实施与决策记录](../../../feature-impl/F_20261017_jiuwenmate-workspace-and-knowledge_employee-knowledge.md) |

开发交接以本目标、现行契约、第 5 节权威边界和第 8 节通过条件为依据；需要决策的目标变化先确认。本文不授权功能实现、提交、推送、平台操作或 PR；实际结果和未覆盖范围继续由关联 F 记录。


## 补整理时的来源核对

<a id="source-scope-jiuwenmate-f-22-employee-knowledge-design"></a>

### 历史原稿适用范围补充

> 2026-11-06 适用范围核对：原第 3 节“飞书私聊只有 workspace_knowledge_read、群聊无此权限”的渠道限制属于历史方案。当前 resolve_feishu_access 对群聊和私聊均授予 workspace_read，私聊另有 workspace_knowledge_read；HostWorkspaceAccess 优先采用通用读取分支，只有缺少通用读取且知识授权和副本有效时才限定到发布知识根。当前分支及验收条件见 [所属 D 第 5、8 节](design.md)；原阶段记录保留。


### 原始 F 资料的固定版本

下列固定版本保留原稿的作者、方案及当时的验证记录。正文中的本仓 F 链接用于当前查阅，历史方案按对应版本解释。

- [F_14_workspace-read.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_14_workspace-read.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
- [F_22_employee-knowledge.md · 2. 背景、目标与范围](https://gitcode.com/openJiuwen/jiuwenswarm/blob/564dcd8aaeb9c76f682e154bfb1baa8452b0c38b/jiuwenswarm/server/jiuwenmate/docs/features/F_22_employee-knowledge.md#2-%E8%83%8C%E6%99%AF%E7%9B%AE%E6%A0%87%E4%B8%8E%E8%8C%83%E5%9B%B4)。
