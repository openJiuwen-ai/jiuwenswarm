---
id: D-20261123-1625-bilingual-progressive-tool-discovery
type: D
title: 渐进式工具发现与双语目录
slug: bilingual-progressive-tool-discovery
path_topic: bilingual-progressive-tool-discovery
status: shipped
stage: archive
legacy_stage: proposals
legacy_status: draft
archived-date: null
author: henry hu
reviewers: []
created: '2026-11-23'
updated: '2026-11-23'
domain: harness
modules:
- tool-discovery
- agent-runtime
module_note: tool-discovery 负责目录、渐进披露与语言策略，agent-runtime 承担 Adapter 装配；按两者公共职责父链 agent-server/agent-runtime 命名。
tags:
- tool-discovery
- language
- progressive-disclosure
scope: 内置工具双语发现目录、默认与优化检索接线、运行语言及原始执行契约；不覆盖 SDK 通用算法、插件装卸或新增执行授权。
related: []
files:
- jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py
- jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py
- jiuwenswarm/agents/harness/common/rails/tool_retrieval_prompt_rail.py
- jiuwenswarm/agents/harness/code/rails/heartbeat_rail.py
- jiuwenswarm/agents/harness/team/rails/team_member_skill_toolkit_rail.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- jiuwenswarm/server/runtime/agent_adapter/interface_code.py
- tests/unit_tests/agentserver/test_tool_discovery_language.py
lifecycle_history:
- date: '2026-11-23'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
source_path_date: null
source_path_date_note: 依据既有代码和实施资料补录，未发现这份设计的原始日期。
related_pending:
- agent-core/D-20261113-0933-tool-discovery-and-results
related_note: 这些专题原稿的身份已核实，待配套专题落地后补正式 related；本次仅保留可独立核验的当前关联。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
---

# 渐进式工具发现与双语目录

<a id="archive-scope"></a>

## 归档范围与历史边界（2026-11-23）

依据用户继续处理的指令及此前“代码已实现即按交付处理”的口径，本次按本仓已实现范围归档为 archive/shipped。归档范围为集中双语发现目录、默认元数据生产者、优化检索与语言装配、当前 deferred 工具查询和原始 schema/MCP 隔离。范围依据为下文源码入口、现行 S 与关联 F，未将 SDK 通用检索算法、任意模型效果或插件完整装卸纳入本仓交付承诺。

已核对当前目录函数、Adapter 接线、ToolRetrievalToolkit 和提示 Rail，以及双语发现测试的现有断言；本次未运行业务测试，不把源码核对、历史 F 的通过记录提升为当前依赖环境或真实模型的验收。静态分类外工具的覆盖、词法排序限制及实际环境效果继续按下文和 F 的已知边界解释。

下方补建时的完整草案正文、原章节锚点、评审说明及 F 历史记录均保留；其中“暂留 proposals/draft”“正文确认另行进行”等仅描述草案形成时状态，当前生命周期以 frontmatter 和本节为准。legacy_stage/legacy_status 保存原阶段与状态；archived-date 仅为本次文档资产归档日期，不追溯补写历史批准、开工或验收。

## 1. 设计定位与阅读说明

本文依据现有本仓代码、契约与历史 F 补建设计草案，将渐进式工具发现中的双语目录、检索接线和执行契约边界集中说明。登记时间是本文创建时间，不是历史实现、批准或验收时间。当前保留 proposals/draft，正文确认和生命周期调整另行进行。

唯一直接实施依据为[中英文渐进式工具发现 F](../../../features/jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md)。F 的原始时间、决策、版本与验证记录继续在原处维护，不把历史结果写成本次测试或当前依赖验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

英文运行语言下，用户可能用中文描述工具能力；仅依赖原始英文说明会影响召回。若直接翻译执行 schema，又可能改变参数、专有词或权限语义。因此发现侧需要集中维护的英文摘要和中文搜索别名，执行侧继续使用原始注册信息。

### 2.2 目标与关键场景

| 场景 | 设计行为及边界 |
| --- | --- |
| Code 默认英文、Work 选定运行语言 | 使用 Adapter 解析的运行语言，不根据本轮 query 临时切换语言。 |
| 默认与优化发现 | 默认路径提供通用发现元数据；优化路径复用同一目录和隐藏搜索文本，避免维护两份翻译。 |
| 已移除或新增工具 | 查询使用当前 deferred 工具集合；提示快照按装配入口刷新，不将旧目录作为恢复权限的依据。 |
| MCP 与未知工具 | MCP 保留提供方原文；未知内置工具没有匹配元数据时沿用原描述。 |

### 2.3 本次范围与非目标

范围为产品内置工具的发现元数据、运行语言接线、优化目录查询与原始 schema 返回。SDK 默认检索的通用算法由 SDK 维护，本 D 仅说明本仓生产者及其依赖边界；不复制外仓设计，不关联外仓 F。工具执行授权、插件完整装卸、语义翻译和任意 query 的首位准确率均不是本设计新增承诺。

## 3. 设计约束、假设与待决问题

模块依据为本仓 [MODULES.yaml](../../../architecture/MODULES.yaml) 的 tool-discovery 与 agent-runtime：前者承担发现策略，后者负责会话 Adapter 装配。当前未找到对应模块的独立架构正文，使用登记模块、以下实际入口、现行 S 与测试作为替代依据，不补架构导航。

[工具发现语言 S](../../../specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md)维护现行字段、语言与执行不变量，本文维护机制与取舍。历史 F 所列 SDK 固定版本只说明当时验证基线，不代表当前锁定依赖已重跑；当前环境的完整模型调用效果仍需实际验证。

## 4. 总体方案与设计取舍

### 4.1 方案概览

~~~mermaid
flowchart LR
    A[Adapter 解析运行语言并装配工具] --> B[统一发现目录]
    B --> C[默认路径的 ToolCard 发现元数据]
    B --> D[优化路径的目录摘要与搜索文本]
    E[当前 deferred 工具集合] --> D
    D --> F[返回原始工具 schema]
    C --> G[SDK 默认发现消费者]
~~~

图中发现信息用于展示与召回，不构成执行授权；schema 的权威来源仍为当前注册工具。

### 4.2 关键决策

- 集中目录优于分别翻译：同一份 ToolDiscoveryMetadata 同时提供英文摘要与中文别名；新增工具需要显式维护，静态分类完整性由已有测试约束。
- 发现信息与执行信息分离：元数据挂在 ToolCard.properties，优化路径将隐藏文本传给 BM25，均不改参数 schema。
- 运行语言与 query 分离：按会话 Adapter 的解析结果选择目录语言；语言变化时重建不匹配的 toolkit，避免会话内混用画像。
- MCP 按类型隔离：不将产品内置摘要覆盖到第三方 MCP 工具，也不从工具名推导伪翻译。

### 4.3 替代方案与排除理由

历史 F 明确没有以“强制模型先把 query 翻译成英文”作为正确性前提：该路径增加模型决策并可能丢失路径、工具名和中英混合专有词。翻译可作为未来补充召回方案，不替代确定性别名目录；没有记录的其他候选不补造讨论结论。

## 5. 详细设计

### 5.1 模块责任与关键函数

| 入口与定义来源 | 职责与边界 |
| --- | --- |
| [tool_discovery_catalog.py](../../../../../jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py)：discovery_metadata、discovery_description、discovery_search_text | 按精确工具名查目录；英文摘要用于英文展示，隐藏搜索文本含英文摘要及中文别名。MCP 返回原描述或空扩展文本。 |
| 同文件 apply_discovery_metadata | 仅为匹配的普通 ToolCard 填充 properties 中的 progressive_discovery；McpToolCard、非 ToolCard 或未知名称原样返回。 |
| [ToolRetrievalToolkit](../../../../../jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py) | 读取 deferred_tools_provider，建立目录投影；查询、分类和 schema 操作核对当前集合。 |
| [Deep Adapter](../../../../../jiuwenswarm/server/runtime/agent_adapter/interface_deep.py)：_get_or_create_tool_retrieval_toolkit | 从会话解析运行语言；仅在已有 toolkit 语言一致时复用，provider 从当前 AbilityManager 收集 deferred 工具。 |
| [Code Adapter](../../../../../jiuwenswarm/server/runtime/agent_adapter/interface_code.py)：_resolve_runtime_language、工具卡装配 | 普通 Code 默认 en，显式运行语言覆盖继续生效；装配发现元数据供既有消费者使用。 |

### 5.2 元数据与执行契约

ToolDiscoveryMetadata 保存 display_en 和 aliases_zh。apply_discovery_metadata 复制已有 properties 后增加 progressive_discovery.display.en 与 aliases，不覆盖原始工具描述及参数定义。优化检索使用 discovery_search_text，而 get_schema 返回当前注册工具的原始 description 与 parameters。接口字段及对象参数约束以现行 S 为准，不在本文维护第二份 schema。

### 5.3 快照、实时目录与语言复用

构造 toolkit 时可以尚未完成全部工具注册，因此目录不能以构造时集合永久冻结。[ToolRetrievalPromptRail](../../../../../jiuwenswarm/agents/harness/common/rails/tool_retrieval_prompt_rail.py)在初始化及首次模型调用相关入口刷新提示快照；refresh_snapshot 重建目录投影。查询及 schema 读取通过 provider 刷新当前 deferred 映射。提示快照与执行时可用集合是不同层次，不保证每次注册变化都立即重写已经发送给模型的历史提示。

语言不一致时由 Adapter 创建新 toolkit，继续沿用既有会话装配和重建边界；不承诺任意并发配置修改下无条件原子切换。当前集合、权限与执行限制由既有运行时保证，别名、冻结目录和历史结果不能授予新权限。

### 5.4 正常流程与异常边界

1. Adapter 确定运行语言并装配工具，将匹配内置工具的发现元数据交给默认消费者；优化模式装配 ToolRetrievalToolkit 与提示 Rail。
2. 提示快照从注册后的 deferred 集合生成；优化 keyword 检索对当前工具按原信息与隐藏双语文本排名，保留原有分词、精确名和匹配过滤语义。
3. 模型按实际返回名称读取 schema；空名称或不在当前 deferred 目录中的名称由 _render_schema 拒绝，不从旧快照或别名恢复工具。
4. get_schema 返回完整执行信息，实际调用仍走既有调用与授权机制。搜索命中不是执行成功，能力移除后的搜索不能继续暴露该工具。

本机制不增加后台任务、持久化副本或重试协议；错误恢复沿用现有 Adapter 与工具调用路径，不因中文召回失败自动翻译 query 或重试写操作。

## 6. 影响面与实施设计

### 6.1 实施单元与必要依赖

目录数据、默认元数据接线、优化查询与语言装配共同构成一个发现目标，统一由现有双语发现 F 承接，不按文件或提交拆 F。依赖现有 SDK ToolCard、deferred registry 和默认发现消费者；不将它们的通用内部算法纳入本仓实施范围。

### 6.2 文档同步

D 与唯一直接实施 F 正文互链，F.designs 指向本 D。现行契约沿用已有 S，不新增 F/P、不改其他历史归属。本设计不属于现有 JiuwenMate 或轨迹专项计划的特性，不能为填满计划字段补造 P 关联。

## 7. 兼容与迁移

本文是对历史实施的当前补建设计，不是重命名或替代旧 D。F 原稳定 ID、原始分钟时间、文件名、原文及 design_note 保留；其中“未建立独立仓内设计编号”描述原实施记录形成时的情况，新增归属说明提供当前入口。没有路径迁移，不新增迁移映射。

## 8. 验证设计与通过条件

以下为预期与现有验证入口，不是本次业务测试结果。实际历史验证、固定版本和限制继续见关联 F。

| 场景 | 验证入口 | 通过条件 |
| --- | --- | --- |
| 目录完整性及默认运行语言 | [双语发现测试](../../../../../tests/unit_tests/agentserver/test_tool_discovery_language.py)中的分类完整性与 Code/Work 语言用例 | 静态分类内置工具具有英文摘要与中文别名；Code 默认 en，Work 按配置解析。 |
| 默认及优化路径 | 同文件 bundled/optimized 和 registered_search 用例 | 指定中文 query 可召回目标；选定提醒与既有会话跟进场景保持既有断言，不扩大为全 query 首位保证。 |
| 执行信息与 MCP 隔离 | 同文件 metadata、schema 及 MCP 用例 | 参数和原始执行说明保留，MCP 原文不被内置目录覆盖。 |
| 重新注册及删除 | 同文件 cron_reregistration_and_removal 用例 | 替换卡片后继续使用当前发现信息；删除后检索不返回已移除工具。 |
| 本仓文档维护 | jw-design 的 sync_documents.py --check | 本 D 与 F 唯一归属及正文双链有效，引用、锚点和索引无诊断。 |

## 9. 设计风险与已知限制

BM25 是词法召回，英文 query 与相邻工具的排序存在历史已记录限制；目录维护和具体排序断言不能证明模型总能选择正确工具。静态分类以外、由 Rail 直接注册的工具仍需按实际范围维护发现数据，不能宣称所有任意工具都已有双语覆盖。SDK 与宿主的真实组合及模型效果需分层验证，历史通过记录不代替当前环境验收。

## 10. 按日期记录的评审与设计修订

本文按用户继续补建设计及关联的指令创建，尚未进行本稿正文的独立确认。reviewers 保持为空，不填历史批准、审批或验收日期；生命周期暂留草案。

## 11. 参考与交接

- 现行契约：[工具发现语言 S](../../../specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md)。
- 唯一直接实施：[中英文渐进式工具发现 F](../../../features/jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md)；其余记录不调整。
- 本轮仅补建设计与文档关联，不触发业务开发或重跑业务测试。后续先确认正文边界，再按本仓已实现范围核定生命周期，不补造历史审批或验收。
