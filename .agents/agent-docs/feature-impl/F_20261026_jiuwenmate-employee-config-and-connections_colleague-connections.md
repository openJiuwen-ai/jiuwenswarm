---
title: F_02_02 JiuwenMate 同事配置与连接聚合：实施与决策记录
id: F_20261107_1732_jiuwenmate-colleague-connections
type: F
author: Song Haoran
author_note: 按 Git 最早可追溯的文档创建提交署名；保留正文原责任人、确认及验证记录，不代表代码 owner
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
files:
- jiuwenswarm/server/jiuwenmate/repository.py
- jiuwenswarm/server/jiuwenmate/service.py
- jiuwenswarm/server/jiuwenmate/models.py
- tests/unit_tests/server/jiuwenmate/test_colleague_connections.py
- tests/unit_tests/server/jiuwenmate/test_three_channel_shared_agent.py
designs:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
design_note: 当前按独立目标归属本专题，首次归并标识及拆分沿革见正文；本次从本记录原文显式提取目标方案并建立当前整理关联；不表示原阶段已有该 D 或获得整体审批，原关联保存在
  legacy_designs / legacy_design_note
legacy_title: 同事配置与连接聚合设计方案
legacy_designs: null
legacy_design_note: 历史设计关联待核实，不等同于没有关联设计；保留正文原架构及计划引用
legacy_files: []
legacy_id: F_02_02_colleague-connections
legacy_number: F_02_02
renamed_at: '2026-11-07T17:32:37+08:00'
id_time_basis: normalization
path_topic: jiuwenmate-employee-config-and-connections_colleague-connections
legacy_path: jiuwenswarm/server/jiuwenmate/docs/features/F_02_02_colleague-connections.md
migration_source: jiuwenswarm/server/jiuwenmate/docs/features/F_02_02_colleague-connections.md
migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
migration_blob: 0fcfacc8690b8e31cd5f4b30546112e65ae31444
migration_sha256: 7fde0f1d8ea1bb13559af7153fd78af316d0b585decce6d824dd7179ce92d643
path_date: '2026-10-26'
path_date_note: 原稿 jiuwenswarm/server/jiuwenmate/docs/features/F_02_02_colleague-connections.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
---

# 同事配置与连接聚合设计方案

## 1. 元信息

| 项 | 值 |
| --- | --- |
| 建档日期 | 2026-10-26 |
| 范围 | Swarm `jiuwenswarm/server/jiuwenmate/` 的同事存储、发布、运行时视图与 IM 入站检查；Gateway 飞书和钉钉的绑定、解除与同事删除入口；JiuwenMate 前端同事列表、IM 连接、删除和工作空间选择。不修改 agent-core |
| 方案成熟度 | D-10 已确认；2026-10-30 三渠道 canonical 方案已获用户批准，当前实现见 §12；§11 旧迁移草稿不作为当前契约 |
| 计划条目 | [JM-02](../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) 的连接聚合子特性；扩展还涉及 JM-08（飞书入站）、JM-10（同事页面）、JM-14（渠道能力隔离）和 JM-21（跨群检索与审批）。当前契约按 §12 与 S_04；不实施 §11 草稿中的新增绑定表及历史数据迁移 |
| 负责人 | 本子特性方案与实现：Song Haoran；JM-02、JM-10 整项负责人常钰聪，JM-08、JM-21 整项负责人闫祉君，不变 |
| 状态 | 三渠道 canonical 绑定、平台来源及 Session 产物分享已实现并通过本地定向回归；真实 Web／飞书／钉钉联调待验收。旧数据迁移和 OS 沙箱不在本轮范围 |
| 设计依据 | [架构](../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-architecture.md)第 2.1、4.1、9.2 节（按 6.2 节修订，已获确认）；[S_03](../../../jiuwenswarm/server/jiuwenmate/docs/specs/S_03_im-direct-message-and-delivery.md) |
| 关联 feature | 前置：[F_02](F_20261013_jiuwenmate-employee-config-and-connections_colleague-management.md)、[F_21_02 钉钉单聊](F_20261025_jiuwenmate-im-ingress-delivery_dingtalk-direct-message.md)（本方案替代其第 9 节的合入依赖和 D-07 的临时检查）；相关：[F_08](F_20261014_jiuwenmate-im-ingress-delivery_feishu-group-fanout.md)、[F_10](F_20261014_jiuwenmate-employee-config-and-connections_web-colleague-management.md)、[F_11 群公共记录](F_20261017_jiuwenmate-group-collaboration_group-public-records.md)、[F_14](F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md)、[F_21 跨群检索](F_20261017_jiuwenmate-group-collaboration_cross-group-search.md)、[F_24](F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md) |
| 验证摘要 | 2026-10-26 的历史结果只证明当时的按连接隔离实现。本轮本地验证见 §12 与三渠道方案第 13 节；浏览器与真实渠道联调均未运行 |
| Refs | 无独立 issue；需求来源为本 session 用户决定。[PR1 !76（钉钉，提交 `1d6f9445`）](https://gitcode.com/huenrui_/jiuwenswarm/merge_requests/76) 与 [PR2 !77（本方案）](https://gitcode.com/huenrui_/jiuwenswarm/merge_requests/77) 配套审阅和交付；均为草稿，未经用户审批不合入 |

> **当前规则（2026-10-28）：** D-10 已将 Web 与飞书收敛到同一 canonical Agent ID；新飞书绑定不再创建 IM Persistent Agent。钉钉仍使用独立连接 Agent。2026-10-26 起的“每个连接一个运行 Agent”仅继续适用于钉钉及历史飞书记录；与 D-10 冲突的早期描述按 D-10 解释。2026-10-29 §11 提议让钉钉也使用 canonical Agent；在方案获确认并实现前，D-10 与现行 S_04 仍是有效规则。

## 2. 背景、目标与范围

### 2.1 背景与问题

2026-10-26 的连接隔离改造为每个 IM 应用另建 Persistent Agent。实际使用中，Web 与飞书之间因此出现不同 Agent ID，Web 下已有的群访问和上下文不能由飞书入口按同一身份检索。原连接隔离仍用于隔离钉钉数据；本次按用户确认，将 Web 与飞书恢复为共享同一 canonical Agent ID：

- **跨平台读取。** 飞书单聊与群聊拿到 `workspace_read`，可以读取该 Agent 办公目录中的全部共享输出，包括为钉钉用户生成的文件（PR1 检视中已复现）。
- **换应用复用数据。** 同一同事换绑另一个钉钉应用后，新应用的用户能读到旧应用用户留下的文件。
- **PR1 的临时措施不对称。** 钉钉入站和绑定接口拒绝已服务其他连接的 Agent（`has_sessions_outside_dingtalk_app`、`has_feishu_binding`、`jiuwenmate.dingtalk.binding_check`），飞书路径没有对应检查。F_21_02 第 9 节因此把“PR1 不单独发布”列为合入依赖。

当前决定（2026-10-28）：一位同事的 Web 与飞书使用同一 Persistent Agent、版本和工作空间；Web 与飞书的会话仍由各自会话标识隔离。钉钉继续使用原有的独立连接 Agent 与工作空间。此前“所有连接均独立”的决定仅保留为历史背景。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 |
| --- | --- | --- |
| 给“会计助手”绑定飞书应用 A 和钉钉应用 B | Web、飞书、钉钉各自使用不同 ID | Web 与 A 使用同一个 Agent ID、发布版本和工作空间；B 仍使用独立 Agent；同事列表仍只显示一个“会计助手” |
| 修改人设并发布 | 发布一个 Agent | 同一次发布在一个事务内切换该配置全部运行 Agent 的版本；任一失败或并发冲突时全部保持原版本 |
| 飞书用户请求读取文件 | 能读到钉钉连接的输出 | 只能读到飞书应用 A 这个连接的办公目录 |
| 手工修改 YAML，把某 Agent 绑到另一个应用或平台 | 飞书照常运行，钉钉拒绝 | 飞书和钉钉入站都拒绝，不回落普通助手 |
| 同一配置重新绑定原来的应用 | — | 沿用原连接的 Agent 和数据 |
| 应用改绑到另一个配置 | — | 新配置得到新的 Agent；旧 Agent 的数据保留、不再被该应用使用 |
| 在工作台查看 Web 与飞书 | 当前会出现两个 Agent 工作空间 | Web 与飞书指向同一个工作空间；会话历史仍按会话隔离 |
| 删除同事 | 删除 Agent，YAML 绑定残留 | 用户选择“仅解除连接”或“全部删除”，两者都先移除 YAML 中的绑定应用 |

### 2.3 本次范围与非目标

- 本次补充范围：飞书绑定使用同事 canonical ID，不为飞书新建 Persistent Agent；Web 与飞书共享发布版本、工作空间及 Agent 级群访问记录；钉钉路径及其独立连接 Agent 不变。现有旧飞书连接数据保留，不在本次自动迁移或删除。
- 本次不包含：恢复已解除的同事或查看已解除连接的数据（不提供入口）；单个连接的启停；旧数据迁移（见第 7 节）；定时任务、邮件授权和活跃统计按连接切换；企业飞书（`channels.feishu_enterprise`）的界面绑定与登记（见第 3 节约束 10）；改动 agent-core。

## 3. 设计约束、假设与待决问题

**原方案决策记录**（本 session 用户，2026-10-26；当前规则有修订时以 D-10 为准）：

1. 一份配置对应每个连接各自的运行 Agent；每份配置固定一个 Web Agent。
2. 隔离单位是连接；更换 client_id 或 app_id 就是新连接。
3. 前端的同事句柄继续使用 Web 连接的 agent_id，另带 `config_id`；配置类操作用 `config_id`，运行类操作用所选工作空间的 agent_id。
4. PR2 之前开发环境里的同事不迁移；它们原有的飞书或钉钉绑定需要重新绑定（接受此代价，须告知飞书负责人）。
5. 聊天、历史、文件、执行轨迹和群记录跟随工作空间选择；定时任务、邮件授权和活跃统计固定在 Web Agent 上。
6. “仅解除连接”：从列表隐藏，移除 YAML 绑定，停用各运行 Agent，保留数据，不提供恢复入口。“全部删除”：逐个清除运行 Agent，再删除配置。
7. 配置级启停作用于全部连接。
8. PR1 与 PR2 同时合入上游。
9. 不修改 agent-core；不做格式化和静态检查；不提交、不推送。
10. 企业飞书暂不纳入登记检查：未登记的 Agent 照旧受理，问题记入遗留（第 9.2 节）。
11. D-01、D-08 及第 6.2 节的架构修订按本文执行。

**当前规则（D-10，2026-10-28）：** Web 与飞书使用同一个同事 canonical Agent ID、发布版本和工作空间；新飞书绑定不创建 Persistent Agent 行、连接登记、版本或工作空间。聊天 Session 仍按各自会话标识隔离。钉钉继续为每个连接使用独立 Agent。旧飞书绑定在重新绑定前沿用原连接 Agent；重新绑定后指向 canonical ID，旧数据保留。

**关键假设：**

- 本机只有一个命名空间 `local`，与现有 Web 和 IM 入口一致。
- 一份配置的连接数量很小（个位数），发布时逐个装配资源的开销可以接受。

**待决问题：** 无。以下问题已于 2026-10-26 由用户决定：

- Q1 企业飞书：`channels.feishu_enterprise` 的机器人只能手写 YAML 绑定，没有登记。决定暂不对其要求登记（约束 10），缺口记入第 9.2 节。
- Q2 D-01：确认配置标识等于 Web agent_id。
- Q3 D-08：确认解除时删除 YAML 应用条目。
- Q4 架构修订：确认按第 6.2 节修改。

## 4. 总体方案与设计取舍

### 4.1 方案概览

配置仍是 `colleagues` 表中的一行，这一行同时就是 Web 运行 Agent。当前规则按渠道区分：飞书 YAML 的 `persistent_agent_id` 指向该配置行的 canonical Agent ID，不新建 Persistent Agent；钉钉仍为每个应用创建独立运行 Agent，并在 `colleague_connections` 登记。飞书入站校验配置 ID 与当前接收应用绑定，钉钉入站校验登记与平台、应用一致。

```mermaid
flowchart LR
    UI[JiuwenMate 页面] -->|配置操作 / 运行操作| WA[JiuwenMateWebAdapter]
    UI -->|绑定、解除、删除| GW[Gateway 渠道接口]
    GW -->|内部 E2A: attach / connections / remove| WA
    GW -->|写入 persistent_agent_id| YAML[(config.yaml channels)]
    WA --> SVC[PersistentAgentService]
    SVC --> DB[(colleagues + colleague_connections)]
    FS[飞书入站 PersistentGroupFanout] -->|绑定解析| YAML
    DT[钉钉入站 DingTalkInboundHandler] -->|绑定解析| YAML
    FS -->|connection_of| SVC
    DT -->|connection_of| SVC
```

实线是调用方向。YAML 决定某个应用当前由哪个 Agent 服务；登记表决定一个 Agent 只能服务哪个应用。两者一致时入站才被受理。

### 4.2 关键决策

#### D-01 配置沿用其 Web Agent 的同事行（config_id 等于 Web agent_id）

- 选择与依据：不新建配置表。现有 `colleagues` 行保存配置的设置、revision、发布标记和启停，同时是 Web 运行 Agent；`config_id` 就是这一行的 `agent_id`，接口中单独返回 `config_id` 字段。
  - 每份配置固定一个 Web Agent（约束 1），两者终身一一对应，共用标识不会产生歧义。
  - 现有服务接口 `update_settings`、`publish`、`set_enabled`、`current_snapshot` 等以这个标识调用时含义不变。JM-02、JM-07、JM-08、JM-10、JM-14 的测试约有 60 处按此调用，不必改写。
  - 前端句柄、Web 会话、定时任务、邮件授权和 `namespace_defaults` 中的默认同事认领都不变。
  - 没有登记为 IM 连接的旧行自然就是“只有 Web 连接的配置”（约束 4），不需要迁移步骤。
- 代价与成立条件：配置事实（草稿、revision）和 Web Agent 的运行事实（当前版本）在同一行；Web 连接不能被替换或单独删除。IM 运行 Agent 也是 `colleagues` 行，其中设置、revision 等字段只记录它当前版本所对应的配置修订。若以后一份配置需要多个或可替换的 Web Agent，须改为独立配置表。
- 实现体现：5.2、5.5 节；I-01。
- 相关候选：R-01。
- 确认依据：约束 3 确认的是“前端继续用 Web agent_id，配置操作另有 config_id”；本决策让二者取值相同，用户于 2026-10-26 确认（Q2）。

#### D-02 登记表只记录 Agent 的专属连接，不记录“当前生效”

- 选择与依据：`colleague_connections` 每行表示“Agent X 属于配置 C，只能服务平台 P 的应用 K”。一个 Agent 至多一行，同一配置的同一应用至多一行。某个应用当前由哪个 Agent 服务，仍以 YAML 为准。
  - 隔离所需的不变量是“一个 Agent 只服务一个连接”，专属登记已经足够。
  - 应用改绑到另一份配置时，旧行不需要标记解除；旧 Agent 在 YAML 中不再被引用，也就不再收到消息。
  - 绑定只需一次内部调用，不需要“预留、确认”两阶段，也不会因 YAML 保存失败而让旧连接失效。
- 代价与成立条件：同一应用可以在两份配置中各有一行登记，页面只把 YAML 当前指向的那个显示为已连接。
- 实现体现：5.5、5.7 节；I-01、I-03。
- 相关候选：R-02。

#### D-03 一次发布在一个事务内切换配置的全部运行 Agent

- 选择与依据：发布时先为配置的每个运行 Agent（Web 加全部已登记的 IM Agent）各自装配资源、解析模型并生成版本快照，再在一个 SQLite `BEGIN IMMEDIATE` 事务中写入所有新版本并切换各自的 `current_version`。
  - 事务内核对配置的 revision、每个 Agent 的当前版本与版本号，以及配置名下的 Agent 集合未变；任一不符则整体回滚，返回 `CONFLICT`。
  - 资源副本按内容摘要建目录（`_materialize_skills`、`_materialize_knowledge`），准备阶段不会覆盖正在执行的任务所用的文件；回滚后留下的未引用目录与现状一致。
- 代价与成立条件：一次发布的装配耗时与连接数成正比。不再被 YAML 引用的旧 IM Agent 也会一起发布，以便重新绑定时直接可用。
- 实现体现：5.7 节；I-01。

#### D-04 添加连接时，新 Agent 只使用已发布的设置

- 选择与依据：添加连接为新 Agent 发布版本时，使用配置最近一次发布的设置（新列 `published_settings_json`，含人设），不使用尚未发布的草稿。同一配置重新绑定同一应用时，沿用已登记的 Agent。配置从未发布时，新 Agent 也不发布，入站返回未发布（与现状相同）。
- 代价与成立条件：PR2 之前的配置没有该列；没有未发布修改时，以当前设置和 Template 人设作为已发布设置；有未发布修改时新 Agent 暂不发布，等用户下次发布。
- 实现体现：5.7 节；I-01。

#### D-05 绑定、解除和删除由 Gateway 编排，YAML 先于 AgentServer

- 选择与依据：YAML 和渠道重启归 Gateway 管理，同事数据归 AgentServer 管理。
  - 绑定：Gateway 先请求 AgentServer 取得或新建连接 Agent，再写 YAML 并重启渠道。
  - 删除：Gateway 先查询配置的全部 IM Agent，移除 YAML 中指向它们（以及指向配置自身 Web Agent）的应用，再请求 AgentServer 隐藏或清除。
  - 任一步失败都可以原样重试：绑定重复调用得到同一个 Agent；删除重复调用时已移除的应用不会再被找到。
- 代价与成立条件：增加三个内部 E2A 方法；`jiuwenmate.colleague.delete` 从“Gateway 直接转发”改为 Gateway 本地处理。
- 实现体现：5.3、5.7、5.8 节；I-04。
- 相关候选：R-03。

#### D-06 删除两种模式，两个运行时都结束该 Agent 的工作

- 选择与依据：
  - `unbind`：配置行设为隐藏并停用；IM Agent 的启停跟随配置，因此一并停用；数据全部保留。
  - `purge`：对每个运行 Agent，先在 IM 运行时和 Web 运行时结束其排队和执行中的请求，再沿用现有 `AgentManager.delete_colleague` 删除记录、版本、办公目录、窗口、定时任务、CLI 资料和邮件授权，最后删除登记与配置。
  - 现有删除只结束 Web 运行时中的执行，绑定飞书的同事在 IM 运行时的执行不会被结束；`purge` 一并处理。
- 实现体现：5.7、5.8 节；I-02。

#### D-07 运行操作跟随工作空间，其余固定在 Web Agent

- 选择与依据：按约束 5 实现。工作空间选择只改变前端运行类调用使用的 agent_id，服务端按 agent_id 工作的代码不变。飞书 CLI 身份只准备在飞书连接的 Agent 上；Web Agent 不再有飞书 CLI，需要飞书 CLI 时切换到飞书工作空间对话。
- 代价与成立条件：主人在飞书工作空间里私聊生成的共享输出，飞书用户也能读取；这是主人选择工作空间时的明确行为，页面需提示。
- 实现体现：5.11 节；I-05。

#### D-08 解除连接时删除 YAML 中的应用条目

- 选择与依据：解除单个连接或删除同事时，Gateway 从 `channels.feishu.apps` 或 `channels.dingtalk.apps` 中删除该应用条目，凭据随之删除，再次绑定需要重新填写。
  - 不改成普通应用：飞书普通应用会把外部用户接到主人的个人助手。
  - 不仅停用：钉钉“最多一个普通应用”的检查会把停用项也计算在内；停用后的条目对绑定、启用又要单独约定。
- 代价与成立条件：如果该应用在绑定前是用户配置过的普通应用，原来的普通配置也会被删除。
- 确认依据：用户于 2026-10-26 确认（Q3）。

#### D-09 撤回 PR1 的临时检查

- 选择与依据：登记检查覆盖 PR1 临时措施要防止的全部情况，同时作用于飞书。撤回：
  - 内部方法 `jiuwenmate.dingtalk.binding_check` 及 Gateway 的绑定前询问；
  - `ExecutionRepository.has_sessions_outside_dingtalk_app`；
  - `has_feishu_binding`、`_reject_feishu_agents` 及 `configured_dingtalk_bindings` 中排除飞书 Agent 的逻辑；
  - 钉钉入站的历史会话检查。

  F_21_02 第 9 节的合入依赖由本方案关闭。
- 实现体现：I-03、I-04。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 关键差异 | 拒绝原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 新建 `colleague_configs` 表，配置与 Web Agent 分开 | 概念最干净，Web Agent 可替换 | 需要把设置、发布、启停、默认认领、Template 位置全部迁到新表，改写其他特性约 60 处测试和管理接口；PR2 之前的数据需要迁移 | 一份配置需要多个或可替换的 Web Agent |
| R-02 / D-02 登记表记录 active / detached 状态，绑定时解除旧连接 | 登记表也能回答“当前谁在服务” | 需要两阶段提交，否则 YAML 保存失败会让旧连接被错误解除；YAML 已经是“当前服务”的权威 | 不再以 YAML 作为渠道配置权威 |
| R-03 / D-05 AgentServer 直接改 YAML | 少一跳 | AgentServer 不能重启 Gateway 的渠道实例，需要新增反向通知 | 渠道配置迁入 AgentServer |
| R-04 前端全部改用 config_id 加连接 ID | 概念统一 | 约 6,000 行 JiuwenMate 前端及其测试需要改写（已在 2026-10-26 讨论中排除） | 无 |
| R-05 保留 PR1 钉钉临时检查，另给飞书补同样检查 | 不新增表 | 只能事后拒绝，不能防止数据进入共用目录；“换应用算新连接”无法表达 | 无 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 本次责任 |
| --- | --- |
| `repository.py` | `colleague_connections` 表（钉钉新连接及历史飞书记录）；`colleagues` 配置与发布事务 |
| `service.py` | 区分配置与钉钉运行 Agent；飞书 `attach_connection` 返回 canonical ID，不新建记录；配置发布及连接查询 |
| `agent_manager.py` | 群名单与 CLI 对账改为遍历全部运行 Agent；提供结束单个 Agent 工作的入口供另一运行时调用 |
| `web_adapter.py` | 同事视图带 `config_id` 与 `connections`；配置操作要求配置标识；连接、删除的内部处理 |
| `agent_ws_server.py` | 分派三个内部方法；清除时同时结束 IM 运行时中的工作 |
| `feishu_group_fanout.py`、`dingtalk_inbound.py` | 飞书核对配置 ID 与接收应用；钉钉核对独立 Agent 登记 |
| `app_web_handlers.py` | 飞书和钉钉的绑定、解除，同事删除的编排 |
| 前端 `features/jiuwenmate/` | 连接列表、添加 / 解除连接、两种删除、工作空间选择 |

关键保证：

- **C-1 身份：** Web 与飞书共用配置行的 canonical Agent ID；一个钉钉运行 Agent 至多登记一个钉钉应用；同一配置同一平台应用至多一个绑定。
- **C-2 入站一致：** 飞书只受理唯一 YAML 绑定到可见配置 Agent ID 的接收应用；旧飞书连接 Agent 仅在登记的应用与 YAML 一致时兼容受理。钉钉仍要求登记与平台、本应用完全匹配。失败均拒绝且不回落普通助手。
- **C-3 发布一致：** 发布成功时，配置名下全部运行 Agent 都切换到这次修订；失败或冲突时全部保持原版本。
- **C-4 新连接不带草稿：** 新钉钉 Agent 只由已发布设置生成；飞书复用配置 Agent，不单独发布。
- **C-5 删除先断流：** 两种删除都在 AgentServer 改动数据之前移除 YAML 中的绑定应用。
- **C-6 原有按 agent_id 的行为不变：** Session、Request、窗口、办公目录、群访问、投递和恢复仍按运行 agent_id 工作。
- **C-7 删除可重试且不误报：** 每个运行 Agent 的清理全部完成后才删除它的登记与同事表行，同事自身的行最后删除；任何清理失败都返回错误并留下可再次找到的对象。已完成的删除在原样重试时被识别为完成，未知的配置 ID 仍返回 `NOT_FOUND`。
- **C-8 无孤立连接：** 连接只在其同事存在、未隐藏时创建，检查与插入在同一事务中；同事行在仍有连接时不能删除。
- **C-9 绑定不落在已删除的 Agent 上：** 在同一个 Gateway 进程中，同一同事的飞书绑定、钉钉绑定与同事删除逐个执行，每个操作覆盖“询问 AgentServer → 写 YAML → 重启渠道”整段；绑定成功返回时，YAML 中的应用指向仍存在的连接 Agent，删除成功返回时，YAML 中没有指向该同事任一 Agent 的应用。

### 5.2 关键类与函数设计

| 符号 | 变更 | 定义与行为 |
| --- | --- | --- |
| `repository.ConnectionRecord` | 新增，冻结 dataclass | `namespace_id`、`agent_id`、`config_id`、`channel`（`feishu` / `dingtalk`）、`connection_key`、`created_at` |
| `PersistentAgentRepository.connection_of(namespace_id, agent_id) -> ConnectionRecord \| None` | 新增 | 读取 Agent 的专属连接；配置行返回 `None` |
| `PersistentAgentRepository.connections(namespace_id, config_id) -> list[ConnectionRecord]` | 新增 | 配置名下全部 IM 连接，按创建时间排序 |
| `PersistentAgentRepository.insert_connection_agent(definition, connection) -> ConnectionRecord` | 新增 | 一个事务内插入运行 Agent 行和登记行；同一 `(config, channel, key)` 已有登记时返回已有记录，不插入 |
| `PersistentAgentRepository.publish_configuration(namespace_id, config_id, *, revision, published_settings, agent_ids, changes, published_at) -> None` | 新增 | 一个事务：核对配置 revision 与 Agent 集合；逐个核对并写入版本；更新配置的 `published_revision`、`published_settings_json`。`changes` 为 `(agent_id, previous_version, snapshot \| None)`；任一核对失败抛 `CONFLICT` |
| `PersistentAgentRepository.publish_connection_agent(namespace_id, agent_id, *, config_revision, previous_version, snapshot, published_at) -> None` | 新增 | 为新连接 Agent 写入首个版本；核对配置 `published_revision` 仍为 `config_revision`，否则 `CONFLICT` |
| `PersistentAgentRepository.hide(namespace_id, config_id, *, updated_at) -> None` | 新增 | 设 `hidden = 1`、`enabled = 0`；重复调用无副作用 |
| `PersistentAgentRepository.delete(namespace_id, agent_id, *, record_removal=False) -> bool` | 修改 | 仍有 IM 连接的配置行拒绝删除（`CONFLICT`）；`record_removal` 时同一事务写入 `removed_colleagues` |
| `PersistentAgentRepository.was_removed(namespace_id, agent_id) -> bool` | 新增 | 配置 ID 是否已被记录为删除 |
| `PersistentAgentRepository.list(namespace_id)` | 复用 | 仍返回全部行；服务层区分配置与运行 Agent |
| `PersistentAgentService.list_colleagues(namespace_id) -> list[ColleagueView]` | 修改 | 只返回未隐藏的配置行 |
| `PersistentAgentService.list_agents(namespace_id) -> list[ColleagueView]` | 新增 | 全部运行 Agent 的运行视图（含 Web Agent），供群名单、CLI 对账和群记录名称使用 |
| `PersistentAgentService.get_colleague(namespace_id, agent_id) -> ColleagueView` | 修改 | 对 IM Agent 返回运行视图：`agent_id`、`current_version`、`workspace_dir` 是它自己的，名称、描述、群回复方式、启停来自配置；配置已隐藏时 `enabled` 为假 |
| `PersistentAgentService.get_config(namespace_id, config_id) -> ColleagueView` | 新增 | 配置视图；传入 IM Agent 或已隐藏配置时 `NOT_FOUND` |
| `PersistentAgentService.read_settings(namespace_id, agent_id) -> ColleagueSettings` | 修改 | IM Agent 解析为其配置的当前设置，保持 [F_23](F_20261021_jiuwenmate-group-collaboration_group-reply-mode.md) “入站读取当前设置”的语义 |
| `update_settings`、`set_enabled`、`publish(namespace_id, agent_id, ...)` | 修改 | 参数必须是配置标识；传入 IM Agent 返回 `BAD_REQUEST`。`publish` 按 D-03 发布全部运行 Agent，返回 Web Agent 的版本视图 |
| `PersistentAgentService.refresh_published(namespace_id, *, models=None) -> bool` | 修改 | 只遍历未隐藏的配置，逐个按 D-03 发布；其余语义不变 |
| `PersistentAgentService.attach_connection(namespace_id, config_id, channel, connection_key) -> str` | 新增 | 飞书校验配置后直接返回 `config_id`，不新增 Agent、版本或 workspace；钉钉保留新建并发布专属连接 Agent；旧飞书记录不迁移 |
| `PersistentAgentService.connection_of(namespace_id, agent_id) -> ConnectionRecord \| None` | 新增 | 入站检查使用 |
| `PersistentAgentService.connections(namespace_id, config_id) -> list[ConnectionRecord]` | 新增 | 删除编排与页面使用 |
| `PersistentAgentService.hide_colleague(namespace_id, config_id) -> None` | 新增 | `unbind` 模式；接受已隐藏的同事 |
| `PersistentAgentService.removal_connections(namespace_id, config_id) -> list[ConnectionRecord] \| None` | 新增 | 删除用的连接列表：已隐藏的同事照常列出；已被记录删除时返回 `None`；未知 ID 为 `NOT_FOUND` |
| `PersistentAgentService.delete_colleague(namespace_id, agent_id, *, record_removal=False) -> None` | 修改 | 仍有连接时 `CONFLICT`；先删模板、办公目录与窗口并核对目录已不存在（否则 `CLEANUP_FAILED`），最后删除行 |
| `PersistentAgentService._version_fields(namespace_id, agent_id, settings, persona, models) -> dict` | 新增，内部 | 从现有 `publish` 抽出：按 Agent 装配资源、解析模型（`client_id=jiuwenmate:<agent_id>`）、套用该 Agent 的飞书 Skill，生成 Spec 字段 |
| `AgentManager.delete_colleague(namespace_id, agent_id, *, record_removal=False) -> None` | 修改 | 结束工作后依次清理计划、CLI 资料与邮件授权，最后调用服务层删除；另一运行时中的工作由调用方经其 `scheduler.end_agent` / `release_agent` 结束（2026-10-26 更正：原表所列 `end_agent_work` 未新增） |
| `JiuwenMateWebAdapter.attach_connection(params)`、`colleague_connections(params)`、`remove_colleague(params, *, im_runtime=None)` | 新增 | 内部方法的实现；`im_runtime` 是 IM 运行时的 AgentManager；`_purge_agent` 处理单个 Agent |

### 5.3 接口定义与消息契约

公开 Web 方法（经 Gateway）：

| 方法 | 变化 |
| --- | --- |
| `jiuwenmate.colleague.list / get / ensure_default / create` | 返回值增加 `config_id`（等于 `agent_id`）和 `connections`；去掉按 YAML 推断的 `im_platform`，`im_configured` 改为“至少一个 IM 连接已绑定” |
| `jiuwenmate.colleague.settings.get / settings.update / publish / set_enabled` | `agent_id` 参数取值必须是配置标识；IM Agent 返回 `BAD_REQUEST` |
| `jiuwenmate.colleague.delete {agent_id, mode}` | `mode` 为 `unbind` 或 `purge`，必填；改由 Gateway 本地处理 |
| 聊天、会话、请求、群记录、执行轨迹方法 | `agent_id` 可以是配置的任一已绑定连接 Agent，含 Web |
| 定时任务、邮件授权、活跃统计 | 不变，前端只传 Web Agent |

`connections` 元素：`{channel, connection_key, agent_id, workspace_dir}`。第一个元素是 Web 连接；新式飞书连接也返回同一个 `agent_id` 和 workspace，用于展示渠道绑定，不代表第二个运行实例。钉钉项指向其独立运行 Agent。旧飞书配置在重新绑定前仍显示既有运行 Agent。

Gateway 渠道方法：

| 方法 | 输入 | 行为与失败语义 |
| --- | --- | --- |
| `channel.feishu.bind_agent` | `config_id`、`app_id`、`app_secret` | 内部 `attach` 返回同一个 `config_id`，再将其写入应用条目的 `persistent_agent_id`；不创建第二份 Persistent Agent。参数错误、配置不存在或 AgentServer 不可达时不写 YAML |
| `channel.dingtalk.bind_agent` | `config_id`、`client_id`、`client_secret`、`robot_code?` | 同上，写入沿用 PR1 的 `update_dingtalk_section`；去掉绑定前的 `binding_check` 询问 |
| `channel.feishu.unbind_agent` / `channel.dingtalk.unbind_agent` | `app_id` / `client_id` | 删除该应用条目，仅当它带有 `persistent_agent_id`；登记保留；不存在时成功返回 |
| `jiuwenmate.colleague.delete` | `agent_id`、`mode` | 见 5.7 节流程 |

内部 E2A 方法（Gateway → AgentServer，不对 Web 公开）：

| 方法 | 输入 | 成功结果 | 失败 |
| --- | --- | --- | --- |
| `jiuwenmate.connection.attach` | `config_id`、`channel`、`connection_key` | `{agent_id}` | `ok=false`，错误码沿用 `PersistentAgentError.code` |
| `jiuwenmate.colleague.connections` | `config_id` | `{connections: [{channel, connection_key, agent_id}], removed}`，含 YAML 已不引用的连接；已隐藏的同事照常列出，已被 `purge` 删除时为空列表且 `removed` 为真 | 同上 |
| `jiuwenmate.colleague.remove` | `config_id`、`mode` | `{removed: true}`；已完成的删除被重复时同样返回成功 | 同上；清理失败为 `CLEANUP_FAILED`，删除期间持续新增连接为 `CONFLICT` |

撤回 `jiuwenmate.dingtalk.binding_check`（PR1）与 `channel.dingtalk.get_bindings`（PR1，前端改用 `connections`）。飞书原有的 `channel.feishu.get_bindings` 保留不动。

### 5.4 配置与能力控制

- 配置启停：`set_enabled` 改配置行；IM Agent 的运行视图按配置计算 `enabled`，因此飞书和钉钉入站的 `_im_open`、定时任务的同事检查自动生效。
- 飞书 CLI：`FeishuCliRuntime._binding` 仍按 YAML 中的 `persistent_agent_id` 查应用；新式绑定指向 canonical Web Agent，因此 Web 与飞书共用该 Agent 的飞书 CLI 身份和能力快照。
- 能力派生：Feishu CLI skill 刷新作用于 canonical Agent；钉钉的版本仍按独立连接 Agent 发布。

### 5.5 数据模型与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 配置 | 用户看到的同事；`config_id` = 其 Web Agent 的 `agent_id` | `colleagues` 中没有登记行的行 | 创建同事时插入；`unbind` 设隐藏；`purge` 删除 |
| 已发布设置 | 配置最近一次发布的设置，含人设 | `colleagues.published_settings_json`（新列，仅配置行） | 发布成功时写入 |
| 隐藏标记 | 配置是否在列表中 | `colleagues.hidden`（新列，默认 0） | `unbind` 设为 1 |
| 连接登记 | 钉钉新连接及历史 IM 连接与配置的关系 | `colleague_connections` | 新钉钉连接时插入；`purge` 删除；`unbind` 保留；新飞书绑定不写登记 |
| Feishu Agent 身份 | Web 与飞书共用的执行身份 | 配置行，即 `config_id` | 绑定时只写 YAML；不插入新的 `colleagues` 行 |
| DingTalk Agent 身份 | 一个钉钉连接的执行身份 | `colleagues` 中有钉钉登记行 | 添加钉钉连接时插入；发布时更新版本；`purge` 删除 |
| 应用当前由谁服务 | 平台应用 → Agent | `config.yaml` 的 `persistent_agent_id` | Gateway 绑定、解除、删除时改写；新飞书指向 `config_id` |
| 人设草稿 | 配置的人设 | `templates/<config_id>/`（位置不变） | 配置设置保存时替换；`purge` 删除 |
| 删除记录 | 已被 `purge` 删除的配置 ID，用于识别响应丢失后的重试 | `removed_colleagues`（新表，主键 `(namespace_id, agent_id)`） | 与配置行在同一事务中写入；不删除 |

```sql
CREATE TABLE IF NOT EXISTS colleague_connections (
    namespace_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    config_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    connection_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (namespace_id, agent_id),
    UNIQUE (namespace_id, config_id, channel, connection_key)
);
```

两个新列按现有 `enabled` 列的方式在打开仓库时用 `ALTER TABLE` 补齐。IM Agent 行：`settings_json` 为其当前版本所用的设置（不含人设），`revision = published_revision` 记录对应的配置修订，`is_default = 0`，`source_template_id` 为空，`enabled = 1`（不使用，以配置为准）；IM Agent 没有 Template 目录。

### 5.6 状态与生命周期

| 对象 | 状态 | 进入条件 | 离开条件 |
| --- | --- | --- | --- |
| 配置 | 可见 | 创建 | `unbind` → 隐藏；`purge` → 删除 |
| 配置 | 隐藏（同时停用） | `unbind` | `purge`（无界面入口）；不提供恢复 |
| IM 连接 | 已绑定 | YAML 中的应用指向该 Agent 且启用 | 解除、改绑到其他配置、应用被删除或停用 |
| IM 连接 | 未绑定（保留数据） | 上述离开条件 | 同一配置重新绑定同一应用 → 已绑定 |

“已绑定 / 未绑定”从 YAML 计算，不持久化。

### 5.7 正常执行流程

**添加连接：** 飞书绑定校验同事后直接将 `config_id` 写入 Feishu 应用配置；不建登记行或独立版本。钉钉沿用旧流程，创建并登记一个连接 Agent。两条渠道均由 Gateway 保存 YAML 并重启对应渠道。

```mermaid
sequenceDiagram
    participant UI as 页面
    participant GW as Gateway
    participant AS as AgentServer
    participant Y as config.yaml
    UI->>GW: channel.dingtalk.bind_agent(config_id, client_id, secret)
    GW->>AS: jiuwenmate.connection.attach(config_id, dingtalk, client_id)
    AS->>AS: 已有登记则返回原 Agent；否则一个事务插入 Agent 行与登记行
    AS->>AS: 配置已发布且新 Agent 尚无版本：用已发布设置准备并写入首个版本
    AS-->>GW: agent_id
    GW->>Y: update_dingtalk_section：应用条目写入 persistent_agent_id=agent_id
    GW->>GW: 重启钉钉渠道
    GW-->>UI: ok，binding={client_id, agent_id}
```

`attach_connection` 的步骤：

1. 校验配置存在、未隐藏、不是 IM Agent；`channel` 只能是 `feishu` 或 `dingtalk`，`connection_key` 通过 `require_identifier`。
2. 查登记 `(config_id, channel, key)`；没有则生成新 agent_id，在一个事务中插入 Agent 行与登记行。并发的两个首次添加只会有一个插入成功，另一个读到已有记录。
3. Agent 尚无版本且配置有已发布设置时，用 `_prepare_version` 生成快照，调用 `publish_connection_agent`。配置在此期间又发布了一次：若该次发布已给新 Agent 版本（新 Agent 已登记，属于发布的 Agent 集合），添加连接照常成功；否则返回 `CONFLICT`，Gateway 原样报错，用户重试即可。
4. 返回 agent_id。

**发布配置：**

1. 读配置行，记下 revision；读人设；列出 Agent 集合（Web 加全部登记的 IM Agent）。
2. 逐个 `_prepare_version` → `publish_spec`，与该 Agent 当前版本的指纹比较；相同则只记录“无变化”。
3. 调用 `publish_configuration` 一次提交；返回 Web Agent 的版本视图。

**删除同事：**

```mermaid
sequenceDiagram
    participant UI as 页面
    participant GW as Gateway
    participant AS as AgentServer
    participant Y as config.yaml
    UI->>GW: jiuwenmate.colleague.delete(agent_id, mode)
    GW->>AS: jiuwenmate.colleague.connections(config_id)
    AS-->>GW: 全部 IM 连接 Agent
    GW->>Y: 删除 persistent_agent_id 属于这些 Agent 或同事自身的飞书、钉钉应用条目
    GW->>GW: 重启受影响渠道，通知飞书 CLI 对账
    GW->>AS: jiuwenmate.colleague.remove(config_id, mode)
    alt mode = unbind
        AS->>AS: 配置隐藏并停用，数据保留
    else mode = purge
        AS->>AS: 逐个 IM Agent：两个运行时结束工作 → 清理会话列表、计划、CLI、邮件、模板、办公目录、窗口 → 核对目录已删除 → 删除登记与 Agent 行
        AS->>AS: 重新读取连接，处理期间新增的连接；最后删除配置行并写入删除记录
    end
    AS-->>GW: removed
    GW-->>UI: ok
```

**入站检查：** Feishu 绑定解析得到唯一应用后，若 ID 是配置 Agent，则验证 `get_config(namespace_id, agent_id)` 成功；再依据当前唯一 `app_id → persistent_agent_id` 绑定受理。旧飞书连接 Agent 在重绑前仍要求登记的平台和 `connection_key` 匹配。钉钉继续检查 `connection_of` 的登记。检查均发生在存档、Session 创建和请求受理之前，错误时关闭；飞书群接力 `continue_handoff` 同样经过校验。

企业飞书的绑定（`FeishuBinding.enterprise` 为真）在 Agent 没有登记时照旧受理（约束 10）；Agent 已登记给其他连接时仍然拒绝，避免企业飞书借用另一个连接的工作空间。

### 5.8 异常、中断与重试处理

- **绑定：** Feishu `attach` 只验证并返回配置 ID；YAML 保存失败不会留下新 Agent、版本或 workspace。钉钉仍沿用“attach 成功但 YAML 保存失败可能留下未引用连接 Agent”的旧语义。YAML 已保存而渠道重启失败时沿用原错误语义。
- **删除：** YAML 删除部分成功（例如飞书已删、钉钉失败）时返回错误，AgentServer 数据未动，重试会跳过已删的应用。YAML 全部删除后 AgentServer 失败时，同事仍可见、已没有 IM 连接，重试只执行第二步。
- **清除中途失败：** 某个 Agent 的任一清理步骤失败（含目录删除后仍存在）时返回错误，该 Agent 的登记与同事表行保留，重试会再次找到它并重复全部清理；已完成的 Agent 不会恢复。配置行最后删除，因此失败后仍能从列表重试。
- **绑定或删除失败、超时、取消：** 串行化随操作结束释放，包括 AgentServer 无响应（`_connection_request` 的 120 秒超时）、返回错误与请求被取消；之后的绑定与删除照常进行。持有期间同一同事的其他绑定与删除最长等待上述超时。
- **完成但响应丢失：** 原样重试时，`connections` 对已隐藏的同事照常返回其连接，对已删除的同事返回空列表与 `removed: true`；`remove` 对已隐藏同事的 `unbind`、对已删除同事的两种模式都直接返回成功。从未存在的 ID 仍为 `NOT_FOUND`，不会因此删除其他同事的应用。
- **发布冲突：** 返回 `CONFLICT`，全部 Agent 保持原版本；页面沿用现有提示，重新读取后再发布。

### 5.9 并发与一致性

| 竞争 | 处理 |
| --- | --- |
| 两次发布同一配置 | revision 与各 Agent 版本号核对，后提交者 `CONFLICT` |
| 发布与添加连接 | 发布事务核对 Agent 集合未变；添加连接的首次发布核对 `published_revision` 未变；任一方失败返回 `CONFLICT` |
| 发布与飞书 CLI 能力版本 | 沿用现状：双方都以版本号为条件，后提交者失败 |
| 两个钉钉绑定同时保存 | 沿用 PR1 的写锁内读文件、合并、写回 |
| 两个飞书绑定同时保存 | 沿用飞书现有实现（读内存配置后写回），本方案不改；存在与 PR1 修复前钉钉相同的覆盖风险，记入遗留 |
| 删除与在途 IM 消息 | YAML 先删，渠道重启后不再产生新事件；`purge` 前在两个运行时结束该 Agent 的工作 |
| 添加连接与删除同事 | 插入连接的事务核对同事存在且未隐藏；删除同事行的事务核对已无连接，否则 `CONFLICT`。`purge` 删除完已读取的连接后重新读取，处理期间新增的连接；添加连接在准备版本后发现自己的 Agent 已被删除时，移除它重新建立的办公目录并返回 `NOT_FOUND` |
| Gateway 中的绑定与删除 | 按同事 ID 串行（C-9）：绑定先进入时，删除等它写完 YAML，再把这个应用与其他连接一并移除；删除先进入时，绑定在其后询问 AgentServer，得到 `NOT_FOUND`，不写 YAML。不同同事不共用编排锁；渠道自身的重启协调不变。2026-10-26 第三轮前此处未协调，见第 10 节 |

### 5.10 持久化与恢复

新表和新列都在 `agents.sqlite3`，与同事行同库，可在同一事务中提交。发布、添加连接、隐藏都是单事务提交；资源目录在事务前写入，按内容摘要命名，崩溃后留下的未引用目录不影响正式版本。Request 恢复、投递认领按运行 agent_id 和渠道集合工作，不变。

### 5.11 页面交互

- **同事列表：** 仍一项一个配置。`toColleague` 增加 `configId` 与 `connections`；不再调用 `channel.feishu.get_bindings` 和 `channel.dingtalk.get_bindings`。
- **资料页 IM 区：** 改为连接列表（平台图标、应用 ID、“更新密钥”“解除”），底部“添加连接”。更新密钥时平台和应用 ID 锁定；添加连接沿用 `ImAuthorizeDialog`，确认时传 `config_id`，成功后重新读取该同事。
- **删除确认：** 两个选项及说明：“仅解除连接（保留数据，同事从列表移除，无法在页面恢复）”和“全部删除”。“全部删除”沿用现有删除流程，删除各连接的版本、办公目录、会话列表、窗口、定时任务、CLI 与邮件资料；执行记录等现有删除不清理的数据保持原规则（第 9.2 节）。
- **工作台：** 同事有两个及以上连接时，标题区显示工作空间选择器，默认 Web。选择结果决定会话列表、私聊、共享文件、群记录和执行轨迹使用的 agent_id；定时任务、邮件、活跃统计仍用同事句柄。非 Web 工作空间显示提示：在此生成的共享文件，该平台用户也能读取。用户选择 IM 工作空间后，后台发现的 Web 新结果不切换工作空间，只显示“网页有新结果”入口，用户点击后才打开；在 Web 工作空间中仍沿用原有的自动跳转。
- 新增和改动的元素按 `channels/web/AGENTS.md` 加 `jiuwenmate-` 前缀的 `data-testid`；中英文文案同步。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

| 实施项 | 文件或符号 | 修改内容 | 前置 / 验证 |
| --- | --- | --- | --- |
| I-01 | `repository.py`、`models.py`、`service.py` | 新表、新列、发布事务、连接 Agent；服务按 5.2 节区分配置与运行 Agent | V-01～V-05 |
| I-02 | `agent_manager.py`、`web_adapter.py`、`agent_ws_server.py`、`common/schema/message.py` | 群名单与 CLI 对账改用 `list_agents`；`_channel_records` 名称改用 `list_agents`；同事视图带连接；三个内部方法与清除流程；撤回 `binding_check` 分派 | I-01；V-06、V-07 |
| I-03 | `feishu_group_fanout.py`、`dingtalk_inbound.py`、`execution_repository.py`、`dingtalk/configuration.py` | 入站登记检查；撤回 PR1 临时检查 | I-01；V-08、V-09 |
| I-04 | `gateway/channel_manager/web/app_web_handlers.py` | 飞书、钉钉绑定改用 `attach`；新增解除；同事删除改为本地编排并移出两个转发清单；撤回 `_dingtalk_binding_verdict`、`_reject_feishu_agents`、钉钉 `get_bindings` | I-02；V-10、V-11 |
| I-05 | 前端 `jiuwenmateApi.ts`、`types.ts`、`JiuwenMateApp.tsx`、`createFlowState.ts`、`ImAuthorizeDialog.tsx`、`ColleagueProfilePage.tsx`、`ColleagueWorkspacePage.tsx`、`OfficeDashboardPage.tsx`、中英文文案 | 5.11 节 | I-04；V-12 |
| I-06 | 测试 | 新增 `test_colleague_connections.py`；更新 PR1 钉钉测试（撤回的检查）、飞书绑定测试（`config_id` 参数，属飞书负责人）、`test_web_adapter.py` 内部方法清单、前端测试 | 与各项同步 |
| I-07 | 文档 | 见 6.2 节 | 全部实现后 |

需要他人审阅的位置：`feishu_group_fanout.py` 的入站检查、`channel.feishu.bind_agent` 与新的解除方法、飞书相关测试（闫祉君）；`repository.py`、`service.py`、`agent_manager.py`、`web_adapter.py` 与 JiuwenMate 页面（常钰聪）；Gateway 转发清单的检视人。

实际修改（2026-10-26）：

| 范围 | 文件 |
| --- | --- |
| AgentServer | `models.py`、`repository.py`、`service.py`、`agent_manager.py`、`web_adapter.py`、`feishu_group_fanout.py`、`dingtalk_inbound.py`、`execution_repository.py`、`agent_ws_server.py`、`common/schema/message.py` |
| Gateway | `app_web_handlers.py`、`dingtalk/configuration.py`（撤回 `has_feishu_binding`） |
| 前端 | `types.ts`、`jiuwenmateApi.ts`、`JiuwenMateApp.tsx`、`components/ImAuthorizeDialog.tsx`、`components/ColleagueDeleteDialog.tsx`（新增）、`pages/ColleagueProfilePage.tsx`、`pages/ColleagueWorkspacePage.tsx`、`jiuwenmate.css`、中英文文案 |
| 新增测试 | `tests/unit_tests/server/jiuwenmate/test_colleague_connections.py`；前端删除对话框交互测试；第二轮：`tests/jiuwenmateWorkspacePage.test.mjs`（`package.json` 的 `test:jiuwenmate-profile` 增加该文件，`tests/buildJiuwenmateProfile.mjs` 增加工作台页面入口） |
| 第二轮修复 | `repository.py`（父同事事务检查、仍有连接不删配置行、删除记录）、`service.py`（清理顺序与目录核对、`removal_connections`、隐藏可重复、添加连接失败后的目录清理）、`agent_manager.py`（清理顺序）、`web_adapter.py`（删除可重试、重新读取连接）、`ColleagueWorkspacePage.tsx`（IM 工作空间不被后台结果覆盖）、中英文文案；`test_session_scheduler.py` 替身的 `delete_colleague` 接受 `record_removal` |
| 调整的既有测试 | 飞书（闫祉君）：`test_persistent_group_fanout.py` 改用连接 Agent，换应用场景改为企业飞书绑定；`test_feishu_cli_production_wiring.py` 与 `test_app_web_handlers.py` 的绑定替身回答添加连接、参数改为 `config_id`。JM-07/10（常钰聪）：`test_session_scheduler.py` 替身增加 `list_agents`，两项群名单测试改为替换 `list_agents`；`test_web_adapter.py` 内部方法清单、IM 状态与删除用例；`test_web_private_chat.py` 两项删除用例改为调用 AgentServer 的删除。PR1：钉钉接线与配置测试按连接登记重写 |

### 6.2 文档同步

- spec：新增 `S_04_colleague-connections`（配置、连接登记、入站检查、删除模式的契约），实现完成后建立；修订 S_03（绑定参数、撤回 `binding_check`、合入依赖关闭）。
- 架构（已按用户确认修订）：
  - 第 2.1、4.1 节：Web 与飞书共用 canonical Agent 身份、发布版本和工作空间；钉钉保留独立运行 Agent；
  - 第 9.2 节：区分 Web/飞书共享身份与钉钉连接隔离，并分别说明会话和渠道身份边界。
- 开发计划：在 JM-02 的“设计索引”增加本文链接，登记 Song Haoran 为 F_02_02 子范围负责人；同时登记 F_21_02 钉钉子范围负责人。保留 JM-02、JM-21 的整项负责人、状态与验收口径。
- F_21_02：第 9 节合入依赖标为由本文关闭；D-07 标为已由本文 D-09 替代；同时修正状态与执行记录中“未提交”的表述（PR1 已提交为 `1d6f9445`）。

## 7. 兼容与迁移

- **PR2 之前的同事：** 自动成为只有 Web 连接的配置，数据、版本、会话不变，不执行迁移步骤。
- **旧的飞书绑定：** YAML 仍指向旧飞书连接 Agent，升级后继续按旧登记工作；在页面重新绑定后将改为 canonical `config_id`。旧 Agent 的 workspace、窗口、Session 和群记录不自动迁移或删除。
- **旧的钉钉绑定：** 继续使用已登记的独立钉钉 Agent，不修改 YAML 或运行数据。
- **企业飞书：** 新式绑定指向 canonical 配置 Agent；旧版本中未登记的有效配置继续兼容。
- **回滚：** 旧版本代码会把 IM 运行 Agent 行当作普通同事显示在列表中，且不认识新列和新表。发布前须声明不可直接回滚，与 F_21_02 第 7 节的回滚限制合并说明。

## 8. 验证设计、执行记录与结论

### 8.1 验证设计与通过条件

| 验证 ID | 场景 | 通过条件 | 层级 |
| --- | --- | --- | --- |
| F_02_02-V-01 | 添加飞书、钉钉连接；重新绑定同一应用；将应用改绑到另一配置 | 飞书始终指向目标配置的 canonical Agent，不新增 Agent 行、版本或工作空间；钉钉按连接复用或创建独立 Agent；原 Agent 数据保留 | 单测，真实 SQLite 与文件 |
| F_02_02-V-02 | 配置有未发布修改时添加钉钉连接；配置从未发布时添加钉钉连接；绑定飞书 | 钉钉新 Agent 的 Spec 使用已发布人设、不含草稿，未发布配置不生成版本；飞书直接复用配置 Agent，不新建版本 | 单测 |
| F_02_02-V-03 | 发布配置；其中一个 Agent 的模型或资源装配失败 | 全部 Agent 切换到同一修订；失败时全部保持原版本，配置仍有未发布修改 | 单测，模型替身注入失败 |
| F_02_02-V-04 | 发布与添加连接交错；两次发布交错 | 后提交者 `CONFLICT`，不存在只切换了一部分 Agent 的状态 | 单测，控制执行顺序 |
| F_02_02-V-05 | 运行视图与配置操作 | IM Agent 的名称、群回复方式、启停来自配置；对 IM Agent 调用保存、发布、启停返回 `BAD_REQUEST`；列表只含配置 | 单测 |
| F_02_02-V-06 | `unbind` 与 `purge` | `unbind` 后列表不显示、IM 视图停用、数据仍在；`purge` 后全部 Agent、版本、办公目录、窗口、登记与配置都被删除 | 单测与接线替身 |
| F_02_02-V-07 | `purge` 时 IM 运行时有执行中的请求 | 该请求被结束后才删除数据 | 接线测试，执行入口替身 |
| F_02_02-V-08 | 飞书：YAML 绑定到不存在、隐藏或不唯一的配置；历史连接 Agent 绑定到其他应用 | 返回 `REJECTED`，不创建群记录或 Session，不进入普通助手；可见 canonical 配置仅由其当前接收 app 路由 | 接线测试 |
| F_02_02-V-09 | 钉钉：同上；PR1 原有钉钉用例 | 返回 `REJECTED`；PR1 其余行为不变 | 接线测试 |
| F_02_02-V-10 | Gateway 绑定：AgentServer 不可达；YAML 保存失败后重试 | 不可达时不写 YAML；飞书重试仍绑定同一 canonical ID 且不创建 Agent；钉钉重试复用同一连接 Agent | Gateway 接线测试 |
| F_02_02-V-11 | Gateway 删除：YAML 删除失败；AgentServer 失败后重试 | 第一种不改 AgentServer 数据；第二种重试完成且只删除本配置的应用 | Gateway 接线测试 |
| F_02_02-V-12 | 页面：连接列表、添加与解除、两种删除、工作空间切换 | Web 与飞书显示为同一工作空间；钉钉显示独立工作空间；定时任务、邮件、活跃统计使用 Web canonical Agent | 前端单测与构建；浏览器核对视环境 |
| F_02_02-V-14 | `purge` 中某个 IM Agent 的办公目录删除失败一次后重试 | 第一次返回错误且该 Agent 仍可找到；重试成功后其办公目录、窗口、会话列表、CLI 与邮件资料、登记与同事行都不存在 | 单测，真实 SQLite 与文件，注入一次失败 |
| F_02_02-V-15 | `purge`、`unbind` 已在 AgentServer 完成而响应丢失，Gateway 原样重试 | 重试成功；未知 ID 仍返回 `NOT_FOUND`；其他同事的应用条目不变 | Gateway 与真实 Adapter 接线，替身传输丢弃一次响应 |
| F_02_02-V-16 | 添加连接与删除同事交错：检查通过后同事被删除；删除读取连接后新增连接；准备版本时其 Agent 被删除 | 三种交错结束后都没有父同事不存在的登记、Agent 行或办公目录 | 单测，线程与事件控制执行顺序 |
| F_02_02-V-18 | 钉钉、飞书绑定已在 AgentServer 建好连接 Agent、响应未返回时并发删除同事；删除先完成后再绑定；绑定先完成后删除；绑定失败、超时、取消后再删除或绑定；另一同事同时绑定 | 最终 YAML 不含指向已删除 Agent 的应用；同事、运行 Agent、登记与办公目录与最终操作一致；没有“返回成功而目标已失效”；另一同事不等待且不受影响 | Gateway 处理器与真实 Adapter 接线，替身传输，真实临时 SQLite / YAML |
| F_02_02-V-17 | 页面：用户选择 IM 工作空间后，轮询发现 Web 新结果 | 选择器保持 IM；历史与发送请求使用 IM Agent；显示新结果入口，点击后才切到 Web 会话 | JSDOM 中渲染真实组件 |
| F_02_02-V-13 | 回归 | JM-02、JM-07、JM-08、JM-10、JM-14、F_21_02 既有测试与前端测试通过（既有失败单独记录） | 单测 |

### 8.2 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 | 实际结果 | 未覆盖项 |
| --- | --- | --- | --- | --- |
| 2026-10-26 / 基线 | HEAD `a82621aa` 的 `git archive` 快照；本地 core `b203e7e85` 的 `.venv`，Python 3.11，`JIUWENSWARM_DATA_DIR` 指向临时目录 | `pytest tests/unit_tests/server/jiuwenmate tests/unit_tests/gateway/test_persistent_group_fanout.py tests/unit_tests/gateway/test_app_web_handlers.py tests/unit_tests/gateway/test_dingtalk_cron_routing.py tests/unit/channel/test_dingtalk_persistent.py tests/unit/channel/test_dingtalk_file.py tests/unit_tests/server/test_config_adapter_permission_reload.py`（参数同 F_21_02 第 8.2 节） | 934 passed、10 failed、1 skipped | 10 项既有失败：`test_bash_runtime.py` 7 项（日志可见子进程找不到 `python`，退出码 127）、`test_agent_mail_runtime.py` 1 项、`test_resource_assembly.py` 知识页发布 1 项、`test_persistent_group_fanout.py::test_missing_published_configuration...` 1 项 |
| 2026-10-26 / V-01～V-11、V-13 后端 | 本地工作区，环境同上 | 同上命令 | 949 passed、9 failed、1 skipped；与基线逐项对比无新增失败。基线中的 `test_missing_published_configuration_rejects_before_group_or_session_creation` 转为通过：未登记 Agent 先被连接检查拒绝 | 9 项失败均为基线既有项 |
| 2026-10-26 / 新增用例 | 同上 | `pytest tests/unit_tests/server/jiuwenmate/test_colleague_connections.py`；`test_dingtalk_production_wiring.py` | 11 passed；28 passed | 两种交错用替换 `_prepare_version` 的方式构造；`purge` 用例在第二个运行时中挂起一个请求后删除 |
| 2026-10-26 / 集成与渠道回归 | 同上，快照与工作区分别执行 | `pytest tests/integration_tests/jiuwenmate tests/unit_tests/channel/test_web_channel_jiuwenmate_stream.py tests/unit_tests/channel/test_attachment_persist.py tests/unit_tests/gateway/test_channel_manager_file_fanout.py tests/unit_tests/gateway/test_im_session_input.py tests/unit_tests/gateway/test_session_input_forwarding.py tests/unit_tests/e2a/test_chat_id_integration.py tests/unit_tests/agentserver/test_ws_send.py` | 两者均为 163 passed、4 failed、1 skipped，失败项相同 | 4 项既有失败（bash 与写入意图持久化，环境相关） |
| 2026-10-26 / V-12 前端 | Node 24.19.0，`package.json` 原样执行 | `npm run test:jiuwenmate-*`（12 个脚本）、`test:settings-panel`、`build`；`git diff --check` | 106 passed（改动前基线 104 项全部通过）；设置页 64 passed；构建通过，仅既有 chunk 大小提示；diff 检查通过 | 工作台的工作空间切换没有自动化覆盖；未做浏览器核对 |
| 2026-10-26 第二轮 / 复现 | 修复前的本地工作区；审阅方复现脚本复制到 scratchpad 运行，`JIUWENSWARM_DATA_DIR` 指向临时目录 | 后端四个场景脚本；工作台 JSDOM 脚本 | 与审阅方一致：两种删除丢失响应后重试为 `NOT_FOUND`；清理失败后重试返回成功而办公目录残留；并发添加连接留下 1 条孤立登记与 1 个孤立 Agent 行；选择飞书空间后被改回 Web，后续历史请求发往 Web | — |
| 2026-10-26 第二轮 / V-14～V-16 | 修复后的本地工作区，环境同第一轮 | `pytest tests/unit_tests/server/jiuwenmate/test_colleague_connections.py` | 20 passed（新增 9 项：清理失败后重试 2 项、丢失响应后重试 2 项、三种交错 3 项、有连接时拒删 1 项、删除状态区分 1 项）。在副本中逐项撤回修复后，对应用例均失败：行先删、无目录核对、隐藏同事严格查询、无删除记录、无父同事检查、无目录回收、不重新读取连接 | 交错用替换仓库或服务方法并以线程事件控制；未覆盖多个 AgentServer 进程同时删除 |
| 2026-10-26 第二轮 / V-17 | 同上，Node 24.19.0 | `npm run test:jiuwenmate-profile`（含 `tests/jiuwenmateWorkspacePage.test.mjs`） | 24 passed（新增 2 项：IM 空间保持、历史与发送发往飞书 Agent、点击入口才切到 Web；Web 空间仍自动打开新结果）。临时撤回修复后第 1 项失败，恢复后通过 | JSDOM 渲染真实组件，聊天接口与定时器为替身；未做浏览器核对 |
| 2026-10-26 第二轮 / 回归 | 同上 | 审阅方 9 个后端文件；第一轮的完整后端集合；集成与渠道集合；12 个前端脚本、`test:settings-panel`、`build`、`git diff --check` | 473 passed；958 passed、9 failed、1 skipped（9 项均为 HEAD 基线既有失败，无新增）；163 passed、4 failed、1 skipped（与基线相同）；前端 108 passed、设置页 64 passed、构建与 diff 检查通过 | 同第一轮 |
| 2026-10-26 第三轮 / V-18 | Swarm `a82621aa` 上的本地工作区；本地 core `b203e7e85` 的 `.venv`，Python 3.11.17；`PYTHONPATH` 含 Swarm、Core 源码与既有 `/private/tmp/jiuwen-dingtalk-test-deps`，`PATH` 含 Core `.venv/bin`；`JIUWENSWARM_DATA_DIR` 指向临时目录，未安装或替换依赖 | `python -B -m pytest -q --tb=short --asyncio-mode=auto -o addopts='' -o log_cli=false -p no:cacheprovider tests/unit_tests/server/jiuwenmate/test_colleague_connections.py` | 44 passed，新增 24 项：绑定先进入与两种删除交错 4 项、删除先进入与绑定交错 4 项、已保存绑定随后删除 2 项、两种操作的异常 / 传输超时 / 取消后继续操作 12 项、另一同事不被编排锁阻塞 2 项。补丁前仅运行 `-k test_gateway_serializes_a_binding_with_colleague_deletion` 得到 4 failed、40 deselected，补丁后全部通过 | 真实 Gateway 处理器、真实 Adapter、临时 SQLite 与 YAML；AgentServer 传输及渠道重启为替身，无 SDK 网络；传输超时用受控等待的实际超时构造；不覆盖跨进程 |
| 2026-10-26 第三轮 / 后端与集成回归 | 同上 | 本节首行的完整后端集合，以及“集成与渠道回归”行的集合，pytest 参数同本轮 V-18；`git diff --check` | 后端 985 passed、6 failed、1 skipped；集成与渠道 163 passed、4 failed、1 skipped；diff 检查通过。单测 6 项与第三轮前审阅的干净 HEAD 快照逐项相同：邮件 provider 1 项、Bash 3 项、CLI 进程终止 1 项、知识页发布 1 项；不是新增测试失败 | 本轮未修改前端，未重跑其测试与构建；前端源码内容与第二轮验证后保持一致。仍未做浏览器、原生 PA 完整执行和真实平台联调 |
| 2026-10-26 第三轮 / 集成失败对照 | 干净 HEAD `a82621aa` 的 `git archive` 快照；Core、补充依赖与进程环境同本轮 | 原样运行本轮失败的 4 个测试节点：`test_bash_feishu_cli_real_core.py::test_published_agent_can_execute_bash_in_its_office`；`test_web_real_core.py` 中的越界只读参数、写入意图持久化、意图提交失败阻止副作用三项 | 4 failed，测试节点与工作区相同。历史第二轮的 958 / 9 等结果仍保留其原环境与适用范围，不用本轮环境下的数字覆盖历史记录 | 仅对照失败节点，不是再次执行整个 HEAD 集合 |
| 2026-10-26 推送前复核 | Swarm `a82621aa` 上同一实现工作区；本地 core `b203e7e85`，Python 与依赖路径同第三轮；临时数据目录 | 第三轮后端完整集合；Node `--run test:jiuwenmate-*`（12 个脚本）、`--run test:settings-panel`、`--run build`；`git diff --check` | 后端 985 passed、6 failed、1 skipped，失败节点与第三轮相同；前端 108 passed、设置页 64 passed，构建通过（既有 chunk 大小提示）；diff 检查通过 | 未再次运行集成集合，沿用第三轮 163 passed、4 failed、1 skipped；原生 PA 与真实平台未验收。预览环境当前模型的分词器准备失败见第 9.2 节 |

### 8.3 验证结论

- 第一轮结论（已由第二轮检视推翻，保留原文）：“C-1～C-6 在真实 SQLite、文件与替身模型 / 渠道下成立”。第二轮检视复现了 C-5 相关的删除重试缺陷、添加连接与删除的孤立登记以及工作空间被后台结果覆盖，该结论不再成立，以第二轮修复后的记录为准。
- 第二轮修复后已证明范围（替身环境）：C-7 的“失败后可再次找到并完成”与“完成后重试成功、未知 ID 仍拒绝”；C-8 的三种交错不留孤立登记、Agent 行或办公目录；工作台在 IM 空间不被后台结果改写，历史与发送发往所选 Agent；第一轮已有用例在修复后仍通过。C-1～C-6 只有第一轮用例与第二轮回归的证据，没有针对新失败场景之外的补充验证。
- 第三轮修复后已证明范围（替身环境）：C-9 在单个 Gateway 的真实处理器与真实 Adapter 接线上成立，覆盖飞书、钉钉与两种删除的先后顺序、异常 / 传输超时 / 取消后的继续操作、其他同事和普通应用的保留；断言核对实际 YAML、Agent 行、登记、办公目录及结果，不只检查返回值。第二轮的 20 个聚合专项用例仍通过。
- 未覆盖：浏览器中的连接列表、删除对话框和工作空间切换；原生 PA 执行；真实飞书与钉钉应用的绑定、解除与入站；跨进程的 Gateway 与 AgentServer 联调（第二轮的丢失响应用例中 Gateway 调用的是同进程真实 Adapter，不经网络）；多个 AgentServer 进程同时操作同一数据库。
- 交付判断：第二轮五个问题与第三轮 Gateway 保存窗口在本地组件和接线（替身）验证中已修复；合入前仍需浏览器核对，并由相关负责人检视第 6.1 节所列位置；真实平台与原生 PA 完整执行仍不能声明已验收。

## 9. 风险与已知遗留

### 9.1 设计风险

| 风险 / 触发条件 | 影响 | 应对 | 核实方式 |
| --- | --- | --- | --- |
| 连接较多时一次发布耗时变长 | 发布请求超时 | 逐个装配，内容相同的资源目录复用 | V-03 记录耗时；必要时再评估 |
| 同一群里有同一配置的两个飞书连接 | 群名单出现两个同名成员，按名字 @ 有歧义 | 首版接受，文档说明 | 联调时观察 |

### 9.2 已知遗留

| 遗留项 | 性质 | 影响与处置 | 后续入口 |
| --- | --- | --- | --- |
| 已解除连接与已隐藏同事的数据没有查看入口 | 有意取舍（约束 6） | 数据在磁盘上保留；同一配置重新绑定同一应用后可见 | 产品需要时另行设计 |
| 定时任务、邮件授权、活跃统计不按连接切换 | 有意取舍（约束 5） | IM 连接的活跃数据不计入同事页面 | 后续评估 |
| 飞书绑定沿用读内存配置后写回 | 范围外（飞书负责人） | 并发绑定可能互相覆盖 | 由飞书负责人参照 PR1 钉钉修复评估 |
| 企业飞书未纳入连接登记 | 有意取舍（约束 10） | `channels.feishu_enterprise` 绑定的 Agent 若同时被 Web 使用（例如直接写入同事句柄），企业飞书用户可以读到 Web 私聊产生的共享文件，与 PR2 前的跨连接问题相同；绑定到其他已登记连接的 Agent 会被拒绝 | 由飞书负责人提供企业飞书的“添加连接”入口后，去掉豁免并纳入 C-2 |
| 真实飞书、钉钉联调 | 未验证 | — | 测试应用就绪后 |
| 当前预览模型的分词器准备失败 | 既有发布链路的运行限制；非本 PR 引入 | 模型 API 别名 `deepseek/deepseek-v4-flash-0731` 被现有推断规则作为 HuggingFace 仓库 ID；所请求分词器地址返回 401，本地无缓存，`cache_formal_tokenizer` 复现 `INVALID_CONFIG: tokenizer_revision_unavailable`，创建员工被拒绝 | 单独核实模型与分词器映射；本次未修复，不声明真实模型创建或执行通过 |
| Gateway 中绑定与删除并发 | 2026-10-26 第三轮修复（C-9，第 10 节）；原性质为未处理 | 原影响：删除流程移除 YAML 之后完成的绑定，会留下指向已删除同事 Agent 的应用条目，绑定却报告成功。修复后在单个 Gateway 进程内不再出现 | 多个 Gateway 进程同时写同一份渠道配置不在部署范围内，未提供跨进程保证 |
| `purge` 不清理执行记录等数据 | 沿用现有删除范围 | Session、Request、执行事件、候选输出与投递记录，权限审批与群检索游标保留在数据库中，没有页面入口；界面文案已写明“执行记录不随之删除” | JM-02 / JM-07 负责人评估删除范围时一并处理 |

## 10. 设计演进与修订

### 2026-10-26 实现中的调整

- 原结论与适用范围：第 5.7 节原写“添加连接期间同事被重新发布时返回 `CONFLICT`”；第 5.3、5.7 节的删除只移除指向 IM Agent 的应用。
- 新证据与原因：新 Agent 一经登记就属于发布的 Agent 集合，并发发布会直接给它新版本，此时报错没有意义；PR2 之前保存的绑定指向同事的 Web Agent，删除后会残留。
- 最终变化：添加连接在新 Agent 已有版本时照常成功；删除同时移除指向同事自身 Web Agent 的应用。另有两处实现选择：飞书绑定保留“同一 Agent 只出现在一个应用条目中”的原有过滤；`FeishuBinding` 增加 `enterprise` 字段以实现约束 10。
- 旧结论的效力：已替换，当前规则见第 5.7 节与 S_04。
- 同步：开发期间上游合入 `337db274`（员工权限与群回复方式），`permission_profile` 作为设置随发布进入每个运行 Agent，无需另行处理。
- 验证：见第 8.2 节。

### 2026-10-26 第二轮检视：删除重试、并发孤立与工作空间切换

- 原结论与适用范围：第 5.7、5.8 节认为“配置行最后删除，失败后可重试”“删除的每一步都可重复”；第 5.9 节只考虑了发布与添加连接的竞争；第 5.11 节的工作台沿用原有“发现新结果即跳转”。
- 新证据（审阅方复现，本地重放一致）：
  1. 清除中某个 IM Agent 的行与登记先被删除，随后办公目录删除失败；重试时找不到该 Agent，返回成功而目录残留。`WorkspaceStore.remove` 以忽略错误的方式删除目录，真实失败时也不会报错。
  2. 用户选了飞书工作空间后，轮询发现 Web 会话的新结果，页面把工作空间改回 Web，随后的历史请求也发往 Web Agent。
  3. `purge` 或 `unbind` 已完成而响应丢失时，原样重试在连接查询处得到 `NOT_FOUND`（同事已删除或已隐藏），无法成功。
  4. 添加连接通过服务层检查后暂停，另一方删除同事，恢复后插入事务仍写入 Agent 行与登记，留下父同事不存在的对象。
  5. F_08 仍把 `persistent_agent_id` 描述为同事本身的 `agent_id` 并写明不建绑定表。
- 修复方案（不改变第 4 节决策与 S_04 的公开接口）：
  1. 每个 Agent 的清理顺序改为：两个运行时结束工作 → 会话列表、计划、CLI、邮件、模板、办公目录、窗口 → 核对模板与办公目录已不存在（否则 `CLEANUP_FAILED`）→ 在一个事务中删除版本、登记、群访问与同事表行。行删除是最后一步，失败后对象仍能被找到。
  2. 工作台在 IM 工作空间中不再因后台结果切换空间，改为显示新结果入口；Web 工作空间保持原行为。
  3. 新增 `removed_colleagues` 删除记录，与配置行同一事务写入。内部 `connections` 接受已隐藏的同事，对已删除的同事返回 `removed: true`；`remove` 对已完成的操作直接成功。
  4. 插入连接的事务核对父同事；删除同事行的事务核对已无连接；`purge` 在删除配置行前重新读取连接；添加连接在发现自己的 Agent 已被删除时移除其重新建立的办公目录。
  5. F_08、开发计划中 JM-08 的绑定描述标注被本文与 S_04 替代的范围，保留历史决定与验证。
- 旧结论的效力：第 5.7～5.9、5.11 节已按上述方案修订；第一轮验证结论见第 8.3 节说明。
- 同步：S_04 第 3～5 节（内部方法对已完成删除的结果、删除记录、无孤立连接）；F_08 与开发计划的替代说明。
- 实现状态：上述五项均已实现，第 5.2、5.5、5.7～5.9、5.11 节与 S_04 已同步。另发现第 5.2 节第一轮记载的 `AgentManager.end_agent_work` 并未实现，已更正为实际做法。
- 验证：见第 8.2 节“第二轮”各行；浏览器、原生 PA 与真实平台仍未验证。

### 2026-10-26 第三轮检视：Gateway 保存绑定前的窗口

- 原结论与适用范围：第二轮在 AgentServer 的数据库事务中核对父同事、在删除前重新读取连接，解决了“添加连接与删除交错留下孤立登记、Agent 行与办公目录”。第 5.9 节把 Gateway 中绑定与删除的交错记为遗留，判断为“入站拒绝、不泄露数据”。
- 新证据（审阅方复现，本地重放一致）：钉钉绑定的 `attach` 已在 AgentServer 建好连接 Agent，响应暂未返回；此时另一请求 `purge` 了该同事，删除同事、连接 Agent 与登记并返回成功；随后 Gateway 用返回的旧 `agent_id` 写入 YAML 并报告绑定成功。结果是两个操作都返回成功，YAML 却新增了指向已删除 Agent 的应用：界面显示的绑定不成立，删除也没有清掉这个应用，后续消息全部被入站拒绝。飞书绑定同样是先 `attach`、后保存，存在同一窗口（以本轮测试核验）。数据库层的检查无法覆盖这一窗口，因为 `attach` 在删除开始前已经成功完成。
- 修复方案：Gateway 为每个同事 ID 保留一把 `asyncio.Lock`，`channel.dingtalk.bind_agent`、`channel.feishu.bind_agent` 与 `jiuwenmate.colleague.delete` 在提取非空同事 ID 后、第一次询问 AgentServer 之前取得它，直到 YAML 写入、渠道重启和响应发出后释放（C-9）。在三个方法注册处统一使用 `_serialize_colleague_operation` 包裹原处理器；绑定取 `config_id`，删除取 `agent_id`，参数错误仍交给原处理器返回。不另做事前查询或等待。
  - 绑定先进入：删除等待绑定写完，再读取连接（已含新 Agent），把该应用与其他连接一起移除。两个操作都成功，最终没有残留。
  - 删除先进入：绑定在删除完成后询问 AgentServer，得到 `NOT_FOUND`，不写 YAML、不保存凭据。
  - 失败、超时、取消：`async with` 在异常与取消时释放锁，后续操作不被永久阻塞。
- 适用边界：只在单个 Gateway 进程内成立，与渠道配置由一个 Gateway 管理的现有部署一致；不扩展为跨进程保证。按应用解除（`unbind_agent`）不带同事 ID，不参与串行；它只删除带 `persistent_agent_id` 的条目，与绑定交错时结果取决于先后，均不留下指向已删除 Agent 的条目。锁对象在当前处理器注册生命周期内按请求中的同事 ID 留存。
- 公共接口：不变。S_04 增加不变量 10 与限制说明。
- 旧结论的效力：第 5.9 节相应行与第 9.2 节遗留已更新；第二轮的数据库层修复仍有效。
- 断点续接与实际落地：中断时只有本节方案、C-9 / S_04 不变量 10 与 V-18 设计，代码和测试尚未修改。续接后在原 Gateway 处理器注册处增加 `_serialize_colleague_operation`，共用按同事 ID 区分的锁；在既有 `test_colleague_connections.py` 增加 24 项接线回归，没有修改 AgentServer、Core 或前端。原复现脚本在释放 attach 响应前等待删除完成，串行化后会让脚本自身互相等待；正式用例先断言删除未越过编排边界，再释放响应并等待两个操作，既能在补丁前失败，也能验证补丁后的合法顺序。
- 验证：见第 8.2 节“第三轮”记录。

### 2026-10-28 Web 与飞书共享 Agent 身份

- 原结论与适用范围：2026-10-26 的 D-01～D-09 为每个 IM 连接创建独立运行 Agent；飞书配置的 `persistent_agent_id` 因此与 Web Agent ID 不同。
- 新问题：飞书请求使用另一 Agent ID，导致 JiuwenSwarm Web 与飞书不能按同一 Agent 访问群记录、窗口和工作空间；此处与用户对“一个 Agent 同时服务 Web 和飞书”的预期不符。
- 最终决定：飞书绑定写入同事的 canonical `config_id`，`attach_connection` 不创建 Agent 行、版本、workspace 或连接登记；飞书和 Web 共用版本与工作空间，会话仍按已有 conversation/session key 隔离。飞书入口仍依据当前唯一 `app_id → persistent_agent_id` 绑定校验。钉钉维持独立连接 Agent。
- 兼容：既有飞书配置在重新绑定前继续使用原 ID；重新绑定后使用 canonical ID。旧飞书 Agent 的数据库记录、窗口、Session 和文件保留，不自动迁移或删除。钉钉数据与路径不变。
- 实现状态：代码与文档正在本次工作区修改；本次未运行测试或真实飞书联调。

## 11. 2026-10-29 草稿：钉钉接入 canonical Agent

> 本节是待评审的目标设计，不代表当前代码或 S_04 契约已经变化。目标是 JiuwenSwarm Web、飞书、钉钉共用一个 canonical Agent；Session 上下文和渠道凭据保持隔离；群聊产物保存在来源 Session，并按来源群访问关系与跨群审批控制读取和分享。钉钉请求不继承飞书专属授权和工具。实现前需确认本节详细方案，并同步 S_04 与架构文档。

### 11.1 背景、目标与边界

当前 D-10 让 Web 与飞书指向同一个同事 canonical Agent；钉钉仍由 `attach_connection` 创建专属 Agent。由此，钉钉请求不能按该 Agent 身份检索飞书群访问记录，也不能直接读取 canonical Agent 工作空间中的文件。另一方面，现有最终产物集中在 Agent 级 `output/`，群请求的 `workspace_read` 可读取共享工作空间；文件没有来源群标记，跨群消息审批也不会拦截文件读取或分享。

目标场景：同一个同事分别将其飞书机器人和钉钉机器人拉进各自群聊。用户在钉钉群提出问题后，Agent 可在授权范围内检索飞书群的已归档消息，或检索飞书群 Session 下生成的产物；命中其他来源群的消息或文件时，逐来源群向所有者申请跨群分享审批。

本方案共用 Agent ID、配置、发布版本和工作空间根目录；不同平台、应用和会话的聊天上下文与认证凭据保持隔离。群聊最终产物按来源 Session 保存，不使用 Agent 级共享 `output/`。跨渠道检索仅针对 Agent 当前获准访问的群聊消息与群聊产物，不开放其他平台的私聊历史，也不自动把飞书会话历史注入钉钉 Session。每个 Agent 每个平台暂按一个应用绑定设计，允许同一 Agent 分别绑定一个飞书应用和一个钉钉应用。

### 11.2 方案概览

```mermaid
flowchart LR
    W[JiuwenSwarm Web] -->|canonical agent_id| A[Persistent Agent 配置与发布版本]
    F[飞书 app_id] -->|绑定 canonical agent_id| R[渠道路由与绑定登记]
    D[钉钉 client_id] -->|绑定 canonical agent_id| R
    R -->|channel + app_id + agent_id| Q[Request / route_snapshot]
    Q -->|会话按渠道与会话键隔离| S[(Sessions / Windows)]
    Q -->|按请求渠道筛选工具和凭据| X[单次 Execution]
    X -->|写入当前会话| O[Agent workspace / sessions/session_id/output]
    A -->|agent_group_access| G[授权群检索]
    M[(共享群归档：每群一份，位于 Agent workspace 外)] --> G
    O --> G
    G --> P[每来源群、每目标会话审批]
    P -->|批准后返回对应内容| T[原目标渠道与会话]
```

图中 Agent workspace 保存 Agent 级 Skill / Resource 和各 Session 的独立文件；群消息及附件由宿主在 Agent workspace 外按群只保存一份。`agent_group_access` 决定 Agent 可检索哪些群归档。普通群文件工具只访问当前 Session；其他群的消息或产物必须通过显式跨群检索，并在所有者批准后才进入原目标请求。

### 11.3 关键决策

#### D-11 三个渠道使用同一 canonical Agent

- Web、飞书与钉钉的绑定都解析为同一配置 `agent_id`。新钉钉绑定不创建第二个 `colleagues` 运行行、独立发布快照或独立办公目录；`attach_connection` 对两种 IM 渠道都幂等返回 canonical Agent ID。
- 渠道应用仍须逐个登记，并同时满足渠道、应用 ID、canonical Agent 和当前配置文件绑定关系。保持每个 Agent 每个平台最多一个活动应用；相同 Agent ID 可同时出现在不同平台的绑定中。
- Web 是配置行对应的运行身份，IM 绑定登记只记录渠道应用到 canonical Agent 的关系。解除钉钉应用只解除该绑定，不隐藏或删除 Web / 飞书 Agent，也不删除共享文件。
- 依据：用户已确认 Web 与飞书共用 Agent，并要求钉钉接入同一 Agent；现有请求路由已携带平台与应用身份，可以按渠道区分入口。

#### D-12 Session 隔离、群产物按来源会话保存

- 每条请求仍按 `(namespace_id, agent_id, conversation kind, channel, conversation_key)` 定位 Session。钉钉会话、飞书私聊和各自平台群聊不共用上下文；历史群消息需由跨群搜索工具明确查询。
- Agent 仍有一个 canonical 工作空间，保存 Agent 级 Skill、Resource 等共享资产；每个 Session 有自己的目录，中间草稿和最终产物都保存在 `sessions/<session_id>/`，最终产物位于 `sessions/<session_id>/output/`。普通 Session 文件工具只访问当前 Session 与明确发布的 Agent 级共享资产，不访问其他 Session。逻辑布局如下：
  ```text
  <agent_workspace>/
    skills/                    # Agent 级
    resources/                 # Agent 级
    sessions/<session_id>/     # 会话级
      output/                  # 本 Session 的最终产物
  ```
  不再建立 Agent 级共享 `output/`，也不把一个群的文件直接放进另一个群的 Session。
- 群消息与附件继续由宿主放在 Agent workspace 外的共享群归档中，每个群只存一份：`jiuwenmate/group_messages/<group_id>/`。`agents.sqlite3` 中的 `agent_group_access` 记录 Agent 与群的有效访问关系；归档不复制进 Agent 或 Session 目录。
- 群 Session 关联其冻结的渠道、应用和会话标识。普通文件工具只能读取当前 Session 下的文件和明确发布的 Agent 级共享资产；跨群访问通过独立的群产物检索流程，不能通过路径遍历访问其他 Session。
- **本草稿建议：** Web 私聊及 IM 私聊产生的文件默认属于其来源私有会话，不出现在群产物搜索中；要分享进群，所有者需对明确的来源和目标作出授权。该默认策略待评审确认。
- 旧 Agent 级 `output/` 文件缺少来源 Session / 来源群事实，不自动归入任一群，也不向群检索开放。旧钉钉专属 Agent 的 Session 与文件继续保留，不自动复制到 canonical Agent。

#### D-13 平台专属工具和凭据按请求渠道隔离

- 按持久化 `RequestRouteSnapshot.channel` 与 `app_id` 建立可信的请求级能力边界。群 Session 的会话渠道是通用 `group`，不能用它判定平台；必须使用 route snapshot 中冻结的 `feishu` / `dingtalk`。
- Agent 的共同人设、模型与渠道中立工具来自同一发布配置。构造 Invocation 时按渠道投影工具与提示词：飞书专属工具、Skill 提示和 CLI 环境不挂载到钉钉请求；钉钉应用密钥留在 Gateway 渠道运行时，不注入模型或共享 Bash 环境。Web 与飞书沿用现有能力行为，钉钉只获得渠道中立能力和共享工作空间访问。
- `lark-cli` 当前按 `(namespace_id, agent_id)` 寻址运行目录。实施时须增加渠道 / 应用限定或请求级环境策略，确保钉钉 Bash 没有飞书 CLI 配置目录、凭据文件或可调用的飞书命令。仅隐藏系统提示中的命令名称不构成隔离。
- 群请求的 `workspace_read` 还须按当前 Session 收窄到该群目录；`read_file`、`list_files`、`share_file` 及产物下载均须由宿主按来源 Session 校验。其他 Session 的文件只能经跨群产物检索和审批路径访问。
- 用户选择不引入 Bash 沙箱，并希望通过系统提示词告知 Agent 只使用当前 Session 的 `sessions/<session_id>/output/`；宿主同时向 Invocation 提供当前目录路径。`share_file` 使用该 Session 下的工作空间相对路径。这只能作为行为约定：当前 Bash 在服务账号权限下运行，路径提示无法阻止 Shell 或子进程读取其他 Session 文件。实现和文档不得将其表述为强制权限隔离；若要求防止越权访问，仍需后续引入沙箱或禁用群聊 Bash。
- 所有重试与恢复执行沿用原 Request 中冻结的渠道路由，不依据当前通道配置推导或扩大权限；缺少路由或无法校验绑定时按失败关闭处理。

#### D-14 同一 Agent 可检索其已授权群的消息和产物

- `agent_group_access` 继续以 canonical `agent_id` 记录群授权，并保留 `app_id`、平台群映射和 `visible_from`。同一 Agent 在两个渠道分别入群后，检索服务先按活动授权关系读取 workspace 外的共享群消息归档，再按该来源群关联到的 Session 检索其产物；消息归档仍只有一份，产物只保存在其 Agent Session 下。
- 产物索引保存 `namespace_id`、canonical `agent_id`、`session_id`、稳定 `group_id`、来源 `channel/app_id`、工作空间相对路径、文件指纹和生成时间。搜索以该来源事实为准，要求 Agent 当前仍有来源群的有效访问授权，并核对 `visible_from`、Session 路由、文件指纹和状态。来源不明、Session 与来源群不匹配、授权撤销或越过可见起点的产物一律不可检索。
- 目标群对本群 Session 下文件可按当前群权限读取；跨群消息和文件通过所有者专属审批卡。一次审批只对应一个来源群和一个目标渠道 / 应用 / 会话；一次批准、永久授权与拒绝沿用现有语义。查询可含多个关键词，命中多个来源群时仍每群一张审批卡。
- 所有者审批预览列出来源群、目标会话、文件名、类型、大小和可供所有者核验的内容预览；预览只进入所有者审批界面。目标 Execution 在批准前不得获得文件正文或可下载路径。批准固定文件指纹；若恢复前文件已变化或删除，必须重新审批。永久授权记录增加资源类型；既有仅针对群消息的授权不自动扩大到文件产物，所有者可单独批准该来源到目标的文件分享。
- 该能力只覆盖群公共归档，不扩展为 Feishu 私聊历史读取，也不把 Agent 加入某个平台解释为允许其他 Agent 或用户直接读取其私聊内容。

### 11.4 连接登记与接口调整

当前 `colleague_connections` 以 `(namespace_id, agent_id)` 为主键，因此同一个 Agent 不能登记飞书和钉钉两条连接；`connection_of(namespace_id, agent_id)` 也隐含单连接假设。草稿方案将其改为多绑定记录：

- 每条记录包含绑定 ID、`namespace_id`、`config_id`、运行 `agent_id`、`channel`、`connection_key`、绑定状态和时间。新 canonical 绑定的 `agent_id == config_id`；历史专属 Agent 记录保留其旧 `agent_id` 并标记为已脱离的历史数据。
- 活动绑定对 `(namespace_id, config_id, channel)` 保持唯一，对平台应用键实施唯一校验；Agent ID 可跨不同渠道重复。YAML 仍是当前接收应用路由的配置事实，数据库登记用于拒绝手工错绑、过期或不匹配的路由。
- 以精确查询 `connection_for(namespace_id, agent_id, channel, connection_key)` 或等价的多条记录 API 代替入站路径对单条 `connection_of` 的依赖。飞书与钉钉入站均校验当前 YAML 指向的 Agent 与活动绑定记录完全一致；Web 仍直接使用配置 Agent。
- `list_agents`、`connections` 和发布流程只把 canonical Agent 展示、发布一次；历史脱离 Agent 不作为当前连接或同事展示，但由删除流程追踪，避免留下无法清理的数据。

### 11.5 既有钉钉绑定迁移

迁移采用显式重新绑定，不在升级启动时静默切换应用：

1. 数据库迁移保留现有钉钉专属 Agent 行、快照、Session、窗口、办公目录和群访问记录；新增多绑定关系及历史脱离状态，不合并 Agent 对话或文件。
2. 用户在同事页面把既有钉钉应用重新绑定到该同事时，Gateway 串行处理同事级操作；服务端为 canonical Agent 建立该应用的活动绑定并返回 canonical ID，随后 Gateway 保存 `persistent_agent_id`。
3. 保存成功后，将旧专属 Agent 的对应应用标为历史脱离并从活动列表隐藏；其原有的活动群访问记录可按精确 `app_id` 复制到 canonical Agent，保留 `visible_from`、状态及验证事实，使已归档的钉钉群仍可被同一 Agent 搜索。重复执行不得扩大授权范围。
4. 保存失败时，原 YAML 和旧绑定继续工作；重试使用同一个 canonical 绑定。绑定切换完成后，旧会话、窗口与文件保留在历史 Agent 下，不自动合并；新钉钉会话与新产物进入 canonical Agent。
5. 同事 `purge` 清理 canonical Agent 与其记录的历史脱离 Agent；单独解除钉钉绑定只停止该应用收发，保留 Agent、历史和共享工作空间。

如果配置写入与登记状态不能通过现有 Gateway 串行锁实现可重试顺序，应加入明确的 `pending / active / legacy_detached` 状态及幂等确认步骤；任何不确定状态均不得被入站路由接受。此处是实现时必须验证的故障窗口。

### 11.6 实施影响与顺序

| 实施项 | 主要位置 | 目标变化 | 依赖 / 独立验证 |
| --- | --- | --- | --- |
| I-20 | `repository.py`、`models.py`、DB schema migration | 连接关系支持 canonical Agent 多渠道绑定，并保留历史脱离 Agent | 真实临时 SQLite；旧库升级与重启读回 |
| I-21 | `service.py`、`web_adapter.py`、Gateway Feishu / DingTalk bind handlers | 两渠道 attach 返回 canonical ID；新增精确多绑定查询、解除与清理语义 | 服务端及 E2A/Gateway 重试测试 |
| I-22 | `feishu_group_fanout.py`、`dingtalk_inbound.py`、配置解析器 | 两种 IM 入站均按 app 与 channel 精确核验到同一 Agent ID；同 Agent 跨平台绑定合法 | Feishu 与 DingTalk 入站接线测试、错绑拒绝 |
| I-23 | `execution_driver.py`、`spec_provider.py`、`bash_runtime.py`、`lark_cli_runtime.py`、WorkspaceAccess / Core 接口 | 依据 Request route snapshot 构造渠道能力视图；群文件工具限定当前 Session；提示词标明 Session 产物路径，并记录 Bash 无强隔离边界 | 通道能力矩阵、跨 Session 文件工具拒绝、提示词与重试路由测试 |
| I-24 | 群访问与 Session 产物索引、`group_chat_repository.py`、`group_sharing_service.py`、`output_files.py` | canonical Agent 汇聚各渠道已授权群消息和产物；跨群文件按来源逐群审批、审批后才释放内容 | 真实 SQLite，飞书来源群产物→钉钉目标群审批闭环 |
| I-25 | 同事页面与连接视图 | 飞书、钉钉都显示关联到同一同事 / 工作空间；可分别绑定、解除渠道 | 前端 API / 页面回归与浏览器核对 |

预期主要在 JiuwenSwarm 实现；现有 Request route snapshot 已含渠道与 app ID，暂不要求改 agent-core。实现前仍需核实其公开 Persistent Agent 构造接口能否消费宿主投影后的 Spec；若不能，先更新跨仓契约，再决定最小 core 改动。

### 11.7 验证设计

| 验证 ID | 场景 | 预期结果 | 验证层级 |
| --- | --- | --- | --- |
| F_02_02-V-19 | 同一同事绑定 Web、一个 Feishu app 和一个 DingTalk app | 三个入口解析到同一 canonical Agent；不新增渠道专属 Agent、发布版本或工作空间；重复绑定幂等 | 服务、Gateway 与真实 SQLite |
| F_02_02-V-20 | 同一 Agent 在飞书和钉钉群各有 Session；分别发送新消息 | Session 与窗口按会话隔离；切换渠道不把另一群聊天自动注入当前上下文 | 请求路由与执行集成测试 |
| F_02_02-V-21 | 飞书群在其 Session `output/` 生成文件，钉钉群请求查找并读取 | 文件归属飞书来源群；未经跨群授权不能经普通文件工具读取；批准后只释放该来源群文件 | 真实文件系统、Session / Group 关联与 WorkspaceAccess |
| F_02_02-V-22 | 钉钉请求尝试调用飞书 CLI、读取飞书配置或使用飞书专属 Skill；飞书与 Web 请求执行既有流程 | 钉钉 Spec、提示、PATH、环境变量及文件系统视图均无飞书凭据 / 命令；既有 Web / Feishu 能力不回归 | Invocation 集成与子进程环境测试 |
| F_02_02-V-23 | 从钉钉群检索该 Agent 已入群的 Feishu 群消息，再检索未加入的群或可见起点之前消息 | 前者仅返回归档且授权范围内内容；后两者不可见；工具结果不会自动形成目标群公开消息 | 真实 SQLite 与群端口测试 |
| F_02_02-V-24 | 钉钉群查询命中一个或多个 Feishu 来源群 | 每个来源群分别产生审批；拒绝阻止对应来源分享；一次批准仅放行该次；长期授权只对已批准来源与目标路由生效 | GroupSharingService 与端到端渠道替身 |
| F_02_02-V-25 | 旧数据库升级、旧钉钉应用显式重新绑定、解绑与同事 purge | 旧数据保留且不混入 canonical Session；活动绑定只路由 canonical Agent；历史脱离 Agent 最终可由 purge 清理 | 迁移 SQLite 与 Gateway 重试/故障注入 |
| F_02_02-V-26 | 缺失 route snapshot、伪造 app_id、登记与 YAML 不一致、能力投影失败 | 请求拒绝或不启动平台专属工具；不回落到普通 Agent，不静默扩大能力 | 入站及执行失败关闭测试 |
| F_02_02-V-27 | 同 Agent 的群 A 与群 B 分别生成同名文件；群 B 通过普通 `read_file` / `list_files` / `share_file` 访问群 A 文件 | 群 B 无法枚举、读取或投递群 A 文件；当前 Session 内文件正常工作 | Core 文件工具与宿主真实路径检查 |
| F_02_02-V-28 | 群 B 搜索群 A 的多个产物，包含 Agent 已退出的群、`visible_from` 前产物及无来源的旧全局 output 文件 | 仅有效授权范围进入审批候选；每个命中来源群单独审批；授权前目标 Execution 无正文 / 文件路径；不明来源和旧全局文件 fail closed | 真实 SQLite、文件系统、GroupSharingService 与请求恢复 |
| F_02_02-V-29 | 构造不同 Session 的群执行提示词和交付请求 | 提示词只给当前 Session 的 `sessions/<session_id>/output/` 实际路径；产物保存和 `share_file` 使用该 Session 路径；该验证仅证明提示词正确生成，不证明 Bash 越界访问被阻止 | Invocation / prompt 单测与文件交付测试 |

**实际执行记录：** 未执行。本节为设计预期，不代表测试、浏览器或真实平台验证已通过。测试命令与实现版本在开发后填写。

### 11.8 兼容限制与待确认事项

- 旧钉钉文件与对话历史保留在旧专属 Agent 下；本方案不自动迁移这些文件或合并窗口。若需要旧文件出现在共享空间，应单独提供显式文件迁移步骤。
- 旧 Agent 级 `output/` 中的文件没有可靠来源 Session / 群信息，不能按文件名、创建时间或模型说明推测归属；迁移后继续保留供所有者处理，但群 Session 默认不可见。需要跨群访问的旧文件，须由所有者显式指定来源与目标后重新登记。
- 旧钉钉群授权复制到 canonical Agent 时严格按原 `app_id`、活动状态和 `visible_from` 复制；已撤销或无法核实的授权不迁移。长期分享授权不自动从旧 Agent 跨 ID 迁移。
- 新绑定的数据目录、绑定关系和已归档群消息不能由旧版本安全解释；数据库升级须备份并有明确回退策略。未设计完成前不能宣称旧版程序可直接回滚。
- Web / 私聊来源文件的可见范围、旧 Agent 级 output 的显式登记流程仍待评审。用户选择不做 Bash 沙箱，并希望以系统提示词声明当前 Session 产物路径；此为模型行为约定，不能提供强制隔离保证。
- 本节详细的存量群访问迁移、Web 与飞书渠道工具兼容规则、数据库状态机仍待设计评审确认。确认前不修改 S_04 与架构文档，不开始代码实施。


## 12. 三渠道共用身份实现（2026-10-30）

### 2026-11-04 渠道 ID 唯一绑定修正（源发布分支验证记录）

用户确认同一平台的同一渠道 ID 只能绑定一位员工，转移前必须明确解除原绑定。原飞书和钉钉绑定接口会直接覆写相同应用的 `persistent_agent_id`，与该规则不符。

- 以 YAML 当前绑定为事实权威，在配置文件的原子读改写临界区检查所有权。重复保存当前员工允许，其他员工占用返回 `CHANNEL_ALREADY_BOUND`；停用或撤销授权仍保留占用，解除连接才释放。
- 沿用现有内部连接查询识别同一员工的历史运行 Agent，允许其重新保存迁移到 canonical ID。历史数据库登记不新增唯一约束，不清理旧记录。
- 飞书绑定保存改用既有 `update_config` 原子写入；钉钉在既有 `update_dingtalk_section` 回调内校验。既有绑定/删除编排和钉钉应用锁保留，不引入新状态或运行类。
- 校验使用环境变量解析后的渠道 ID 和员工 ID，避免 `${ENV}` 绕过占用检查；保存时保留其他应用的 YAML 引用，仅在运行时加载前解析凭据。兼容首次使用时 `channels` 或平台配置为 `null`，解除绑定同样按有效 ID 匹配。
- 前端将稳定错误码映射为中英文提示，保留填写内容可重试。WeLink 已按助手凭证进行唯一校验，复核该规则，不将共享读取账号错误地视为机器人渠道 ID。
- 验证结果：新增 17 项后端参数化用例通过，覆盖重复保存、拒绝占用且原配置不变、并发占用、缓存过期、历史 Agent、解除后换绑、跨平台同文本 ID、停用保留占用、环境变量及空配置。修复前先复现核心用例 6 项失败／3 项通过，兼容用例 5 项失败／1 项通过。
- 回归证据：`test_colleague_connections.py`、`test_app_web_handlers.py` 及 `test_welink_multi_bindings.py` 排除 WeLink 后共 300 项通过；WeLink 多绑定独立用例 18 项通过；`npm run test:jiuwenmate-profile` 58 项通过，语言资源测试 6 项通过，`npm run build` 通过。完整连接测试仍有 12 项 WeLink 既有失败，在当前 HEAD 原始 handler 上也复现相同 12 项失败；本轮未修改该流程。
- 源码服务已重启，`health_check.get_conf` 返回 `agent_ready=true`、`state=AGENT_READY`，5173 端口返回最新构建。真实平台重复绑定未操作，本轮验证使用临时 YAML、真实绑定 handler 及模拟渠道加载，避免改动用户真实绑定。JM-02 整项负责人、排期和真实渠道联合验收状态不变。

#### 团队版边界修正（2026-11-04，源发布分支验证记录）

复核发现绑定入口未解析用户提交的环境变量表达式，且解绑／删除先从 ChannelManager 内存筛选；绑定写盘后若渠道加载失败并回退内存，持久占用就无法释放。用户明确仅修团队版现有飞书和钉钉流程，`feishu_enterprise` 兼容缺口不处理。

- 在团队版绑定入口将提交 ID 解析为实际 ID，统一用于连接核对、占用检查、钉钉应用锁和返回值；空解析结果返回 `BAD_REQUEST`，不改配置。同员工重复保存和已有 YAML 环境变量引用继续兼容。
- 团队版解绑／删除在原子配置事务中读取并移除持久绑定；内存仍有旧绑定而文件已清理时，重新应用文件配置。保留其他员工、个人版普通机器人和未相关凭据，不修改个人版设置保存入口、共享配置管理类或企业飞书路径。
- 最小修改范围为 `app_web_handlers.py`、既有 `test_colleague_connections.py` 与当前 feature/spec/计划；不修改 agent-core 或前端。验证先补充失败用例，再运行连接与 Gateway 定向回归，并重启源码服务核对就绪状态。
- 实际验证：新增 10 项回归先全部失败，修复后全部通过；覆盖提交 ID 别名冲突、同员工重复保存、空变量不写盘，以及绑定重载失败后解除渠道、隐藏员工、彻底删除员工后可换绑。相关三个后端测试文件最终 348 项通过、12 项 WeLink 既有失败，失败节点与原始 HEAD 基线完全一致。`npm run build` 通过，独立代码复核及新增用例复跑通过。个人版 `set_conf` 和共享钉钉应用函数保持原有行为，仅在团队版三个调用点解析运行配置。

#### 2026-11-09 迁移至拆仓后的 Gateway

- 独立仓 `agent-gateway` 的 `agent_gateway/channel_manager/web/persistent_bindings.py` 复用 `edit_channel_body` 在持久配置事务中校验占用并清理绑定。已有的 AgentServer 连接查询用于识别历史员工；Web 授权弹窗按原错误码显示中英文提示。个人版设置入口、WeLink 和企业版管理路径沿用现有实现。
- 独立 Gateway 定向回归 304 项通过。Swarm 加载同一 Gateway 源码后，连接及渠道回归 451 项通过；使用原锁定 Gateway 版本复验飞书 CLI 联动，11 项通过。前端员工档案及 API 测试共 105 项通过。上述测试使用临时配置和模拟渠道，尚未操作真实平台。
- 本地通过并列检出的 Gateway 源码联合验证。Swarm 的锁定版本需在独立 Gateway 提交发布后升级，打包时才会带上绑定校验与清理修复。

本节记录当前实现，替代第 11 节草稿中新增多绑定数据库结构的设想；历史验证和旧连接机制仍保留其适用范围。完整方案见仓库 `docs/superpowers/specs/2026-10-30-web-feishu-dingtalk-shared-agent-design.md`。

新式飞书、钉钉 attach 都返回配置的 canonical Agent ID，不新增 Agent、版本、workspace 或连接登记。YAML 中渠道与应用的当前唯一绑定继续是入站依据。钉钉入站对 canonical 身份核对可见配置，对历史连接仍核对原应用登记；隐藏或失效配置拒绝入站。连接视图分别显示 Web、飞书、钉钉，但 ID 和 Agent 工作空间相同，Session 与回复路由分别保存。

重绑前检查相同渠道／应用的历史连接是否仍有 queued、dispatched 或 ended/paused 请求；存在时返回 CONFLICT，不搬迁正在执行或待审批的工作。旧 Agent、窗口、Session、文件和长期授权不自动迁移或删除。Gateway 与 AgentServer 均按同事 ID 串行处理绑定和删除，避免 Gateway 超时而服务端继续删除时重新绑定失效 ID。钉钉重绑另以跨进程应用锁覆盖 Gateway 检查／保存和入站校验／入队；锁在 Stream 停止／重载前释放。本轮没有增加新的历史迁移接口。

新增验证入口为 `test_three_channel_shared_agent.py` 和 `test_dingtalk_production_wiring.py` 的 canonical 入站用例；真实平台绑定、重绑及并发边界仍须联调。

## 关联导航（文档迁移补充）

- [D-20261106-1713-jiuwenmate-colleague-configuration-and-connections](../designs/archive/D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md)
