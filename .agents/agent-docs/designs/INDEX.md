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
| [agent_teams](#module-agent_teams) |
| [agent_teams/workflow](#module-agent_teams-workflow) |
| [channels/web/frontend](#module-channels-web-frontend) |
| [docs](#module-docs) |
| [gateway](#module-gateway) |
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
| [jiuwenswarm/server/runtime/session](#module-jiuwenswarm-server-runtime-session) |
| [jiuwenswarm/server/runtime/skill](#module-jiuwenswarm-server-runtime-skill) |
| [jiuwenswarm/server/supervisor](#module-jiuwenswarm-server-supervisor) |
| [jiuwenswarm/server/worker](#module-jiuwenswarm-server-worker) |
| [multica/server/internal/daemon](#module-multica-server-internal-daemon) |
| [multica/server/pkg/agent](#module-multica-server-pkg-agent) |
| [openjiuwen/agent_teams](#module-openjiuwen-agent_teams) |
| [packages/ptc-v8-native](#module-packages-ptc-v8-native) |
| [scripts](#module-scripts) |
| [server/runtime/agent_adapter](#module-server-runtime-agent_adapter) |
| [server/runtime/mcp](#module-server-runtime-mcp) |
| [server/runtime/session](#module-server-runtime-session) |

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

<a id="module-channels-web-frontend"></a>

## channels/web/frontend

<a id="module-docs"></a>

## docs

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |

<a id="module-gateway"></a>

## gateway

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

## 生命周期状态待核实

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0030](proposals/D_20261120_session-default-equipment/design.md) | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | implemented | StoneChan_ | core | 2026-11-24 |
