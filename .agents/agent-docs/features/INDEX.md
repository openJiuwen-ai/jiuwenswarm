---
title: 实施与决策 F索引
author: sync_documents.py
generated: true
---

# 实施与决策 F索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [agent-gateway/agent_gateway/channel_manager/web](#module-agent-gateway-agent_gateway-channel_manager-web) |
| [agent-harness](#module-agent-harness) |
| [agent-runtime](#module-agent-runtime) |
| [agent-server](#module-agent-server) |
| [code-agent](#module-code-agent) |
| [deploy/adx/conf](#module-deploy-adx-conf) |
| [deploy/yuanrong](#module-deploy-yuanrong) |
| [docs](#module-docs) |
| [docs/en](#module-docs-en) |
| [docs/zh](#module-docs-zh) |
| [enterprise-language-preferences](#module-enterprise-language-preferences) |
| [gateway/channel_manager/web](#module-gateway-channel_manager-web) |
| [jiuwenswarm](#module-jiuwenswarm) |
| [jiuwenswarm/agents/harness](#module-jiuwenswarm-agents-harness) |
| [jiuwenswarm/agents/harness/code](#module-jiuwenswarm-agents-harness-code) |
| [jiuwenswarm/agents/harness/common](#module-jiuwenswarm-agents-harness-common) |
| [jiuwenswarm/agents/harness/common/memory](#module-jiuwenswarm-agents-harness-common-memory) |
| [jiuwenswarm/agents/harness/common/prompt](#module-jiuwenswarm-agents-harness-common-prompt) |
| [jiuwenswarm/agents/harness/common/rails](#module-jiuwenswarm-agents-harness-common-rails) |
| [jiuwenswarm/agents/harness/common/rails/permissions](#module-jiuwenswarm-agents-harness-common-rails-permissions) |
| [jiuwenswarm/agents/harness/common/rails/project_memory](#module-jiuwenswarm-agents-harness-common-rails-project_memory) |
| [jiuwenswarm/agents/harness/common/recommendation](#module-jiuwenswarm-agents-harness-common-recommendation) |
| [jiuwenswarm/agents/harness/common/tools](#module-jiuwenswarm-agents-harness-common-tools) |
| [jiuwenswarm/agents/harness/minimal](#module-jiuwenswarm-agents-harness-minimal) |
| [jiuwenswarm/agents/harness/team](#module-jiuwenswarm-agents-harness-team) |
| [jiuwenswarm/agents/harness/team/rails](#module-jiuwenswarm-agents-harness-team-rails) |
| [jiuwenswarm/agents/swarm](#module-jiuwenswarm-agents-swarm) |
| [jiuwenswarm/channels/desktop](#module-jiuwenswarm-channels-desktop) |
| [jiuwenswarm/channels/desktop/electron](#module-jiuwenswarm-channels-desktop-electron) |
| [jiuwenswarm/channels/tui/frontend](#module-jiuwenswarm-channels-tui-frontend) |
| [jiuwenswarm/channels/web](#module-jiuwenswarm-channels-web) |
| [jiuwenswarm/channels/web/frontend](#module-jiuwenswarm-channels-web-frontend) |
| [jiuwenswarm/channels/web/frontend/src/features/settings](#module-jiuwenswarm-channels-web-frontend-src-features-settings) |
| [jiuwenswarm/channels/web/frontend/src/features/trajectory](#module-jiuwenswarm-channels-web-frontend-src-features-trajectory) |
| [jiuwenswarm/common](#module-jiuwenswarm-common) |
| [jiuwenswarm/common/config_panel](#module-jiuwenswarm-common-config_panel) |
| [jiuwenswarm/common/e2a](#module-jiuwenswarm-common-e2a) |
| [jiuwenswarm/common/schema](#module-jiuwenswarm-common-schema) |
| [jiuwenswarm/enterprise/team](#module-jiuwenswarm-enterprise-team) |
| [jiuwenswarm/extensions/app_market](#module-jiuwenswarm-extensions-app_market) |
| [jiuwenswarm/extensions/sdk](#module-jiuwenswarm-extensions-sdk) |
| [jiuwenswarm/extensions/video_duplex](#module-jiuwenswarm-extensions-video_duplex) |
| [jiuwenswarm/extensions_v2](#module-jiuwenswarm-extensions_v2) |
| [jiuwenswarm/extensions_v2/webui](#module-jiuwenswarm-extensions_v2-webui) |
| [jiuwenswarm/observability](#module-jiuwenswarm-observability) |
| [jiuwenswarm/resources](#module-jiuwenswarm-resources) |
| [jiuwenswarm/resources/agent/workspace/skills](#module-jiuwenswarm-resources-agent-workspace-skills) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin) |
| [jiuwenswarm/resources/plugins/ttse](#module-jiuwenswarm-resources-plugins-ttse) |
| [jiuwenswarm/resources/rea](#module-jiuwenswarm-resources-rea) |
| [jiuwenswarm/runtime](#module-jiuwenswarm-runtime) |
| [jiuwenswarm/server](#module-jiuwenswarm-server) |
| [jiuwenswarm/server/control](#module-jiuwenswarm-server-control) |
| [jiuwenswarm/server/jiuwenmate](#module-jiuwenswarm-server-jiuwenmate) |
| [jiuwenswarm/server/runtime](#module-jiuwenswarm-server-runtime) |
| [jiuwenswarm/server/runtime/agent_adapter](#module-jiuwenswarm-server-runtime-agent_adapter) |
| [jiuwenswarm/server/runtime/marketplace](#module-jiuwenswarm-server-runtime-marketplace) |
| [jiuwenswarm/server/runtime/session](#module-jiuwenswarm-server-runtime-session) |
| [jiuwenswarm/server/runtime/skill](#module-jiuwenswarm-server-runtime-skill) |
| [jiuwenswarm/server/worker](#module-jiuwenswarm-server-worker) |
| [scripts](#module-scripts) |
| [session-management](#module-session-management) |
| [tests](#module-tests) |
| [tests/unit_tests](#module-tests-unit_tests) |
| [tests/unit_tests/agentserver](#module-tests-unit_tests-agentserver) |
| [work-agent](#module-work-agent) |
| [worker-dispatch](#module-worker-dispatch) |

<a id="module-agent-gateway-agent_gateway-channel_manager-web"></a>

## agent-gateway/agent_gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |

<a id="module-agent-harness"></a>

## agent-harness

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-agent-runtime"></a>

## agent-runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-agent-server"></a>

## agent-server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-code-agent"></a>

## code-agent

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-deploy-adx-conf"></a>

## deploy/adx/conf

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261201_1200_todo-write-consumer-migration](F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |

<a id="module-deploy-yuanrong"></a>

## deploy/yuanrong

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |

<a id="module-docs"></a>

## docs

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261120_1707_multica_acp](F_20261120_1707_multica_acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | 无独立 D：DEV-3 的首版接入方案记录在事项讨论中。 |

<a id="module-docs-en"></a>

## docs/en

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-docs-zh"></a>

## docs/zh

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-enterprise-language-preferences"></a>

## enterprise-language-preferences

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-gateway-channel_manager-web"></a>

## gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261031_1139_gateway-session-e2a](F_20261031_1139_gateway-session-e2a.md) | F | Web 会话管理统一经 E2A 交由 Server 执行 | ruiqiang2 | 无独立 D：用户确认的 Gateway 解耦任务 4.1，沿用 develop 个人版现有链路，无独立设计编号。 |

<a id="module-jiuwenswarm"></a>

## jiuwenswarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261030_2018_teammate-swarmflow-adaptation](F_20261030_2018_teammate-swarmflow-adaptation.md) | F | 集群模式teammate支持swarmflow工具（jiuwenswarm 侧适配） | @xiajing | 无独立 D：本仓侧为 teammate 接入 swarmflow 的适配与硬化，无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness"></a>

## jiuwenswarm/agents/harness

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261117_2300_conflict-free-tool-registry](F_20261117_2300_conflict-free-tool-registry.md) | F | 内置工具声明式自发现注册表与文档索引无冲突合并机制 | zhuxiangju | 无独立 D：架构级消除多分支并行开发工具与文档时的中心注册表及索引冲突热点。 |
| [F_20261124_1130_prompt-source-consolidation](F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| [F_20261201_1200_todo-write-consumer-migration](F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |

<a id="module-jiuwenswarm-agents-harness-code"></a>

## jiuwenswarm/agents/harness/code

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-common"></a>

## jiuwenswarm/agents/harness/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-jiuwenswarm-agents-harness-common-memory"></a>

## jiuwenswarm/agents/harness/common/memory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F-20261118-1150-team-document-memory](F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261123_1526_bundled-agent-memory](F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |

<a id="module-jiuwenswarm-agents-harness-common-prompt"></a>

## jiuwenswarm/agents/harness/common/prompt

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261210_1050_deferred_tool_catalog_prefix](F_20261210_1050_deferred_tool_catalog_prefix.md) | F | 默认渐进式工具目录前置与短描述 | yanzhijun | 无独立 D：用户明确指定仅调整默认延迟工具的首份逐项目录，未独立建 D。 |
| [F_20261210_1702_request-time-runtime-attachment](F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-common-rails"></a>

## jiuwenswarm/agents/harness/common/rails

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F_20261027_2015_bilingual-progressive-tool-discovery](jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261210_1702_request-time-runtime-attachment](F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-jiuwenswarm-agents-harness-common-rails-permissions"></a>

## jiuwenswarm/agents/harness/common/rails/permissions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_2008_trusted-intent-limits](F_20261223_2008_trusted-intent-limits.md) | F | 扩大智能审批单轮可信指令窗口 | nypdmax | 无独立 D：沿用根上下文和已安装的自动审批策略，直接落实已确认的容量调整。 |
| [F_20261228_1512_audit-jsonl-rotation](F_20261228_1512_audit-jsonl-rotation.md) | F | 智能审批持久审计日志轮转 | nypdmax | [D-20261228-1456-audit-jsonl-rotation](../designs/active/D-20261228-1456-audit-jsonl-rotation/design.md) |

<a id="module-jiuwenswarm-agents-harness-common-rails-project_memory"></a>

## jiuwenswarm/agents/harness/common/rails/project_memory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261213_1214_first-turn-read-dedup](F_20261213_1214_first-turn-read-dedup.md) | F | 首轮会话读取、共享工具注册与项目记忆 Git 查询去重 | kdgmpw | 无独立 D：沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common-recommendation"></a>

## jiuwenswarm/agents/harness/common/recommendation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-common-tools"></a>

## jiuwenswarm/agents/harness/common/tools

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_2015_bilingual-progressive-tool-discovery](jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261116_0500_office-document-reader-tools](F_20261116_0500_office-document-reader-tools.md) | F | 补齐结构化办公文档只读工具 (read_docx 与 read_spreadsheet) | zhuxiangju | 无独立 D：补齐办公文档 Word 与 Excel/CSV 结构化只读能力的工程落地。 |
| [F_20261116_2130_safe-archive-tools](F_20261116_2130_safe-archive-tools.md) | F | 补齐安全归档与压缩包工具集 (inspect_archive 与 extract_archive) | zhuxiangju | 无独立 D：安全高效的压缩包预览与解压工具落地，严密防范路径穿越。 |
| [F_20261116_2200_pptx-reading-tool](F_20261116_2200_pptx-reading-tool.md) | F | read_pptx PowerPoint Presentation Reading Tool | zhuxiangju | 无独立 D：Atomic tool addition for PowerPoint presentation ingestion |

<a id="module-jiuwenswarm-agents-harness-minimal"></a>

## jiuwenswarm/agents/harness/minimal

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |
| [F_20261216_1439_normal-file-tools](F_20261216_1439_normal-file-tools.md) | F | normal 补充文件编辑与搜索工具 | MengHan18 | 无独立 D：用户明确授权在最新 releases/0.2.10 的 normal 模式补充四个现有文件工具，不另建方案。 |

<a id="module-jiuwenswarm-agents-harness-team"></a>

## jiuwenswarm/agents/harness/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D-20261111-1722-team-goal-config/design.md) |

<a id="module-jiuwenswarm-agents-harness-team-rails"></a>

## jiuwenswarm/agents/harness/team/rails

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |

<a id="module-jiuwenswarm-agents-swarm"></a>

## jiuwenswarm/agents/swarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261118-1150-team-document-memory](F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |

<a id="module-jiuwenswarm-channels-desktop"></a>

## jiuwenswarm/channels/desktop

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261215_1623_desktop-builtin-webui](F_20261215_1623_desktop-builtin-webui.md) | F | 桌面产品内置 WebUI 包与发布隔离 | xiaoyao42 | 无独立 D：沿用既有桌面品牌清单和 WebUI 发布事务，按产品首次启动无需手工导入的明确需求扩展。 |

<a id="module-jiuwenswarm-channels-desktop-electron"></a>

## jiuwenswarm/channels/desktop/electron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1106_app-market-containers-and-editing](app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261126_1110_presentation-team-companion](F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |

<a id="module-jiuwenswarm-channels-tui-frontend"></a>

## jiuwenswarm/channels/tui/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |

<a id="module-jiuwenswarm-channels-web"></a>

## jiuwenswarm/channels/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261215_1623_desktop-builtin-webui](F_20261215_1623_desktop-builtin-webui.md) | F | 桌面产品内置 WebUI 包与发布隔离 | xiaoyao42 | 无独立 D：沿用既有桌面品牌清单和 WebUI 发布事务，按产品首次启动无需手工导入的明确需求扩展。 |

<a id="module-jiuwenswarm-channels-web-frontend"></a>

## jiuwenswarm/channels/web/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261029_1757_mcp-app-agent-stack-refresh](F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| [F_20261103_1106_app-market-containers-and-editing](app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261103_1149_builtin-skill-catalog](builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1730_diff-files-tool](F_20261117_1730_diff-files-tool.md) | F | 新增跨平台文件与文本结构化差异对比工具 (diff_files) | zhuxiangju | 无独立 D：新增基于标准库 difflib 的跨平台文件与文本差异比对工具 diff_files，无独立前置设计文档。 |
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261119_1039_app-hub](F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261121_0906_swarmchat-auto-reply](F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261126_1110_presentation-team-companion](F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |
| [F_20261129_2306_host-plugin-panel-auto-open](F_20261129_2306_host-plugin-panel-auto-open.md) | F | 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起 | kusanagima | 无独立 D：对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。 |
| [F_20261201_1200_todo-write-consumer-migration](F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261202_1429_private-web-reasoning-and-tool-activity](F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |
| [F_20261207_1220_webui-package-local-storage](F_20261207_1220_webui-package-local-storage.md) | F | 页内插件本地存储与设置项挂载 | xiaoyao42 | 无独立 D：延续 0.2.10 拆分方案 A9 和已有设置槽位规约，按 07 分块评审确认的职责实施。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261110_2026_affinity-settings](F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D-20261111-1722-team-goal-config/design.md) |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-trajectory"></a>

## jiuwenswarm/channels/web/frontend/src/features/trajectory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261112_1120_goal-assessment-view](F_20261112_1120_goal-assessment-view.md) | F | Goal 评估轨迹独立展示与回放隔离 | alan_cheng | agent-core:D-20261112-1120-goal-assessment-isolation（非本仓或待定位） |

<a id="module-jiuwenswarm-common"></a>

## jiuwenswarm/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1149_builtin-skill-catalog](builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261110_2026_affinity-settings](F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261124_1130_prompt-source-consolidation](F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [F_20261203_1735_macos-hopper-manual-configuration](F_20261203_1735_macos-hopper-manual-configuration.md) | F | macOS Hopper 改为手动下载与配置 | xiaotian077 | 无独立 D：这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。 |
| [F_20261204_1654_mcp-server-tls](F_20261204_1654_mcp-server-tls.md) | F | AgentServer 的 MCP 服务端证书配置 | hemxzp | 无独立 D：按公仓 issue 7795 确认的范围直接实施。 |
| [F_20261205_0004_session-model-mode](F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |
| [F_20261226_2215_agentos-mcp-truststore](F_20261226_2215_agentos-mcp-truststore.md) | F | AgentOS 使用系统信任库校验远程 MCP 服务 | kdgmpw | 无独立 D：按用户确认的方案接入 agent-core 的系统信任库能力。 |
| [F_20261228_1512_audit-jsonl-rotation](F_20261228_1512_audit-jsonl-rotation.md) | F | 智能审批持久审计日志轮转 | nypdmax | [D-20261228-1456-audit-jsonl-rotation](../designs/active/D-20261228-1456-audit-jsonl-rotation/design.md) |

<a id="module-jiuwenswarm-common-config_panel"></a>

## jiuwenswarm/common/config_panel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |

<a id="module-jiuwenswarm-common-e2a"></a>

## jiuwenswarm/common/e2a

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261116_2021_local-req-method](F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |

<a id="module-jiuwenswarm-common-schema"></a>

## jiuwenswarm/common/schema

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261116_2021_local-req-method](F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |

<a id="module-jiuwenswarm-enterprise-team"></a>

## jiuwenswarm/enterprise/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |

<a id="module-jiuwenswarm-extensions-app_market"></a>

## jiuwenswarm/extensions/app_market

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1106_app-market-containers-and-editing](app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261103_1501_app-role-session](app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261116_2021_local-req-method](F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |
| [F_20261119_1039_app-hub](F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |

<a id="module-jiuwenswarm-extensions-sdk"></a>

## jiuwenswarm/extensions/sdk

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |

<a id="module-jiuwenswarm-extensions-video_duplex"></a>

## jiuwenswarm/extensions/video_duplex

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261116_2021_local-req-method](F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |

<a id="module-jiuwenswarm-extensions_v2"></a>

## jiuwenswarm/extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261207_1220_webui-package-local-storage](F_20261207_1220_webui-package-local-storage.md) | F | 页内插件本地存储与设置项挂载 | xiaoyao42 | 无独立 D：延续 0.2.10 拆分方案 A9 和已有设置槽位规约，按 07 分块评审确认的职责实施。 |
| [F_20261215_1623_desktop-builtin-webui](F_20261215_1623_desktop-builtin-webui.md) | F | 桌面产品内置 WebUI 包与发布隔离 | xiaoyao42 | 无独立 D：沿用既有桌面品牌清单和 WebUI 发布事务，按产品首次启动无需手工导入的明确需求扩展。 |

<a id="module-jiuwenswarm-extensions_v2-webui"></a>

## jiuwenswarm/extensions_v2/webui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261129_2306_host-plugin-panel-auto-open](F_20261129_2306_host-plugin-panel-auto-open.md) | F | 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起 | kusanagima | 无独立 D：对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。 |

<a id="module-jiuwenswarm-observability"></a>

## jiuwenswarm/observability

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261112_1120_goal-assessment-view](F_20261112_1120_goal-assessment-view.md) | F | Goal 评估轨迹独立展示与回放隔离 | alan_cheng | agent-core:D-20261112-1120-goal-assessment-isolation（非本仓或待定位） |

<a id="module-jiuwenswarm-resources"></a>

## jiuwenswarm/resources

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills"></a>

## jiuwenswarm/resources/agent/workspace/skills

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1149_builtin-skill-catalog](builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1501_app-role-session](app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |

<a id="module-jiuwenswarm-resources-plugins-ttse"></a>

## jiuwenswarm/resources/plugins/ttse

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |

<a id="module-jiuwenswarm-resources-rea"></a>

## jiuwenswarm/resources/rea

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261203_1735_macos-hopper-manual-configuration](F_20261203_1735_macos-hopper-manual-configuration.md) | F | macOS Hopper 改为手动下载与配置 | xiaotian077 | 无独立 D：这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。 |

<a id="module-jiuwenswarm-runtime"></a>

## jiuwenswarm/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1501_app-role-session](app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261123_1526_bundled-agent-memory](F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261205_0004_session-model-mode](F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261211_0901_session-runtime-prewarm](F_20261211_0901_session-runtime-prewarm.md) | F | Work、Code、Normal 新会话实例预热 | kdgmpw | 无独立 D：依据用户确认的完整实例预热池方向实施。 |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261213_1214_first-turn-read-dedup](F_20261213_1214_first-turn-read-dedup.md) | F | 首轮会话读取、共享工具注册与项目记忆 Git 查询去重 | kdgmpw | 无独立 D：沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-jiuwenswarm-server"></a>

## jiuwenswarm/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |
| [F_20261226_2215_agentos-mcp-truststore](F_20261226_2215_agentos-mcp-truststore.md) | F | AgentOS 使用系统信任库校验远程 MCP 服务 | kdgmpw | 无独立 D：按用户确认的方案接入 agent-core 的系统信任库能力。 |

<a id="module-jiuwenswarm-server-control"></a>

## jiuwenswarm/server/control

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D-20261111-1722-team-goal-config/design.md) |

<a id="module-jiuwenswarm-server-jiuwenmate"></a>

## jiuwenswarm/server/jiuwenmate

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261202_1429_private-web-reasoning-and-tool-activity](F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |

<a id="module-jiuwenswarm-server-runtime"></a>

## jiuwenswarm/server/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261211_0901_session-runtime-prewarm](F_20261211_0901_session-runtime-prewarm.md) | F | Work、Code、Normal 新会话实例预热 | kdgmpw | 无独立 D：依据用户确认的完整实例预热池方向实施。 |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-jiuwenswarm-server-runtime-agent_adapter"></a>

## jiuwenswarm/server/runtime/agent_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F-20261118-1150-team-document-memory](F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261027_1843_ttse-plugin-rail](F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [F_20261027_2015_bilingual-progressive-tool-discovery](jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261029_1757_mcp-app-agent-stack-refresh](F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261103_1149_builtin-skill-catalog](builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261103_1501_app-role-session](app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261123_1526_bundled-agent-memory](F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261201_1200_todo-write-consumer-migration](F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261202_1533_managed-chat-chrome](F_20261202_1533_managed-chat-chrome.md) | F | 外部 Chrome 按单 Agent 会话并行 | ShowHsiang | 无独立 D：用户明确选择每个会话独立进程和登录态，复用已有 SDK 实例机制，无独立设计文档。 |
| [F_20261210_1050_deferred_tool_catalog_prefix](F_20261210_1050_deferred_tool_catalog_prefix.md) | F | 默认渐进式工具目录前置与短描述 | yanzhijun | 无独立 D：用户明确指定仅调整默认延迟工具的首份逐项目录，未独立建 D。 |
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |
| [F_20261210_1702_request-time-runtime-attachment](F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |
| [F_20261213_1214_first-turn-read-dedup](F_20261213_1214_first-turn-read-dedup.md) | F | 首轮会话读取、共享工具注册与项目记忆 Git 查询去重 | kdgmpw | 无独立 D：沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |
| [F_20261216_1439_normal-file-tools](F_20261216_1439_normal-file-tools.md) | F | normal 补充文件编辑与搜索工具 | MengHan18 | 无独立 D：用户明确授权在最新 releases/0.2.10 的 normal 模式补充四个现有文件工具，不另建方案。 |

<a id="module-jiuwenswarm-server-runtime-marketplace"></a>

## jiuwenswarm/server/runtime/marketplace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1039_app-hub](F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |

<a id="module-jiuwenswarm-server-runtime-session"></a>

## jiuwenswarm/server/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1501_app-role-session](app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261205_0004_session-model-mode](F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |
| [F_20261213_1214_first-turn-read-dedup](F_20261213_1214_first-turn-read-dedup.md) | F | 首轮会话读取、共享工具注册与项目记忆 Git 查询去重 | kdgmpw | 无独立 D：沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-jiuwenswarm-server-runtime-skill"></a>

## jiuwenswarm/server/runtime/skill

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1149_builtin-skill-catalog](builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |

<a id="module-jiuwenswarm-server-worker"></a>

## jiuwenswarm/server/worker

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261211_0901_session-runtime-prewarm](F_20261211_0901_session-runtime-prewarm.md) | F | Work、Code、Normal 新会话实例预热 | kdgmpw | 无独立 D：依据用户确认的完整实例预热池方向实施。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-scripts"></a>

## scripts

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261120_1707_multica_acp](F_20261120_1707_multica_acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | 无独立 D：DEV-3 的首版接入方案记录在事项讨论中。 |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-session-management"></a>

## session-management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-tests"></a>

## tests

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261113_1040_del-ut-slim](F_20261113_1040_del-ut-slim.md) | F | develop 测试库瘦身第一批：删除 agent-gateway 镜像测试层与死代码副本 | kdgmpw | 无独立 D：基于会话内对 develop 测试库的两轮静态扫描（10 个分组深扫 + 17,316 个用例级 AST 指纹比对）与上游 agent-gateway 仓的逐字节校验，用户在会话中直接确认执行，无独立设计编号。 |

<a id="module-tests-unit_tests"></a>

## tests/unit_tests

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-tests-unit_tests-agentserver"></a>

## tests/unit_tests/agentserver

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-work-agent"></a>

## work-agent

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-worker-dispatch"></a>

## worker-dispatch

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |
