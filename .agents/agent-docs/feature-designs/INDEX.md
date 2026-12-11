---
title: 设计文档索引
author: sync_documents.py
generated: true
---

<!-- 本文件由 .agents/skills/jw-design/scripts/generate_index.py 自动生成，请勿手改。重新生成：python .agents/skills/jw-design/scripts/generate_index.py -->

# 设计文档索引 (INDEX)

按模块目录分组，组内按生命周期展示；跨模块设计在各相关模块下列出。

## 模块目录

| 模块 |
|---|
| [agent-core/agent-teams](#module-agent-core-agent-teams) |
| [agent-core/events](#module-agent-core-events) |
| [agent-core/harness](#module-agent-core-harness) |
| [agent-core/swarmflow](#module-agent-core-swarmflow) |
| [agent-harness](#module-agent-harness) |
| [agent-runtime](#module-agent-runtime) |
| [agent-server](#module-agent-server) |
| [app-market](#module-app-market) |
| [app-plugin-sdk](#module-app-plugin-sdk) |
| [channel-access](#module-channel-access) |
| [enterprise-policy](#module-enterprise-policy) |
| [enterprise-skills](#module-enterprise-skills) |
| [gateway-messaging](#module-gateway-messaging) |
| [jiuwenmate](#module-jiuwenmate) |
| [mcp-management](#module-mcp-management) |
| [multimodal-duplex](#module-multimodal-duplex) |
| [observability](#module-observability) |
| [ptc-runtime](#module-ptc-runtime) |
| [session-management](#module-session-management) |
| [skill-management](#module-skill-management) |
| [team-agent](#module-team-agent) |
| [tool-discovery](#module-tool-discovery) |
| [tui](#module-tui) |
| [web-gateway](#module-web-gateway) |
| [web-ui](#module-web-ui) |

<a id="module-agent-core-agent-teams"></a>

## agent-core/agent-teams

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-team-session-runtime-integration](active/D_20260917_team-session-runtime/design.md) | Team 模式接入统一 Session Runtime | in-development | @zhanglongmin | core | 2026-10-09 |
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [team_worktree_isolation_agenttool_cn](archive/D_20260612_teammate-worktree-isolation/design.md) | Team Teammate Worktree Isolation 设计文档 | shipped | 待确认 | — | 2026-06-12 |
| [team_expert_group_manifest_design](archive/D_expert-group-manifest/design.md) | Team 模式接入专家团 Manifest 加载设计 | shipped | 待确认 | — | — |
| [team_permission_design](archive/D_member-permissions/design.md) | Team 模式 Permissions 设计方案 | shipped | 待确认 | — | — |

<a id="module-agent-core-events"></a>

## agent-core/events

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-agent-core-harness"></a>

## agent-core/harness

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [team_worktree_isolation_agenttool_cn](archive/D_20260612_teammate-worktree-isolation/design.md) | Team Teammate Worktree Isolation 设计文档 | shipped | 待确认 | — | 2026-06-12 |
| [team_expert_group_manifest_design](archive/D_expert-group-manifest/design.md) | Team 模式接入专家团 Manifest 加载设计 | shipped | 待确认 | — | — |
| [team_permission_design](archive/D_member-permissions/design.md) | Team 模式 Permissions 设计方案 | shipped | 待确认 | — | — |

<a id="module-agent-core-swarmflow"></a>

## agent-core/swarmflow

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-jiuwen-tui-swarmflow-human-session-adaptation](archive/D_20260717_jiuwen-tui-swarmflow-session-and-human-input/design.md) | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | shipped | @chenchunzhou | core | 2026-07-28 |
| [D-20261107-1635-jiuwen-tui-nested-workflow-and-budget-observability](archive/D_20260730_jiuwen-tui-swarmflow-nested-runs-and-budget/design.md) | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | shipped | @chenchunzhou | observability | 2026-08-06 |
| [D-20261107-1635-swarmflow-verify-fork-observability](archive/D_20260922_swarmflow-verify-fork-view/design.md) | swarmflow verify / fork 可观测与前端呈现 | shipped | @xiajing | observability | 2026-09-29 |

<a id="module-agent-harness"></a>

## agent-harness

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1040-plugin-runtime-lifecycle](proposals/D_plugin-runtime-lifecycle/design.md) | 原生插件服务注入与装备生命周期 | draft | henry hu | harness | 2026-11-23 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D_20261103_1123_builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [team_expert_group_manifest_design](archive/D_expert-group-manifest/design.md) | Team 模式接入专家团 Manifest 加载设计 | shipped | 待确认 | — | — |
| [team_permission_design](archive/D_member-permissions/design.md) | Team 模式 Permissions 设计方案 | shipped | 待确认 | — | — |

<a id="module-agent-runtime"></a>

## agent-runtime

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |
| [D-20261123-1040-plugin-runtime-lifecycle](proposals/D_plugin-runtime-lifecycle/design.md) | 原生插件服务注入与装备生命周期 | draft | henry hu | harness | 2026-11-23 |
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-team-session-runtime-integration](active/D_20260917_team-session-runtime/design.md) | Team 模式接入统一 Session Runtime | in-development | @zhanglongmin | core | 2026-10-09 |
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-jiuwen-tui-swarmflow-human-session-adaptation](archive/D_20260717_jiuwen-tui-swarmflow-session-and-human-input/design.md) | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | shipped | @chenchunzhou | core | 2026-07-28 |
| [D-20261123-1625-bilingual-progressive-tool-discovery](archive/D_bilingual-progressive-tool-discovery/design.md) | 渐进式工具发现与双语目录 | shipped | henry hu | harness | 2026-11-23 |
| [D-20261123-1040-mcp-app-messaging-and-context](archive/D_mcp-app-messaging-and-context/design.md) | MCP App 消息与上下文投递 | shipped | henry hu | protocol | 2026-11-23 |
| [D-20261123-1040-swarmflow-host-recovery](archive/D_swarmflow-host-recovery/design.md) | Team SwarmFlow 宿主归因与恢复协作 | shipped | henry hu | harness | 2026-11-23 |

<a id="module-agent-server"></a>

## agent-server

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |
| [D-20261208-1641-server-memory-optimization](proposals/D_20261208_1641_server-memory-optimization/design.md) | Server 内存优化设计 | draft | kdgmpw | core | 2026-12-08 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-trajectory-session-store-and-serving](archive/D_20260915_trajectory-store-and-api/design.md) | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | shipped | @alan_cheng | observability | 2026-09-15 |
| [D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery](archive/D_jiuwenmate-im-ingress-delivery/design.md) | JiuwenMate IM 接入与候选结果投递 | shipped | henry hu | core | 2026-11-06 |

<a id="module-app-market"></a>

## app-market

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |

<a id="module-app-plugin-sdk"></a>

## app-plugin-sdk

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1040-plugin-runtime-lifecycle](proposals/D_plugin-runtime-lifecycle/design.md) | 原生插件服务注入与装备生命周期 | draft | henry hu | harness | 2026-11-23 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |

<a id="module-channel-access"></a>

## channel-access

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1638-gateway-session-e2a](archive/D_gateway-session-e2a/design.md) | Web 会话管理与 E2A 转发 | shipped | henry hu | protocol | 2026-11-23 |

<a id="module-enterprise-policy"></a>

## enterprise-policy

<a id="module-enterprise-skills"></a>

## enterprise-skills

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-gateway-messaging"></a>

## gateway-messaging

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-jiuwenmate"></a>

## jiuwenmate

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |
| [jiuwenmate-ui-desigin](proposals/D_jiuwenmate-web-ui-prototype/design.md) | JiuwenMate 前端设计 | draft | cycong_1 | — | — |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261106-1713-jiuwenmate-agent-mail-runtime](archive/D_20261023_jiuwenmate-agent-mail/design.md) | JiuwenMate 员工 Agent Mail 授权与邮件工具 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-employee-permissions-and-approvals](archive/D_20261024_jiuwenmate-permissions-and-approvals/design.md) | JiuwenMate 员工权限模式与工具审批 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-dingtalk-cli-and-user-identity](archive/D_20261029_jiuwenmate-dingtalk-cli-access/design.md) | JiuwenMate 钉钉 CLI、用户身份与群文档能力 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-colleague-configuration-and-connections](archive/D_jiuwenmate-employee-config-and-connections/design.md) | JiuwenMate 员工配置发布与连接身份 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-group-records-search-and-sharing](archive/D_jiuwenmate-group-collaboration/design.md) | JiuwenMate 群协作、历史检索与来源分享 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery](archive/D_jiuwenmate-im-ingress-delivery/design.md) | JiuwenMate IM 接入与候选结果投递 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-request-dispatch-and-control](archive/D_jiuwenmate-request-dispatch-and-control/design.md) | JiuwenMate 请求产生、执行与恢复运行时 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-web-private-conversations](archive/D_jiuwenmate-web-workbench/design.md) | JiuwenMate Web 会话工作台与管理观测 | shipped | henry hu | core | 2026-11-06 |
| [D-20261123-1247-jiuwenmate-welink-office](archive/D_jiuwenmate-welink-office/design.md) | JiuwenMate WeLink 邮件、日历与会议 | shipped | henry hu | messaging | 2026-11-23 |
| [D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge](archive/D_jiuwenmate-workspace-and-knowledge/design.md) | JiuwenMate 资源、知识与 Lark 用户环境装配 | shipped | henry hu | core | 2026-11-06 |
| [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](archive/D_20261013_jiuwenmate-persistent-agent-host/design.md) | JiuwenMate Core 宿主契约适配 | superseded | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-request-recovery](archive/D_20261015_jiuwenmate-request-recovery/design.md) | JiuwenMate 遗留请求结清与恢复调度 | superseded | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-management-observability](archive/D_20261016_jiuwenmate-management-queries-and-stats/design.md) | JiuwenMate 管理查询与执行统计 | superseded | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-scheduled-requests](archive/D_20261017_jiuwenmate-scheduled-requests/design.md) | JiuwenMate 定时任务与到期请求派发 | superseded | henry hu | core | 2026-11-06 |
| [D-20261106-1713-jiuwenmate-personal-data-cli-access](archive/D_20261022_jiuwenmate-lark-personal-data/design.md) | JiuwenMate 个人资料与 Lark CLI 用户身份 | superseded | henry hu | core | 2026-11-06 |

<a id="module-mcp-management"></a>

## mcp-management

<a id="module-multimodal-duplex"></a>

## multimodal-duplex

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

<a id="module-observability"></a>

## observability

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-trajectory-session-store-and-serving](archive/D_20260915_trajectory-store-and-api/design.md) | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | shipped | @alan_cheng | observability | 2026-09-15 |

<a id="module-ptc-runtime"></a>

## ptc-runtime

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

<a id="module-session-management"></a>

## session-management

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-team-session-runtime-integration](active/D_20260917_team-session-runtime/design.md) | Team 模式接入统一 Session Runtime | in-development | @zhanglongmin | core | 2026-10-09 |
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261104-1141-npc-team-member-sessions](active/D_20261104_1141_npc-team-member-sessions/design.md) | NPC 主从会话与按需搜索工具 | in-development | kdgmpw | harness | 2026-11-04 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1638-gateway-session-e2a](archive/D_gateway-session-e2a/design.md) | Web 会话管理与 E2A 转发 | shipped | henry hu | protocol | 2026-11-23 |

<a id="module-skill-management"></a>

## skill-management

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](active/D_20261103_1123_builtin-skill-catalog/design.md) | 内置 Skill 总目录与按需加载设计方案 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261103-1444-app-role-session](active/D_20261103_1444_app-role-session/design.md) | 应用角色会话的最小提示词运行配置 | in-development | kdgmpw | harness | 2026-11-03 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

<a id="module-team-agent"></a>

## team-agent

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-team-session-runtime-integration](active/D_20260917_team-session-runtime/design.md) | Team 模式接入统一 Session Runtime | in-development | @zhanglongmin | core | 2026-10-09 |
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [team_worktree_isolation_agenttool_cn](archive/D_20260612_teammate-worktree-isolation/design.md) | Team Teammate Worktree Isolation 设计文档 | shipped | 待确认 | — | 2026-06-12 |
| [D-20261107-1635-jiuwen-tui-swarmflow-human-session-adaptation](archive/D_20260717_jiuwen-tui-swarmflow-session-and-human-input/design.md) | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | shipped | @chenchunzhou | core | 2026-07-28 |
| [D-20261107-1635-jiuwen-tui-nested-workflow-and-budget-observability](archive/D_20260730_jiuwen-tui-swarmflow-nested-runs-and-budget/design.md) | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | shipped | @chenchunzhou | observability | 2026-08-06 |
| [D-20261107-1635-swarmflow-verify-fork-observability](archive/D_20260922_swarmflow-verify-fork-view/design.md) | swarmflow verify / fork 可观测与前端呈现 | shipped | @xiajing | observability | 2026-09-29 |
| [team_expert_group_manifest_design](archive/D_expert-group-manifest/design.md) | Team 模式接入专家团 Manifest 加载设计 | shipped | 待确认 | — | — |
| [team_permission_design](archive/D_member-permissions/design.md) | Team 模式 Permissions 设计方案 | shipped | 待确认 | — | — |
| [team_plan_design](archive/D_plan-modes/design.md) | Team Plan 模式设计文档 | shipped | 待确认 | — | — |
| [D-20261123-1040-swarmflow-host-recovery](archive/D_swarmflow-host-recovery/design.md) | Team SwarmFlow 宿主归因与恢复协作 | shipped | henry hu | harness | 2026-11-23 |

<a id="module-tool-discovery"></a>

## tool-discovery

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261123-1625-bilingual-progressive-tool-discovery](archive/D_bilingual-progressive-tool-discovery/design.md) | 渐进式工具发现与双语目录 | shipped | henry hu | harness | 2026-11-23 |

<a id="module-tui"></a>

## tui

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-jiuwen-tui-swarmflow-human-session-adaptation](archive/D_20260717_jiuwen-tui-swarmflow-session-and-human-input/design.md) | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | shipped | @chenchunzhou | core | 2026-07-28 |
| [D-20261107-1635-jiuwen-tui-nested-workflow-and-budget-observability](archive/D_20260730_jiuwen-tui-swarmflow-nested-runs-and-budget/design.md) | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | shipped | @chenchunzhou | observability | 2026-08-06 |
| [D-20261107-1635-swarmflow-verify-fork-observability](archive/D_20260922_swarmflow-verify-fork-view/design.md) | swarmflow verify / fork 可观测与前端呈现 | shipped | @xiajing | observability | 2026-09-29 |

<a id="module-web-gateway"></a>

## web-gateway

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-trajectory-session-store-and-serving](archive/D_20260915_trajectory-store-and-api/design.md) | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | shipped | @alan_cheng | observability | 2026-09-15 |
| [D-20261123-1638-gateway-session-e2a](archive/D_gateway-session-e2a/design.md) | Web 会话管理与 E2A 转发 | shipped | henry hu | protocol | 2026-11-23 |

<a id="module-web-ui"></a>

## web-ui

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | SwarmChat 群成员自动判断是否回复设计方案 | draft | weichenhao | messaging | 2026-11-24 |
| [D-20261202-2112-vllm-omni-duplex-protocol](proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | in-review | chickeyton | protocol | 2026-12-03 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](active/D_20261111_1722_team-goal-config/design.md) | Swarm 团队 Goal 配置接入方案 | in-development | alan_cheng | harness | 2026-11-11 |
| [D-20261202-1105-ptc-mode](active/D_20261202_1105_ptc-mode/design.md) | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | in-development | yangzequ | harness | 2026-12-02 |
| [D-20261204-1016-my-skills-batch-uninstall](active/D_20261204_1016_my-skills-batch-uninstall/design.md) | 我的技能批量卸载设计方案 | in-development | william9200000 | tooling | 2026-12-04 |
| [D-20261204-1537-skills-list-page](active/D_20261204_1537_skills-list-page/design.md) | 技能列表分页查询设计方案 | in-development | william9200000 | tooling | 2026-12-04 |

### 开发后 (archive)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261107-1635-trajectory-observability-web-ui](archive/D_20260915_trajectory-viewer/design.md) | 轨迹观测前端：单 Agent、Subagent 与 Team 多 Agent 轨迹 UI | shipped | @alan_cheng | observability | 2026-09-15 |
| [D-20261107-1635-swarmflow-verify-fork-observability](archive/D_20260922_swarmflow-verify-fork-view/design.md) | swarmflow verify / fork 可观测与前端呈现 | shipped | @xiajing | observability | 2026-09-29 |
| [D-20261123-1040-mcp-app-messaging-and-context](archive/D_mcp-app-messaging-and-context/design.md) | MCP App 消息与上下文投递 | shipped | henry hu | protocol | 2026-11-23 |
| [D-20261123-1040-swarmflow-host-recovery](archive/D_swarmflow-host-recovery/design.md) | Team SwarmFlow 宿主归因与恢复协作 | shipped | henry hu | harness | 2026-11-23 |

## 生命周期状态待核实

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [SDD-0030](proposals/SDD-0030-session-default-equipment/design.md) | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | — | StoneChan_ | core | 2026-11-24 |
