---
title: 设计文档索引
generated: true
---

<!-- 本文件由 .agents/skills/jw-design/scripts/generate_index.py 自动生成，请勿手改。重新生成：python .agents/skills/jw-design/scripts/generate_index.py -->

# 设计文档索引 (INDEX)

按模块目录分组，组内按生命周期展示；跨模块设计在各相关模块下列出。

## 模块目录

| 模块 |
|---|
| [agent-core/openjiuwen/agent_teams](#module-agent-core-openjiuwen-agent_teams) |
| [agent-core/openjiuwen/core/events](#module-agent-core-openjiuwen-core-events) |
| [agent-gateway/agent_gateway/channel_manager/web](#module-agent-gateway-agent_gateway-channel_manager-web) |
| [agent-gateway/agent_gateway/common](#module-agent-gateway-agent_gateway-common) |
| [agent-gateway/agent_gateway/message_handler](#module-agent-gateway-agent_gateway-message_handler) |
| [agent-harness](#module-agent-harness) |
| [agent-plugin-runtime](#module-agent-plugin-runtime) |
| [agent-runtime](#module-agent-runtime) |
| [agent-server](#module-agent-server) |
| [agent_teams](#module-agent_teams) |
| [agent_teams/workflow](#module-agent_teams-workflow) |
| [channel-access](#module-channel-access) |
| [channels/web/frontend](#module-channels-web-frontend) |
| [connectors](#module-connectors) |
| [docs](#module-docs) |
| [extension-runtime](#module-extension-runtime) |
| [gateway](#module-gateway) |
| [jiuwenmate](#module-jiuwenmate) |
| [jiuwenswarm](#module-jiuwenswarm) |
| [jiuwenswarm/acp](#module-jiuwenswarm-acp) |
| [jiuwenswarm/agents/harness](#module-jiuwenswarm-agents-harness) |
| [jiuwenswarm/agents/harness/common](#module-jiuwenswarm-agents-harness-common) |
| [jiuwenswarm/agents/harness/ptc](#module-jiuwenswarm-agents-harness-ptc) |
| [jiuwenswarm/agents/harness/team](#module-jiuwenswarm-agents-harness-team) |
| [jiuwenswarm/agents/swarm](#module-jiuwenswarm-agents-swarm) |
| [jiuwenswarm/channels/web](#module-jiuwenswarm-channels-web) |
| [jiuwenswarm/channels/web/frontend](#module-jiuwenswarm-channels-web-frontend) |
| [jiuwenswarm/channels/web/frontend/src/features/settings](#module-jiuwenswarm-channels-web-frontend-src-features-settings) |
| [jiuwenswarm/common](#module-jiuwenswarm-common) |
| [jiuwenswarm/common/config_panel](#module-jiuwenswarm-common-config_panel) |
| [jiuwenswarm/extensions/app_market](#module-jiuwenswarm-extensions-app_market) |
| [jiuwenswarm/extensions/runtime_management_extension](#module-jiuwenswarm-extensions-runtime_management_extension) |
| [jiuwenswarm/extensions/video_duplex](#module-jiuwenswarm-extensions-video_duplex) |
| [jiuwenswarm/gateway/channel_manager/web](#module-jiuwenswarm-gateway-channel_manager-web) |
| [jiuwenswarm/observability](#module-jiuwenswarm-observability) |
| [jiuwenswarm/resources/agent/workspace/skills](#module-jiuwenswarm-resources-agent-workspace-skills) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin) |
| [jiuwenswarm/runtime](#module-jiuwenswarm-runtime) |
| [jiuwenswarm/runtime/session](#module-jiuwenswarm-runtime-session) |
| [jiuwenswarm/server](#module-jiuwenswarm-server) |
| [jiuwenswarm/server/control](#module-jiuwenswarm-server-control) |
| [jiuwenswarm/server/front](#module-jiuwenswarm-server-front) |
| [jiuwenswarm/server/jiuwenmate](#module-jiuwenswarm-server-jiuwenmate) |
| [jiuwenswarm/server/runtime](#module-jiuwenswarm-server-runtime) |
| [jiuwenswarm/server/runtime/agent_adapter](#module-jiuwenswarm-server-runtime-agent_adapter) |
| [jiuwenswarm/server/runtime/mcp](#module-jiuwenswarm-server-runtime-mcp) |
| [jiuwenswarm/server/runtime/session](#module-jiuwenswarm-server-runtime-session) |
| [jiuwenswarm/server/runtime/skill](#module-jiuwenswarm-server-runtime-skill) |
| [jiuwenswarm/server/supervisor](#module-jiuwenswarm-server-supervisor) |
| [jiuwenswarm/server/worker](#module-jiuwenswarm-server-worker) |
| [model-management](#module-model-management) |
| [multica/server/internal/daemon](#module-multica-server-internal-daemon) |
| [multica/server/pkg/agent](#module-multica-server-pkg-agent) |
| [openjiuwen/agent_teams](#module-openjiuwen-agent_teams) |
| [packages/ptc-v8-native](#module-packages-ptc-v8-native) |
| [scripts](#module-scripts) |
| [server/runtime/agent_adapter](#module-server-runtime-agent_adapter) |
| [server/runtime/mcp](#module-server-runtime-mcp) |
| [server/runtime/session](#module-server-runtime-session) |
| [session-management](#module-session-management) |
| [team-agent](#module-team-agent) |
| [tool-discovery](#module-tool-discovery) |
| [web-gateway](#module-web-gateway) |
| [web-ui](#module-web-ui) |
| [worker-dispatch](#module-worker-dispatch) |

<a id="module-agent-core-openjiuwen-agent_teams"></a>

## agent-core/openjiuwen/agent_teams

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

<a id="module-agent-core-openjiuwen-core-events"></a>

## agent-core/openjiuwen/core/events

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent-gateway-agent_gateway-channel_manager-web"></a>

## agent-gateway/agent_gateway/channel_manager/web

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent-gateway-agent_gateway-common"></a>

## agent-gateway/agent_gateway/common

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent-gateway-agent_gateway-message_handler"></a>

## agent-gateway/agent_gateway/message_handler

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent-harness"></a>

## agent-harness

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1040-plugin-runtime-lifecycle](proposals/D_20261123_1040_plugin-runtime-lifecycle/design.md) | 原生插件服务注入与装备生命周期 | draft | henry hu | harness | 2026-11-23 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-1526-enterprise-session-authorization-mode](active/D_20261230_1526_enterprise-session-authorization-mode/design.md) | 企业版会话页「默认权限 / 完全授权」两模式移植到 develop | in-development | yuzengjie01 | security | 2026-12-30 |

<a id="module-agent-plugin-runtime"></a>

## agent-plugin-runtime

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1040-plugin-runtime-lifecycle](proposals/D_20261123_1040_plugin-runtime-lifecycle/design.md) | 原生插件服务注入与装备生命周期 | draft | henry hu | harness | 2026-11-23 |

<a id="module-agent-runtime"></a>

## agent-runtime

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1040-plugin-runtime-lifecycle](proposals/D_20261123_1040_plugin-runtime-lifecycle/design.md) | 原生插件服务注入与装备生命周期 | draft | henry hu | harness | 2026-11-23 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261223-1209-session-create](active/D_20261223_1209_session-create/design.md) | 在会话创建前开放插件处理 | in-development | 刘瑜 | core | 2026-12-25 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1040-mcp-app-messaging-and-context](archive/D_20261123_1040_mcp-app-messaging-and-context/design.md) | MCP App 消息与上下文投递 | shipped | henry hu | protocol | 2026-11-23 |
| [D-20261123-1040-swarmflow-host-recovery](archive/D_20261123_1040_swarmflow-host-recovery/design.md) | Team SwarmFlow 宿主归因与恢复协作 | shipped | henry hu | harness | 2026-11-23 |
| [D-20261123-1625-bilingual-progressive-tool-discovery](archive/D_20261123_1625_bilingual-progressive-tool-discovery/design.md) | 渐进式工具发现与双语目录 | shipped | henry hu | harness | 2026-11-23 |

<a id="module-agent-server"></a>

## agent-server

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-1526-enterprise-session-authorization-mode](active/D_20261230_1526_enterprise-session-authorization-mode/design.md) | 企业版会话页「默认权限 / 完全授权」两模式移植到 develop | in-development | yuzengjie01 | security | 2026-12-30 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery](archive/D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md) | JiuwenMate IM 接入与候选结果投递 | shipped | henry hu | core | 2026-11-06 |

<a id="module-agent_teams"></a>

## agent_teams

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0029](proposals/D_20260917_team-session-runtime-integration/design.md) | Team 模式接入统一 Session Runtime | draft | @zhanglongmin | core | 2026-10-09 |

<a id="module-agent_teams-workflow"></a>

## agent_teams/workflow

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0009](archive/D_20260717_jiuwen-tui-swarmflow-human-session-adaptation/design.md) | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | shipped | @chenchunzhou | core | 2026-07-28 |
| [SDD-0010](archive/D_20260730_jiuwen-tui-nested-workflow-and-budget-observability/design.md) | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | shipped | @chenchunzhou | observability | 2026-08-06 |
| [SDD-0028](archive/D_20260922_swarmflow-verify-fork-observability/design.md) | swarmflow verify / fork 可观测与前端呈现 | shipped | @xiajing | observability | 2026-09-29 |

<a id="module-channel-access"></a>

## channel-access

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1638-gateway-session-e2a](archive/D_20261123_1638_gateway-session-e2a/design.md) | Web 会话管理与 E2A 转发 | shipped | henry hu | protocol | 2026-11-23 |

<a id="module-channels-web-frontend"></a>

## channels/web/frontend

<a id="module-connectors"></a>

## connectors

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261215-1106-qcc-mcp-oauth](proposals/D-20261215-1106-qcc-mcp-oauth/design.md) | 企查查 MCP 连接器 OAuth 2.0 授权接入设计方案 | draft | dufengyang | core | 2026-12-16 |

<a id="module-docs"></a>

## docs

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |

<a id="module-extension-runtime"></a>

## extension-runtime

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261223-1209-session-create](active/D_20261223_1209_session-create/design.md) | 在会话创建前开放插件处理 | in-development | 刘瑜 | core | 2026-12-25 |
| [D-20261226-1731-server-start](active/D_20261226_1731_server-start/design.md) | Worker 首次就绪时通知插件 | in-development | 刘瑜 | core | 2026-12-28 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261222-1000-session-turn-failed](archive/D_20261222_1000_session-turn-failed/design.md) | 会话执行失败通知事件 session.turn_failed | shipped | Ziliang_Zhou | protocol | 2026-12-26 |

<a id="module-gateway"></a>

## gateway

<a id="module-jiuwenmate"></a>

## jiuwenmate

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261106-1713-jiuwenmate-agent-mail-runtime](archive/D_20261106_1713_jiuwenmate-agent-mail/design.md) | JiuwenMate 员工 Agent Mail 授权与邮件工具 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-dingtalk-cli-and-user-identity](archive/D_20261106_1713_jiuwenmate-dingtalk-cli-access/design.md) | JiuwenMate 钉钉 CLI、用户身份与群文档能力 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-colleague-configuration-and-connections](archive/D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md) | JiuwenMate 员工配置发布与连接身份 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-group-records-search-and-sharing](archive/D_20261106_1713_jiuwenmate-group-collaboration/design.md) | JiuwenMate 群协作、历史检索与来源分享 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery](archive/D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md) | JiuwenMate IM 接入与候选结果投递 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-employee-permissions-and-approvals](archive/D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md) | JiuwenMate 员工权限模式与工具审批 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-request-dispatch-and-control](archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) | JiuwenMate 请求产生、执行与恢复运行时 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-web-private-conversations](archive/D_20261106_1713_jiuwenmate-web-workbench/design.md) | JiuwenMate Web 会话工作台与管理观测 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge](archive/D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md) | JiuwenMate 资源、知识与 Lark 用户环境装配 | shipped | henry hu | core | 2026-11-06 |
| [D-20261123-1247-jiuwenmate-welink-office](archive/D_20261123_1247_jiuwenmate-welink-office/design.md) | JiuwenMate WeLink 邮件、日历与会议 | shipped | henry hu | messaging | 2026-11-23 |
| [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](archive/D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) | JiuwenMate Core 宿主契约适配 | superseded | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-personal-data-cli-access](archive/D_20261106_1713_jiuwenmate-lark-personal-data/design.md) | JiuwenMate 个人资料与 Lark CLI 用户身份 | superseded | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-management-observability](archive/D_20261106_1713_jiuwenmate-management-queries-and-stats/design.md) | JiuwenMate 管理查询与执行统计 | superseded | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-request-recovery](archive/D_20261106_1713_jiuwenmate-request-recovery/design.md) | JiuwenMate 遗留请求结清与恢复调度 | superseded | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-scheduled-requests](archive/D_20261106_1713_jiuwenmate-scheduled-requests/design.md) | JiuwenMate 定时任务与到期请求派发 | superseded | henry hu | core | 2026-11-06 |

<a id="module-jiuwenswarm"></a>

## jiuwenswarm

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0009](archive/D_20260717_jiuwen-tui-swarmflow-human-session-adaptation/design.md) | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | shipped | @chenchunzhou | core | 2026-07-28 |
| [SDD-0010](archive/D_20260730_jiuwen-tui-nested-workflow-and-budget-observability/design.md) | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | shipped | @chenchunzhou | observability | 2026-08-06 |
| [SDD-0028](archive/D_20260922_swarmflow-verify-fork-observability/design.md) | swarmflow verify / fork 可观测与前端呈现 | shipped | @xiajing | observability | 2026-09-29 |

<a id="module-jiuwenswarm-acp"></a>

## jiuwenswarm/acp

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261211-1305-multica-acp-code](proposals/D_20261211_1305_multica-acp-code/design.md) | Multica 原生 ACP 单 Agent Code 会话与工作区简报 | draft | alan_cheng | protocol | 2026-12-11 |

<a id="module-jiuwenswarm-agents-harness"></a>

## jiuwenswarm/agents/harness

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261211-1305-multica-acp-code](proposals/D_20261211_1305_multica-acp-code/design.md) | Multica 原生 ACP 单 Agent Code 会话与工作区简报 | draft | alan_cheng | protocol | 2026-12-11 |

<a id="module-jiuwenswarm-agents-harness-common"></a>

## jiuwenswarm/agents/harness/common

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D_20261103_1123_builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-agents-harness-ptc"></a>

## jiuwenswarm/agents/harness/ptc

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-agents-harness-team"></a>

## jiuwenswarm/agents/harness/team

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-jiuwenswarm-agents-swarm"></a>

## jiuwenswarm/agents/swarm

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

<a id="module-jiuwenswarm-channels-web"></a>

## jiuwenswarm/channels/web

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](active/D_20261207_1057_session-execution-state-boundaries/design.md) | 会话执行状态、事件缓冲与故障恢复分层设计 | in-development | douran | core | 2026-12-07 |

<a id="module-jiuwenswarm-channels-web-frontend"></a>

## jiuwenswarm/channels/web/frontend

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261215-1106-qcc-mcp-oauth](proposals/D-20261215-1106-qcc-mcp-oauth/design.md) | 企查查 MCP 连接器 OAuth 2.0 授权接入设计方案 | draft | dufengyang | core | 2026-12-16 |
| [SDD-0026](proposals/D_20260915_trajectory-observability-web-ui/design.md) | 轨迹观测前端：单 Agent、Subagent 与 Team 多 Agent 轨迹 UI | draft | @alan_cheng | observability | 2026-09-15 |
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-jiuwenswarm-common"></a>

## jiuwenswarm/common

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1641-server-memory-optimization](proposals/D_20261208_1641_server-memory-optimization/design.md) | Server 内存优化设计 | draft | kdgmpw | core | 2026-12-08 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D_20261103_1123_builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-jiuwenswarm-common-config_panel"></a>

## jiuwenswarm/common/config_panel

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-jiuwenswarm-extensions-app_market"></a>

## jiuwenswarm/extensions/app_market

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |

<a id="module-jiuwenswarm-extensions-runtime_management_extension"></a>

## jiuwenswarm/extensions/runtime_management_extension

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-jiuwenswarm-extensions-video_duplex"></a>

## jiuwenswarm/extensions/video_duplex

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

<a id="module-jiuwenswarm-gateway-channel_manager-web"></a>

## jiuwenswarm/gateway/channel_manager/web

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0025](proposals/D_20260915_trajectory-session-store-and-serving/design.md) | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | draft | @alan_cheng | observability | 2026-09-15 |

<a id="module-jiuwenswarm-observability"></a>

## jiuwenswarm/observability

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0025](proposals/D_20260915_trajectory-session-store-and-serving/design.md) | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | draft | @alan_cheng | observability | 2026-09-15 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills"></a>

## jiuwenswarm/resources/agent/workspace/skills

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D_20261103_1123_builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |

<a id="module-jiuwenswarm-runtime"></a>

## jiuwenswarm/runtime

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-runtime-session"></a>

## jiuwenswarm/runtime/session

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](active/D_20261207_1057_session-execution-state-boundaries/design.md) | 会话执行状态、事件缓冲与故障恢复分层设计 | in-development | douran | core | 2026-12-07 |

<a id="module-jiuwenswarm-server"></a>

## jiuwenswarm/server

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261208-1641-server-memory-optimization](proposals/D_20261208_1641_server-memory-optimization/design.md) | Server 内存优化设计 | draft | kdgmpw | core | 2026-12-08 |
| [D-20261211-1305-multica-acp-code](proposals/D_20261211_1305_multica-acp-code/design.md) | Multica 原生 ACP 单 Agent Code 会话与工作区简报 | draft | alan_cheng | protocol | 2026-12-11 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-jiuwenswarm-server-control"></a>

## jiuwenswarm/server/control

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-jiuwenswarm-server-front"></a>

## jiuwenswarm/server/front

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](active/D_20261207_1057_session-execution-state-boundaries/design.md) | 会话执行状态、事件缓冲与故障恢复分层设计 | in-development | douran | core | 2026-12-07 |

<a id="module-jiuwenswarm-server-jiuwenmate"></a>

## jiuwenswarm/server/jiuwenmate

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

<a id="module-jiuwenswarm-server-runtime"></a>

## jiuwenswarm/server/runtime

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-server-runtime-agent_adapter"></a>

## jiuwenswarm/server/runtime/agent_adapter

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-server-runtime-mcp"></a>

## jiuwenswarm/server/runtime/mcp

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261215-1106-qcc-mcp-oauth](proposals/D-20261215-1106-qcc-mcp-oauth/design.md) | 企查查 MCP 连接器 OAuth 2.0 授权接入设计方案 | draft | dufengyang | core | 2026-12-16 |

<a id="module-jiuwenswarm-server-runtime-session"></a>

## jiuwenswarm/server/runtime/session

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenswarm-server-runtime-skill"></a>

## jiuwenswarm/server/runtime/skill

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D_20261103_1123_builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-jiuwenswarm-server-supervisor"></a>

## jiuwenswarm/server/supervisor

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](active/D_20261207_1057_session-execution-state-boundaries/design.md) | 会话执行状态、事件缓冲与故障恢复分层设计 | in-development | douran | core | 2026-12-07 |

<a id="module-jiuwenswarm-server-worker"></a>

## jiuwenswarm/server/worker

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](active/D_20261207_1057_session-execution-state-boundaries/design.md) | 会话执行状态、事件缓冲与故障恢复分层设计 | in-development | douran | core | 2026-12-07 |

<a id="module-model-management"></a>

## model-management

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1823-custom-model-reasoning](active/D_20261229_1823_custom-model-reasoning/design.md) | 自定义模型的推理档位与请求模板 | in-development | lizhiyuan | protocol | 2026-12-29 |

<a id="module-multica-server-internal-daemon"></a>

## multica/server/internal/daemon

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261211-1305-multica-acp-code](proposals/D_20261211_1305_multica-acp-code/design.md) | Multica 原生 ACP 单 Agent Code 会话与工作区简报 | draft | alan_cheng | protocol | 2026-12-11 |

<a id="module-multica-server-pkg-agent"></a>

## multica/server/pkg/agent

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261211-1305-multica-acp-code](proposals/D_20261211_1305_multica-acp-code/design.md) | Multica 原生 ACP 单 Agent Code 会话与工作区简报 | draft | alan_cheng | protocol | 2026-12-11 |

<a id="module-openjiuwen-agent_teams"></a>

## openjiuwen/agent_teams

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

<a id="module-packages-ptc-v8-native"></a>

## packages/ptc-v8-native

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-scripts"></a>

## scripts

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-server-runtime-agent_adapter"></a>

## server/runtime/agent_adapter

<a id="module-server-runtime-mcp"></a>

## server/runtime/mcp

<a id="module-server-runtime-session"></a>

## server/runtime/session

<a id="module-session-management"></a>

## session-management

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261223-1209-session-create](active/D_20261223_1209_session-create/design.md) | 在会话创建前开放插件处理 | in-development | 刘瑜 | core | 2026-12-25 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1638-gateway-session-e2a](archive/D_20261123_1638_gateway-session-e2a/design.md) | Web 会话管理与 E2A 转发 | shipped | henry hu | protocol | 2026-11-23 |

<a id="module-team-agent"></a>

## team-agent

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1040-swarmflow-host-recovery](archive/D_20261123_1040_swarmflow-host-recovery/design.md) | Team SwarmFlow 宿主归因与恢复协作 | shipped | henry hu | harness | 2026-11-23 |

<a id="module-tool-discovery"></a>

## tool-discovery

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1625-bilingual-progressive-tool-discovery](archive/D_20261123_1625_bilingual-progressive-tool-discovery/design.md) | 渐进式工具发现与双语目录 | shipped | henry hu | harness | 2026-11-23 |

<a id="module-web-gateway"></a>

## web-gateway

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1638-gateway-session-e2a](archive/D_20261123_1638_gateway-session-e2a/design.md) | Web 会话管理与 E2A 转发 | shipped | henry hu | protocol | 2026-11-23 |

<a id="module-web-ui"></a>

## web-ui

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-1823-custom-model-reasoning](active/D_20261229_1823_custom-model-reasoning/design.md) | 自定义模型的推理档位与请求模板 | in-development | lizhiyuan | protocol | 2026-12-29 |
| [D-20261230-1526-enterprise-session-authorization-mode](active/D_20261230_1526_enterprise-session-authorization-mode/design.md) | 企业版会话页「默认权限 / 完全授权」两模式移植到 develop | in-development | yuzengjie01 | security | 2026-12-30 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1040-mcp-app-messaging-and-context](archive/D_20261123_1040_mcp-app-messaging-and-context/design.md) | MCP App 消息与上下文投递 | shipped | henry hu | protocol | 2026-11-23 |
| [D-20261123-1040-swarmflow-host-recovery](archive/D_20261123_1040_swarmflow-host-recovery/design.md) | Team SwarmFlow 宿主归因与恢复协作 | shipped | henry hu | harness | 2026-11-23 |

<a id="module-worker-dispatch"></a>

## worker-dispatch

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261226-1731-server-start](active/D_20261226_1731_server-start/design.md) | Worker 首次就绪时通知插件 | in-development | 刘瑜 | core | 2026-12-28 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261222-1000-session-turn-failed](archive/D_20261222_1000_session-turn-failed/design.md) | 会话执行失败通知事件 session.turn_failed | shipped | Ziliang_Zhou | protocol | 2026-12-26 |

## 生命周期状态待核实

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0030](proposals/D_20261120_session-default-equipment/design.md) | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | implemented | StoneChan_ | core | 2026-11-24 |
| [D-20261217-1148-project-session-index](active/D_20261217_1148_project-session-index/design.md) | 项目展示查询的会话投影索引 | approved | kdgmpw | core | 2026-12-17 |
