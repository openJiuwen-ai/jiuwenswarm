---
author: sync_documents.py
title: 实施与决策 F索引
generated: true
---

# 实施与决策 F索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime](#module-E-project-workswarm-agent-security-agent_shield-tool_permission-runtime) |
| [agent-gateway/agent_gateway/channel_manager/web](#module-agent-gateway-agent_gateway-channel_manager-web) |
| [agent-harness](#module-agent-harness) |
| [agent-plugin-runtime](#module-agent-plugin-runtime) |
| [agent-runtime](#module-agent-runtime) |
| [agent-runtime/applications/manager/identity_center](#module-agent-runtime-applications-manager-identity_center) |
| [agent-server](#module-agent-server) |
| [agent_gateway/channel_manager/web](#module-agent_gateway-channel_manager-web) |
| [agent_gateway/common](#module-agent_gateway-common) |
| [agent_gateway/message_handler](#module-agent_gateway-message_handler) |
| [code-agent](#module-code-agent) |
| [deploy/adx/conf](#module-deploy-adx-conf) |
| [deploy/yuanrong](#module-deploy-yuanrong) |
| [desktop](#module-desktop) |
| [docker/jiuwenswarm-ee](#module-docker-jiuwenswarm-ee) |
| [docs](#module-docs) |
| [docs/en](#module-docs-en) |
| [docs/zh](#module-docs-zh) |
| [enterprise-language-preferences](#module-enterprise-language-preferences) |
| [extension-runtime](#module-extension-runtime) |
| [extension-webui](#module-extension-webui) |
| [gateway/channel_manager/web](#module-gateway-channel_manager-web) |
| [jiuwenmate](#module-jiuwenmate) |
| [jiuwenswarm](#module-jiuwenswarm) |
| [jiuwenswarm/agents/harness](#module-jiuwenswarm-agents-harness) |
| [jiuwenswarm/agents/harness/code](#module-jiuwenswarm-agents-harness-code) |
| [jiuwenswarm/agents/harness/common](#module-jiuwenswarm-agents-harness-common) |
| [jiuwenswarm/agents/harness/common/memory](#module-jiuwenswarm-agents-harness-common-memory) |
| [jiuwenswarm/agents/harness/common/prompt](#module-jiuwenswarm-agents-harness-common-prompt) |
| [jiuwenswarm/agents/harness/common/rails](#module-jiuwenswarm-agents-harness-common-rails) |
| [jiuwenswarm/agents/harness/common/rails/interrupt](#module-jiuwenswarm-agents-harness-common-rails-interrupt) |
| [jiuwenswarm/agents/harness/common/rails/permissions](#module-jiuwenswarm-agents-harness-common-rails-permissions) |
| [jiuwenswarm/agents/harness/common/rails/project_memory](#module-jiuwenswarm-agents-harness-common-rails-project_memory) |
| [jiuwenswarm/agents/harness/common/recommendation](#module-jiuwenswarm-agents-harness-common-recommendation) |
| [jiuwenswarm/agents/harness/common/tools](#module-jiuwenswarm-agents-harness-common-tools) |
| [jiuwenswarm/agents/harness/design](#module-jiuwenswarm-agents-harness-design) |
| [jiuwenswarm/agents/harness/minimal](#module-jiuwenswarm-agents-harness-minimal) |
| [jiuwenswarm/agents/harness/ptc](#module-jiuwenswarm-agents-harness-ptc) |
| [jiuwenswarm/agents/harness/team](#module-jiuwenswarm-agents-harness-team) |
| [jiuwenswarm/agents/harness/team/rails](#module-jiuwenswarm-agents-harness-team-rails) |
| [jiuwenswarm/agents/swarm](#module-jiuwenswarm-agents-swarm) |
| [jiuwenswarm/channels/desktop](#module-jiuwenswarm-channels-desktop) |
| [jiuwenswarm/channels/desktop/electron](#module-jiuwenswarm-channels-desktop-electron) |
| [jiuwenswarm/channels/process_cli](#module-jiuwenswarm-channels-process_cli) |
| [jiuwenswarm/channels/tui](#module-jiuwenswarm-channels-tui) |
| [jiuwenswarm/channels/tui/frontend](#module-jiuwenswarm-channels-tui-frontend) |
| [jiuwenswarm/channels/web](#module-jiuwenswarm-channels-web) |
| [jiuwenswarm/channels/web/frontend](#module-jiuwenswarm-channels-web-frontend) |
| [jiuwenswarm/channels/web/frontend/src/applicationPlugins](#module-jiuwenswarm-channels-web-frontend-src-applicationPlugins) |
| [jiuwenswarm/channels/web/frontend/src/features/designer](#module-jiuwenswarm-channels-web-frontend-src-features-designer) |
| [jiuwenswarm/channels/web/frontend/src/features/settings](#module-jiuwenswarm-channels-web-frontend-src-features-settings) |
| [jiuwenswarm/channels/web/frontend/src/features/trajectory](#module-jiuwenswarm-channels-web-frontend-src-features-trajectory) |
| [jiuwenswarm/common](#module-jiuwenswarm-common) |
| [jiuwenswarm/common/config_panel](#module-jiuwenswarm-common-config_panel) |
| [jiuwenswarm/common/e2a](#module-jiuwenswarm-common-e2a) |
| [jiuwenswarm/common/schema](#module-jiuwenswarm-common-schema) |
| [jiuwenswarm/enterprise](#module-jiuwenswarm-enterprise) |
| [jiuwenswarm/enterprise/config](#module-jiuwenswarm-enterprise-config) |
| [jiuwenswarm/enterprise/team](#module-jiuwenswarm-enterprise-team) |
| [jiuwenswarm/extensions/app_market](#module-jiuwenswarm-extensions-app_market) |
| [jiuwenswarm/extensions/runtime_management_extension](#module-jiuwenswarm-extensions-runtime_management_extension) |
| [jiuwenswarm/extensions/sdk](#module-jiuwenswarm-extensions-sdk) |
| [jiuwenswarm/extensions/video_duplex](#module-jiuwenswarm-extensions-video_duplex) |
| [jiuwenswarm/extensions/video_duplex/frontend](#module-jiuwenswarm-extensions-video_duplex-frontend) |
| [jiuwenswarm/extensions_v2](#module-jiuwenswarm-extensions_v2) |
| [jiuwenswarm/extensions_v2/webui](#module-jiuwenswarm-extensions_v2-webui) |
| [jiuwenswarm/observability](#module-jiuwenswarm-observability) |
| [jiuwenswarm/office](#module-jiuwenswarm-office) |
| [jiuwenswarm/resources](#module-jiuwenswarm-resources) |
| [jiuwenswarm/resources/agent/workspace/plugins/agent_groups/designer](#module-jiuwenswarm-resources-agent-workspace-plugins-agent_groups-designer) |
| [jiuwenswarm/resources/agent/workspace/skills](#module-jiuwenswarm-resources-agent-workspace-skills) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin) |
| [jiuwenswarm/resources/plugins/ttse](#module-jiuwenswarm-resources-plugins-ttse) |
| [jiuwenswarm/resources/rea](#module-jiuwenswarm-resources-rea) |
| [jiuwenswarm/runtime](#module-jiuwenswarm-runtime) |
| [jiuwenswarm/runtime/session](#module-jiuwenswarm-runtime-session) |
| [jiuwenswarm/runtime/tool_calls](#module-jiuwenswarm-runtime-tool_calls) |
| [jiuwenswarm/server](#module-jiuwenswarm-server) |
| [jiuwenswarm/server/control](#module-jiuwenswarm-server-control) |
| [jiuwenswarm/server/front](#module-jiuwenswarm-server-front) |
| [jiuwenswarm/server/jiuwenmate](#module-jiuwenswarm-server-jiuwenmate) |
| [jiuwenswarm/server/management](#module-jiuwenswarm-server-management) |
| [jiuwenswarm/server/runtime](#module-jiuwenswarm-server-runtime) |
| [jiuwenswarm/server/runtime/agent_adapter](#module-jiuwenswarm-server-runtime-agent_adapter) |
| [jiuwenswarm/server/runtime/design](#module-jiuwenswarm-server-runtime-design) |
| [jiuwenswarm/server/runtime/designer](#module-jiuwenswarm-server-runtime-designer) |
| [jiuwenswarm/server/runtime/gateway_adapter](#module-jiuwenswarm-server-runtime-gateway_adapter) |
| [jiuwenswarm/server/runtime/marketplace](#module-jiuwenswarm-server-runtime-marketplace) |
| [jiuwenswarm/server/runtime/mcp](#module-jiuwenswarm-server-runtime-mcp) |
| [jiuwenswarm/server/runtime/session](#module-jiuwenswarm-server-runtime-session) |
| [jiuwenswarm/server/runtime/skill](#module-jiuwenswarm-server-runtime-skill) |
| [jiuwenswarm/server/sandbox](#module-jiuwenswarm-server-sandbox) |
| [jiuwenswarm/server/supervisor](#module-jiuwenswarm-server-supervisor) |
| [jiuwenswarm/server/worker](#module-jiuwenswarm-server-worker) |
| [mcpApps](#module-mcpApps) |
| [packages/ptc-v8-native](#module-packages-ptc-v8-native) |
| [scripts](#module-scripts) |
| [session-management](#module-session-management) |
| [tenant-management](#module-tenant-management) |
| [tests](#module-tests) |
| [tests/unit_tests](#module-tests-unit_tests) |
| [tests/unit_tests/agentserver](#module-tests-unit_tests-agentserver) |
| [web-ui](#module-web-ui) |
| [work-agent](#module-work-agent) |
| [worker-dispatch](#module-worker-dispatch) |
| [未分类](#module-unclassified) |

<a id="module-E-project-workswarm-agent-security-agent_shield-tool_permission-runtime"></a>

## E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1125_always-on-tool-permissions](F_20261207_1125_always-on-tool-permissions.md) | F | 接入工具权限常驻组件 | NickFuryXXX | 无独立 D：沿用 OfficeAce 的常驻组件配置，并将相同组件选择语义接入本地 DLL 运行时。 |

<a id="module-agent-gateway-agent_gateway-channel_manager-web"></a>

## agent-gateway/agent_gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |

<a id="module-agent-harness"></a>

## agent-harness

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_2023_enterprise-http-memory](F_20261215_2023_enterprise-http-memory.md) | F | 企业版单人会话接入集群 HTTP 记忆服务 | xy3pe | 无独立 D：按已明确的业务集群单实例和跨会话要求直接适配已有插件，未单独立项设计。 |
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-agent-plugin-runtime"></a>

## agent-plugin-runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_2023_enterprise-http-memory](F_20261215_2023_enterprise-http-memory.md) | F | 企业版单人会话接入集群 HTTP 记忆服务 | xy3pe | 无独立 D：按已明确的业务集群单实例和跨会话要求直接适配已有插件，未单独立项设计。 |

<a id="module-agent-runtime"></a>

## agent-runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_1040_chat-params](F_20261215_1040_chat-params.md) | F | chat.params 聊天自定义参数特性与实施 | 刘瑜 | 无独立 D：2026-12-15 确认 chat.params 方案，2026-12-21 确认用 ops.request.params() 读取本次请求的最终扩展参数。 |
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |

<a id="module-agent-runtime-applications-manager-identity_center"></a>

## agent-runtime/applications/manager/identity_center

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261203_1441_federation-session-expiry](F_20261203_1441_federation-session-expiry.md) | F | 企业用户登录授权到期与静默续期 | u010240195 | 无独立 D：需求方直接确认了续期默认值、退出条件和登录页提示的交互。 |

<a id="module-agent-server"></a>

## agent-server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |
| [F_20261217_1148_project-session-index](F_20261217_1148_project-session-index.md) | F | 项目会话索引首次构建与查询回退 | kdgmpw | [D-20261217-1148-project-session-index](../designs/active/D_20261217_1148_project-session-index/design.md) |

<a id="module-agent_gateway-channel_manager-web"></a>

## agent_gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |

<a id="module-agent_gateway-common"></a>

## agent_gateway/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |

<a id="module-agent_gateway-message_handler"></a>

## agent_gateway/message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |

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

<a id="module-desktop"></a>

## desktop

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_2310_builtin_system_plugins](F_20261215_2310_builtin-system-plugins.md) | F | 内置系统插件交付与普通插件开关迁移 | lizhiyuan | 无独立 D：沿用现有系统插件管理协议，把文件准备和旧工作区迁移集中到应用启动流程。 |

<a id="module-docker-jiuwenswarm-ee"></a>

## docker/jiuwenswarm-ee

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261201_1515_enterprise-link-mtls](F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |

<a id="module-docs"></a>

## docs

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| [F_20261120_1707_multica_acp](F_20261120_1707_multica-acp-code_multica-acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | [D-20261211-1305-multica-acp-code](../designs/proposals/D_20261211_1305_multica-acp-code/design.md) |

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

<a id="module-extension-runtime"></a>

## extension-runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261214_1520_request-method](F_20261214_1520_request-method.md) | F | request.method / ops.request.method 自定义方法分发 | 刘瑜 | 无独立 D：用户明确要求在 develop 实现自定义方法命名空间；沿用既有 EventBus 与 Ops Builder，不另设独立架构设计或审批结论。 |
| [F_20261214_1720_session-measure](F_20261214_1720_session-measure.md) | F | session.measure / ops.session.measure 会话用量变化通知 | 刘瑜 | 无独立 D：沿用会话用量读取和 EventBus 的现有设计，增加快照变化通知与无参检查，保留旧事件。 |
| [F_20261215_1040_chat-params](F_20261215_1040_chat-params.md) | F | chat.params 聊天自定义参数特性与实施 | 刘瑜 | 无独立 D：2026-12-15 确认 chat.params 方案，2026-12-21 确认用 ops.request.params() 读取本次请求的最终扩展参数。 |
| [F_20261215_2310_builtin_system_plugins](F_20261215_2310_builtin-system-plugins.md) | F | 内置系统插件交付与普通插件开关迁移 | lizhiyuan | 无独立 D：沿用现有系统插件管理协议，把文件准备和旧工作区迁移集中到应用启动流程。 |
| [F_20261219_1650_webui_plugin_conflicts](F_20261219_1650_webui_plugin_conflicts.md) | F | WebUI 系统插件冲突检测与处理 | lizhiyuan | 无独立 D：沿用系统插件冲突检测设计和 S_02 管理接口，补充 WebUI 独立插件的选版、处理及发布规则。 |

<a id="module-extension-webui"></a>

## extension-webui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_2310_builtin_system_plugins](F_20261215_2310_builtin-system-plugins.md) | F | 内置系统插件交付与普通插件开关迁移 | lizhiyuan | 无独立 D：沿用现有系统插件管理协议，把文件准备和旧工作区迁移集中到应用启动流程。 |
| [F_20261219_1650_webui_plugin_conflicts](F_20261219_1650_webui_plugin_conflicts.md) | F | WebUI 系统插件冲突检测与处理 | lizhiyuan | 无独立 D：沿用系统插件冲突检测设计和 S_02 管理接口，补充 WebUI 独立插件的选版、处理及发布规则。 |

<a id="module-gateway-channel_manager-web"></a>

## gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261031_1139_gateway-session-e2a](F_20261031_1139_gateway-session-e2a.md) | F | Web 会话管理统一经 E2A 交由 Server 执行 | ruiqiang2 | 无独立 D：用户确认的 Gateway 解耦任务 4.1，沿用 develop 个人版现有链路，无独立设计编号。 |

<a id="module-jiuwenmate"></a>

## jiuwenmate

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261107_1732_jiuwenmate-agent-mail](F_20261023_jiuwenmate-agent-mail_agent-mail.md) | F | F_25 JiuwenMate 员工 Agent Mail 本地接入：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-agent-mail-runtime](../designs/archive/D_20261106_1713_jiuwenmate-agent-mail/design.md) |
| [F_20261107_1732_jiuwenmate-budget-port](F_20261013_jiuwenmate-request-dispatch-and-control_budget-port.md) | F | F_06 JiuwenMate 模型预算端口：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-colleague-connections](F_20261026_jiuwenmate-employee-config-and-connections_colleague-connections.md) | F | F_02_02 JiuwenMate 同事配置与连接聚合：实施与决策记录 | Song Haoran | [D-20261106-1713-jiuwenmate-colleague-configuration-and-connections](../designs/archive/D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md) |
| [F_20261107_1732_jiuwenmate-colleague-management](F_20261013_jiuwenmate-employee-config-and-connections_colleague-management.md) | F | F_02 JiuwenMate 同事定义与配置发布：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-colleague-configuration-and-connections](../designs/archive/D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md) |
| [F_20261107_1732_jiuwenmate-commit-port](F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md) | F | F_04 JiuwenMate 事件提交端口：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-core-contract](F_20261013_jiuwenmate-request-dispatch-and-control_core-contract.md) | F | F_01 JiuwenMate 核心契约适配：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-cross-group-search](F_20261017_jiuwenmate-group-collaboration_cross-group-search.md) | F | F_21 JiuwenMate 跨群搜索：实施与决策记录 | yan_zj | [D-20261106-1713-jiuwenmate-group-records-search-and-sharing](../designs/archive/D_20261106_1713_jiuwenmate-group-collaboration/design.md) |
| [F_20261107_1732_jiuwenmate-dingtalk-direct-message](F_20261025_jiuwenmate-im-ingress-delivery_dingtalk-direct-message.md) | F | F_21_02 JiuwenMate 钉钉 JiuwenMate 单聊接入：实施与决策记录 | LasVie | [D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery](../designs/archive/D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md) |
| [F_20261107_1732_jiuwenmate-employee-dingtalk-cli](F_20261029_jiuwenmate-dingtalk-cli-access_employee-dingtalk-cli.md) | F | F_27 JiuwenMate 员工钉钉 DWS CLI 应用身份接入：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-dingtalk-cli-and-user-identity](../designs/archive/D_20261106_1713_jiuwenmate-dingtalk-cli-access/design.md) |
| [F_20261107_1732_jiuwenmate-employee-knowledge](F_20261017_jiuwenmate-workspace-and-knowledge_employee-knowledge.md) | F | F_22 JiuwenMate 员工知识选择：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge](../designs/archive/D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md) |
| [F_20261107_1732_jiuwenmate-employee-permission-profiles](F_20261024_jiuwenmate-permissions-and-approvals_employee-permission-profiles.md) | F | F_26 JiuwenMate 员工权限模式与审批闭环：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-employee-permissions-and-approvals](../designs/archive/D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md) |
| [F_20261107_1732_jiuwenmate-execution-control](F_20261014_jiuwenmate-request-dispatch-and-control_execution-control.md) | F | F_12 JiuwenMate 执行控制服务：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-execution-driver](F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md) | F | F_07 JiuwenMate 同事管理器、Session 排队器与执行驱动：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-feishu-group-fanout](F_20261014_jiuwenmate-im-ingress-delivery_feishu-group-fanout.md) | F | F_08 JiuwenMate 飞书接入与群内分发：实施与决策记录 | yan_zj | [D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery](../designs/archive/D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md) |
| [F_20261107_1732_jiuwenmate-group-public-records](F_20261017_jiuwenmate-group-collaboration_group-public-records.md) | F | F_11 JiuwenMate 群公共记录与搜索：实施与决策记录 | yan_zj | [D-20261106-1713-jiuwenmate-group-records-search-and-sharing](../designs/archive/D_20261106_1713_jiuwenmate-group-collaboration/design.md) |
| [F_20261107_1732_jiuwenmate-group-reply-mode](F_20261021_jiuwenmate-group-collaboration_group-reply-mode.md) | F | F_23 JiuwenMate 员工群聊回复模式：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-group-records-search-and-sharing](../designs/archive/D_20261106_1713_jiuwenmate-group-collaboration/design.md) |
| [F_20261107_1732_jiuwenmate-group-sharing-approval](F_20261028_jiuwenmate-group-collaboration_group-sharing-approval.md) | F | F_21_03 JiuwenMate 跨群分享审批：实施与决策记录 | yan_zj | [D-20261106-1713-jiuwenmate-group-records-search-and-sharing](../designs/archive/D_20261106_1713_jiuwenmate-group-collaboration/design.md) |
| [F_20261107_1732_jiuwenmate-management-query](F_20261016_jiuwenmate-web-workbench_management-query.md) | F | F_16 JiuwenMate 管理查询：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-web-private-conversations](../designs/archive/D_20261106_1713_jiuwenmate-web-workbench/design.md) |
| [F_20261107_1732_jiuwenmate-personal-data-access](F_20261022_jiuwenmate-workspace-and-knowledge_personal-data-access.md) | F | F_24 JiuwenMate JM-24 飞书 Agent 级用户授权与个人日历读取：实施与决策记录 | yan_zj | [D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge](../designs/archive/D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md) |
| [F_20261107_1732_jiuwenmate-recovery](F_20261015_jiuwenmate-request-dispatch-and-control_recovery.md) | F | F_13 JiuwenMate 续做与恢复服务：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-scheduled-requests](F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md) | F | F_19 JiuwenMate 定时任务：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-session-request](F_20261013_jiuwenmate-request-dispatch-and-control_session-request.md) | F | F_03 JiuwenMate 会话定位与请求受理：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-web-and-feishu-result-delivery](F_20261015_jiuwenmate-im-ingress-delivery_web-and-feishu-result-delivery.md) | F | F_09 JiuwenMate Web 与飞书结果投递：实施与决策记录 | yan_zj | [D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery](../designs/archive/D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md) |
| [F_20261107_1732_jiuwenmate-web-colleague-management](F_20261014_jiuwenmate-employee-config-and-connections_web-colleague-management.md) | F | F_10 JiuwenMate Web 同事管理接入：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-colleague-configuration-and-connections](../designs/archive/D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md) |
| [F_20261107_1732_jiuwenmate-web-private-chat](F_20261014_jiuwenmate-web-workbench_web-private-chat.md) | F | F_10_02 JiuwenMate Web 私聊、历史与状态接入：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-web-private-conversations](../designs/archive/D_20261106_1713_jiuwenmate-web-workbench/design.md) |
| [F_20261107_1732_jiuwenmate-window-backend](F_20261013_jiuwenmate-request-dispatch-and-control_window-backend.md) | F | F_05 JiuwenMate 窗口持久化后端：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](../designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) |
| [F_20261107_1732_jiuwenmate-workspace-read](F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md) | F | F_14 JiuwenMate 同事办公目录读写访问：实施与决策记录 | cycong_1 | [D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge](../designs/archive/D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md) |

<a id="module-jiuwenswarm"></a>

## jiuwenswarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261030_2018_teammate-swarmflow-adaptation](F_20261030_2018_teammate-swarmflow-adaptation.md) | F | 集群模式teammate支持swarmflow工具（jiuwenswarm 侧适配） | @xiajing | 无独立 D：本仓侧为 teammate 接入 swarmflow 的适配与硬化，无独立设计文档。 |
| [F_20261120_1534_session-default-equipment](F_20261120_1534_session-default-equipment.md) | F | 全局默认装备（SDD-0030）：新会话自动挂载默认 MCP | @StoneChan_ | [SDD-0030](../designs/proposals/D_20261120_session-default-equipment/design.md) |
| [F_20261127_1419_enterprise-swarmflow-policy](F_20261127_1419_enterprise-swarmflow-policy.md) | F | 企业Swarmflow策略接入（expert_package_template.swarmflow） | @taoliankuan123 | 无独立 D：企业最小接入设计方案（外部文档 §4.2），仓内无独立设计文档；本文档为仓内行为契约的唯一维护位置。 |

<a id="module-jiuwenswarm-agents-harness"></a>

## jiuwenswarm/agents/harness

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261117_2300_conflict-free-tool-registry](F_20261117_2300_conflict-free-tool-registry.md) | F | 内置工具声明式自发现注册表与文档索引无冲突合并机制 | zhuxiangju | 无独立 D：架构级消除多分支并行开发工具与文档时的中心注册表及索引冲突热点。 |
| [F_20261124_1130_prompt-source-consolidation](F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| [F_20261201_1200_todo-write-consumer-migration](F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261204_1150_tool-call-timeout](F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |

<a id="module-jiuwenswarm-agents-harness-code"></a>

## jiuwenswarm/agents/harness/code

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-common"></a>

## jiuwenswarm/agents/harness/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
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
| [F_20261207_1816_im-tui-document-memory](F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |

<a id="module-jiuwenswarm-agents-harness-common-prompt"></a>

## jiuwenswarm/agents/harness/common/prompt

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [F_20261210_1050_deferred_tool_catalog_prefix](F_20261210_1050_deferred-tool-catalog-prefix.md) | F | 默认渐进式工具目录前置与短描述 | yanzhijun | 无独立 D：用户明确指定仅调整默认延迟工具的首份逐项目录，未独立建 D。 |
| [F_20261210_1702_request-time-runtime-attachment](F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-common-rails"></a>

## jiuwenswarm/agents/harness/common/rails

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F_20261027_2015_bilingual-progressive-tool-discovery](F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261130_1419_ag-ui-host-execution](F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261210_1702_request-time-runtime-attachment](F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-jiuwenswarm-agents-harness-common-rails-interrupt"></a>

## jiuwenswarm/agents/harness/common/rails/interrupt

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0808_swarm-shield-cutover](F_20261204_0808_swarm-shield-cutover.md) | F | JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾） | GYHHelloworld | 无独立 D：方案与取舍见桌面任务规划《shield整合-任务规划.md》v2 及 P1-shield整合设计.md（跨仓设计， 本仓未建 D 记录）；本 F 记录 swarm 侧实际实施、决策与验证。 |

<a id="module-jiuwenswarm-agents-harness-common-rails-permissions"></a>

## jiuwenswarm/agents/harness/common/rails/permissions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0808_swarm-shield-cutover](F_20261204_0808_swarm-shield-cutover.md) | F | JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾） | GYHHelloworld | 无独立 D：方案与取舍见桌面任务规划《shield整合-任务规划.md》v2 及 P1-shield整合设计.md（跨仓设计， 本仓未建 D 记录）；本 F 记录 swarm 侧实际实施、决策与验证。 |
| [F_20261207_1125_always-on-tool-permissions](F_20261207_1125_always-on-tool-permissions.md) | F | 接入工具权限常驻组件 | NickFuryXXX | 无独立 D：沿用 OfficeAce 的常驻组件配置，并将相同组件选择语义接入本地 DLL 运行时。 |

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
| [F_20261027_2015_bilingual-progressive-tool-discovery](F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261116_0500_office-document-reader-tools](F_20261116_0500_office-document-reader-tools.md) | F | 补齐结构化办公文档只读工具 (read_docx 与 read_spreadsheet) | zhuxiangju | 无独立 D：补齐办公文档 Word 与 Excel/CSV 结构化只读能力的工程落地。 |
| [F_20261116_2130_safe-archive-tools](F_20261116_2130_safe-archive-tools.md) | F | 补齐安全归档与压缩包工具集 (inspect_archive 与 extract_archive) | zhuxiangju | 无独立 D：安全高效的压缩包预览与解压工具落地，严密防范路径穿越。 |
| [F_20261116_2200_pptx-reading-tool](F_20261116_2200_pptx-reading-tool.md) | F | read_pptx PowerPoint Presentation Reading Tool | zhuxiangju | 无独立 D：Atomic tool addition for PowerPoint presentation ingestion |

<a id="module-jiuwenswarm-agents-harness-design"></a>

## jiuwenswarm/agents/harness/design

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1537_design-dead-code-cleanup](F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-minimal"></a>

## jiuwenswarm/agents/harness/minimal

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_01_minimal-mode](F_minimal_minimal-mode.md) | F | 独立 minimal 后端模式 | MengHan18 | 无独立 D：依据跨仓 docs_design/F-极简模式开发/02_方案/01_JiuwenSwarm极简模式方案.md v2，未另分配仓内 D 编号。 |
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-ptc"></a>

## jiuwenswarm/agents/harness/ptc

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [F_20261218_1559_ptc-helper-streaming](F_20261218_1559_ptc-helper-streaming.md) | F | PTC helpers 按完成顺序流式产出 | yangzequ | D-20261217-1531-ptc-mode-design（非本仓或待定位） |

<a id="module-jiuwenswarm-agents-harness-team"></a>

## jiuwenswarm/agents/harness/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-goal-config_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D_20261111_1722_team-goal-config/design.md) |
| [F_20261116_1710_web-session-mode-switch](F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261123_1801_team-worker-automatic-recovery](F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261205_1755_session-leader-harness](F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |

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
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D_20261120_1701_swarmchat-auto-reply/design.md) |

<a id="module-jiuwenswarm-channels-desktop"></a>

## jiuwenswarm/channels/desktop

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |

<a id="module-jiuwenswarm-channels-desktop-electron"></a>

## jiuwenswarm/channels/desktop/electron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1106_app-market-containers-and-editing](F_20261103_1106_app-market-containers-and-editing.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261126_1110_presentation-team-companion](F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |

<a id="module-jiuwenswarm-channels-process_cli"></a>

## jiuwenswarm/channels/process_cli

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0808_swarm-shield-cutover](F_20261204_0808_swarm-shield-cutover.md) | F | JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾） | GYHHelloworld | 无独立 D：方案与取舍见桌面任务规划《shield整合-任务规划.md》v2 及 P1-shield整合设计.md（跨仓设计， 本仓未建 D 记录）；本 F 记录 swarm 侧实际实施、决策与验证。 |
| [F_20261207_1816_im-tui-document-memory](F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |

<a id="module-jiuwenswarm-channels-tui"></a>

## jiuwenswarm/channels/tui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1816_im-tui-document-memory](F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |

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
| [F_20261130_1549_tool-undo-drawer](F_20261130_1549_tool-undo-drawer.md) | F | 工具撤销清单的摘要与命令详情 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [F_20261201_1515_enterprise-link-mtls](F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |
| [F_20261205_1817_user-backend-passthrough](F_20261205_1817_user-backend-passthrough.md) | F | 企业版 user-backend 的数据路径改为原样转发 | yechenzhen | 无独立 D：依据跨仓设计实施，设计在 agent-gateway 仓库 D-20261205-1646-enterprise-user-plane-auth（.agents/agent-docs/designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md）及其二期实现计划 G2 到 G6、W1，本仓不另建设计。 |

<a id="module-jiuwenswarm-channels-web-frontend"></a>

## jiuwenswarm/channels/web/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261029_1757_mcp-app-agent-stack-refresh](F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| [F_20261103_1106_app-market-containers-and-editing](F_20261103_1106_app-market-containers-and-editing.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261103_1149_builtin-skill-catalog](F_20261103_1149_builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261116_1710_web-session-mode-switch](F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261117_1730_diff-files-tool](F_20261117_1730_diff-files-tool.md) | F | 新增跨平台文件与文本结构化差异对比工具 (diff_files) | zhuxiangju | 无独立 D：新增基于标准库 difflib 的跨平台文件与文本差异比对工具 diff_files，无独立前置设计文档。 |
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261119_1039_app-hub](F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261121_0906_swarmchat-auto-reply](F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D_20261120_1701_swarmchat-auto-reply/design.md) |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261126_1110_presentation-team-companion](F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |
| [F_20261129_2306_host-plugin-panel-auto-open](F_20261129_2306_host-plugin-panel-auto-open.md) | F | 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起 | kusanagima | 无独立 D：对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。 |
| [F_20261201_1200_todo-write-consumer-migration](F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261202_1429_private-web-reasoning-and-tool-activity](F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |
| [F_20261202_1750_session-state-diagnostics](F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261203_1441_federation-session-expiry](F_20261203_1441_federation-session-expiry.md) | F | 企业用户登录授权到期与静默续期 | u010240195 | 无独立 D：需求方直接确认了续期默认值、退出条件和登录页提示的交互。 |
| [F_20261204_1022_session-hitt-toggle](F_20261204_1022_session-hitt-toggle.md) | F | 会话级人类成员（HITT）开关 | alan_cheng | 无独立 D：照搬会话级调度模式 / 启动即建队开关的既有链路，只多一个布尔字段，无独立设计文档。 |
| [F_20261204_1044_my-skills-batch-uninstall](F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](../designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](../designs/active/D_20261204_1537_skills-list-page/design.md) |
| [F_20261205_1755_session-leader-harness](F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [F_20261207_0143_external-cli-history-and-hint-fixes](F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| [F_20261207_1220_webui-package-local-storage](F_20261207_1220_webui-package-local-storage.md) | F | 页内插件本地存储与设置项挂载 | xiaoyao42 | 无独立 D：延续 0.2.10 拆分方案 A9 和已有设置槽位规约，按 07 分块评审确认的职责实施。 |
| [F_20261207_1601_session_state_demolition](F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| [F_20261208_2115_web-background-notification](F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |
| [F_20261209_1122_mcp-api-v2](F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| [F_20261209_1122_plugin-package-api-v2](F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| [F_20261210_1701_web-project-workspace-snapshot](F_20261210_1701_web-project-workspace-snapshot.md) | F | Web 项目多目录与聊天目录快照 | zhongxiaotian | D-20261208-1508-multi-root-workspace（非本仓或待定位） |
| [F_20261215_1715_mcp-user-only](F_20261215_1715_mcp-user-only.md) | F | 企业 MCP 保留用户鉴权并移除 Agent 令牌 | u010240195 | 无独立 D：按已确认的分步回退要求执行，保留 MCP 用户令牌，未单独立项设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-applicationPlugins"></a>

## jiuwenswarm/channels/web/frontend/src/applicationPlugins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1130_duplex-error-coverage](F_20261204_1130_duplex-error-coverage.md) | F | 补齐全双工错误展示入口与诊断详情 | yzdnh123 | 无独立 D：根据本次会话确认的分域状态诊断、普通用户原因说明和默认展开技术详情要求完善。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-designer"></a>

## jiuwenswarm/channels/web/frontend/src/features/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1537_design-dead-code-cleanup](F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261110_2026_affinity-settings](F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-goal-config_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D_20261111_1722_team-goal-config/design.md) |
| [F_20261202_2305_vllm-omni-duplex-protocol](F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](../designs/proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-trajectory"></a>

## jiuwenswarm/channels/web/frontend/src/features/trajectory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261112_1120_goal-assessment-view](F_20261112_1120_goal-assessment-view.md) | F | Goal 评估轨迹独立展示与回放隔离 | alan_cheng | agent-core:D-20261112-1120-goal-assessment-isolation（非本仓或待定位） |

<a id="module-jiuwenswarm-common"></a>

## jiuwenswarm/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1149_builtin-skill-catalog](F_20261103_1149_builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261110_2026_affinity-settings](F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-goal-config_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D_20261111_1722_team-goal-config/design.md) |
| [F_20261116_1710_web-session-mode-switch](F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261124_1130_prompt-source-consolidation](F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [F_20261202_2305_vllm-omni-duplex-protocol](F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](../designs/proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) |
| [F_20261203_1735_macos-hopper-manual-configuration](F_20261203_1735_macos-hopper-manual-configuration.md) | F | macOS Hopper 改为手动下载与配置 | xiaotian077 | 无独立 D：这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。 |
| [F_20261204_1044_my-skills-batch-uninstall](F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](../designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) |
| [F_20261204_1150_tool-call-timeout](F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| [F_20261204_1551_skills-list-page](F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](../designs/active/D_20261204_1537_skills-list-page/design.md) |
| [F_20261204_1654_mcp-server-tls](F_20261204_1654_mcp-server-tls.md) | F | AgentServer 的 MCP 服务端证书配置 | hemxzp | 无独立 D：按公仓 issue 7795 确认的范围直接实施。 |
| [F_20261205_0004_session-model-mode](F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261205_1755_session-leader-harness](F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [F_20261207_0143_external-cli-history-and-hint-fixes](F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| [F_20261209_1900_browser-query-deadlines](F_20261209_1900_browser-query-deadlines.md) | F | 通过用户配置调整浏览器整任务时限 | ShowHsiang | 无独立 D：两仓按已确认方案直接实施，无独立设计文档。 |
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261212_1940_permission-policy-core-builtin-data](F_20261212_1940_permission-policy-core-builtin-data.md) | F | 控制面改读 core 新内置数据模块 | GYHHelloworld | 无独立 D：无独立 D：延续 F_20261204_0808_swarm-shield-cutover 的控制面只读保护语义，仅随 core 侧模块迁移改 import 目标。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |
| [F_20261215_1715_mcp-user-only](F_20261215_1715_mcp-user-only.md) | F | 企业 MCP 保留用户鉴权并移除 Agent 令牌 | u010240195 | 无独立 D：按已确认的分步回退要求执行，保留 MCP 用户令牌，未单独立项设计。 |

<a id="module-jiuwenswarm-common-config_panel"></a>

## jiuwenswarm/common/config_panel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-goal-config_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D_20261111_1722_team-goal-config/design.md) |
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [F_20261207_0143_external-cli-history-and-hint-fixes](F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |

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
| [F_20261209_1122_mcp-api-v2](F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| [F_20261209_1122_plugin-package-api-v2](F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| [F_20261209_1537_design-dead-code-cleanup](F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |

<a id="module-jiuwenswarm-enterprise"></a>

## jiuwenswarm/enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261126_0957_enterprise-execution-guard](F_20261126_0957_enterprise-execution-guard.md) | F | 企业级执行护栏改为独立模板槽位 | hanjiahui | 无独立 D：2026-11-25 已确认的企业执行护栏配置方案。本仓没有对应 D 编号。 |
| [F_20261130_enterprise-advanced-config](F_20261130_enterprise-advanced-config.md) | F | 企业级高级配置改为独立模板槽位（四开关） | hanjiahui | 无独立 D：2026-11 企业高级配置模板方案（Manager/Gateway/本仓三仓）；本仓无对应 D 编号。工作区设计说明见仓库外「高级配置企业配置设计」。 |

<a id="module-jiuwenswarm-enterprise-config"></a>

## jiuwenswarm/enterprise/config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_1715_mcp-user-only](F_20261215_1715_mcp-user-only.md) | F | 企业 MCP 保留用户鉴权并移除 Agent 令牌 | u010240195 | 无独立 D：按已确认的分步回退要求执行，保留 MCP 用户令牌，未单独立项设计。 |

<a id="module-jiuwenswarm-enterprise-team"></a>

## jiuwenswarm/enterprise/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |

<a id="module-jiuwenswarm-extensions-app_market"></a>

## jiuwenswarm/extensions/app_market

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1106_app-market-containers-and-editing](F_20261103_1106_app-market-containers-and-editing.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261103_1501_app-role-session](F_20261103_1501_app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D_20261103_1444_app-role-session/design.md) |
| [F_20261116_2021_local-req-method](F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |
| [F_20261119_1039_app-hub](F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |

<a id="module-jiuwenswarm-extensions-runtime_management_extension"></a>

## jiuwenswarm/extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1044_my-skills-batch-uninstall](F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](../designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](../designs/active/D_20261204_1537_skills-list-page/design.md) |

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
| [F_20261202_2305_vllm-omni-duplex-protocol](F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](../designs/proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) |

<a id="module-jiuwenswarm-extensions-video_duplex-frontend"></a>

## jiuwenswarm/extensions/video_duplex/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1130_duplex-error-coverage](F_20261204_1130_duplex-error-coverage.md) | F | 补齐全双工错误展示入口与诊断详情 | yzdnh123 | 无独立 D：根据本次会话确认的分域状态诊断、普通用户原因说明和默认展开技术详情要求完善。 |

<a id="module-jiuwenswarm-extensions_v2"></a>

## jiuwenswarm/extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261207_1220_webui-package-local-storage](F_20261207_1220_webui-package-local-storage.md) | F | 页内插件本地存储与设置项挂载 | xiaoyao42 | 无独立 D：延续 0.2.10 拆分方案 A9 和已有设置槽位规约，按 07 分块评审确认的职责实施。 |
| [F_20261207_1540_session-state](F_20261207_1540_session-state.md) | F | session.state / ops.session.state 会话运行状态只读查询 | 刘瑜 | 无独立 D：用户已确认本地《会话状态查询方案.html》的 01、04、05、06、08 节并要求开发；没有独立 D 标识，不补造历史设计编号。 |
| [F_20261208_1630_session-tag](F_20261208_1630_session-tag.md) | F | session.tag / ops.session.tag 当前会话标签写入与重命名 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的本地 HTML 方案实施；无独立编号 D 文档。添加、删除及用户后续追加的原子重命名共用一个带 action 的 Ops/Event，列表查询与筛选排除。 |
| [F_20261208_1630_session-tags](F_20261208_1630_session-tags.md) | F | session.tags / ops.session.tags 当前会话标签查询 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的会话标签 HTML 方案实施；无独立编号 D 文档。范围为当前会话标签读取、添加、删除及用户追加的原子重命名。 |
| [F_20261214_1744_session-metadata](F_20261214_1744_session-metadata.md) | F | session.metadata 事件与会话属性查询 Ops | 刘瑜 | 无独立 D：沿用会话查询链和已有关联记录，公开当前会话的基础属性与宿主版本。 |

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

<a id="module-jiuwenswarm-office"></a>

## jiuwenswarm/office

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261208_1650_server-memory-equivalent-changes](F_20261208_1650_server-memory-optimization_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](../designs/proposals/D_20261208_1641_server-memory-optimization/design.md) |

<a id="module-jiuwenswarm-resources"></a>

## jiuwenswarm/resources

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261207_1110_windows-dll-soft-delete](F_20261207_1110_windows-dll-soft-delete.md) | F | Windows DLL Guard 软删除接入 | NickFuryXXX | 无独立 D：沿用已核实的 OfficeAce 配置与小艺 Work 的子进程归档传递方式。 |
| [F_20261209_1900_browser-query-deadlines](F_20261209_1900_browser-query-deadlines.md) | F | 通过用户配置调整浏览器整任务时限 | ShowHsiang | 无独立 D：两仓按已确认方案直接实施，无独立设计文档。 |

<a id="module-jiuwenswarm-resources-agent-workspace-plugins-agent_groups-designer"></a>

## jiuwenswarm/resources/agent/workspace/plugins/agent_groups/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1150_tool-call-timeout](F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills"></a>

## jiuwenswarm/resources/agent/workspace/skills

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1149_builtin-skill-catalog](F_20261103_1149_builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1501_app-role-session](F_20261103_1501_app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D_20261103_1444_app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |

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
| [F_20261103_1501_app-role-session](F_20261103_1501_app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D_20261103_1444_app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| [F_20261116_1710_web-session-mode-switch](F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261123_1526_bundled-agent-memory](F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261123_1801_team-worker-automatic-recovery](F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261130_1419_ag-ui-host-execution](F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [F_20261204_0808_swarm-shield-cutover](F_20261204_0808_swarm-shield-cutover.md) | F | JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾） | GYHHelloworld | 无独立 D：方案与取舍见桌面任务规划《shield整合-任务规划.md》v2 及 P1-shield整合设计.md（跨仓设计， 本仓未建 D 记录）；本 F 记录 swarm 侧实际实施、决策与验证。 |
| [F_20261205_0004_session-model-mode](F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261207_1816_im-tui-document-memory](F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [F_20261208_1655_revert-session-purge](F_20261208_1655_revert-session-purge.md) | F | 永久删除聊天时清理撤销快照 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [F_20261210_1701_web-project-workspace-snapshot](F_20261210_1701_web-project-workspace-snapshot.md) | F | Web 项目多目录与聊天目录快照 | zhongxiaotian | D-20261208-1508-multi-root-workspace（非本仓或待定位） |
| [F_20261211_0901_session-runtime-prewarm](F_20261211_0901_session-runtime-prewarm.md) | F | Work、Code、Normal 新会话实例预热 | kdgmpw | 无独立 D：依据用户确认的完整实例预热池方向实施。 |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261213_1214_first-turn-read-dedup](F_20261213_1214_first-turn-read-dedup.md) | F | 首轮会话读取、共享工具注册与项目记忆 Git 查询去重 | kdgmpw | 无独立 D：沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-jiuwenswarm-runtime-session"></a>

## jiuwenswarm/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1601_session_state_demolition](F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| [F_20261208_2115_web-background-notification](F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |

<a id="module-jiuwenswarm-runtime-tool_calls"></a>

## jiuwenswarm/runtime/tool_calls

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_2305_vllm-omni-duplex-protocol](F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](../designs/proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) |

<a id="module-jiuwenswarm-server"></a>

## jiuwenswarm/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| [F_20261116_1710_web-session-mode-switch](F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261119_1624_beta3-extensions-develop-port](F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261201_1515_enterprise-link-mtls](F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |
| [F_20261204_1044_my-skills-batch-uninstall](F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](../designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](../designs/active/D_20261204_1537_skills-list-page/design.md) |
| [F_20261208_1650_server-memory-equivalent-changes](F_20261208_1650_server-memory-optimization_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](../designs/proposals/D_20261208_1641_server-memory-optimization/design.md) |
| [F_20261209_1122_mcp-api-v2](F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| [F_20261209_1122_plugin-package-api-v2](F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-jiuwenswarm-server-control"></a>

## jiuwenswarm/server/control

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-goal-config_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D_20261111_1722_team-goal-config/design.md) |

<a id="module-jiuwenswarm-server-front"></a>

## jiuwenswarm/server/front

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1750_session-state-diagnostics](F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261207_1601_session_state_demolition](F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |

<a id="module-jiuwenswarm-server-jiuwenmate"></a>

## jiuwenswarm/server/jiuwenmate

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D_20261120_1701_swarmchat-auto-reply/design.md) |
| [F_20261202_1429_private-web-reasoning-and-tool-activity](F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |
| [F_20261204_0808_swarm-shield-cutover](F_20261204_0808_swarm-shield-cutover.md) | F | JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾） | GYHHelloworld | 无独立 D：方案与取舍见桌面任务规划《shield整合-任务规划.md》v2 及 P1-shield整合设计.md（跨仓设计， 本仓未建 D 记录）；本 F 记录 swarm 侧实际实施、决策与验证。 |

<a id="module-jiuwenswarm-server-management"></a>

## jiuwenswarm/server/management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261123_1801_team-worker-automatic-recovery](F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |

<a id="module-jiuwenswarm-server-runtime"></a>

## jiuwenswarm/server/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1752_colleague-swarmchat](F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D_20261120_1701_swarmchat-auto-reply/design.md) |
| [F_20261123_1801_team-worker-automatic-recovery](F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261125_1245_memory-portal-team-migration](F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261130_1549_tool-undo-drawer](F_20261130_1549_tool-undo-drawer.md) | F | 工具撤销清单的摘要与命令详情 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [F_20261204_1150_tool-call-timeout](F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| [F_20261207_1110_windows-dll-soft-delete](F_20261207_1110_windows-dll-soft-delete.md) | F | Windows DLL Guard 软删除接入 | NickFuryXXX | 无独立 D：沿用已核实的 OfficeAce 配置与小艺 Work 的子进程归档传递方式。 |
| [F_20261207_1125_always-on-tool-permissions](F_20261207_1125_always-on-tool-permissions.md) | F | 接入工具权限常驻组件 | NickFuryXXX | 无独立 D：沿用 OfficeAce 的常驻组件配置，并将相同组件选择语义接入本地 DLL 运行时。 |
| [F_20261208_1655_revert-session-purge](F_20261208_1655_revert-session-purge.md) | F | 永久删除聊天时清理撤销快照 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [F_20261209_1122_plugin-package-api-v2](F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| [F_20261211_0901_session-runtime-prewarm](F_20261211_0901_session-runtime-prewarm.md) | F | Work、Code、Normal 新会话实例预热 | kdgmpw | 无独立 D：依据用户确认的完整实例预热池方向实施。 |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |
| [F_20261215_1715_mcp-user-only](F_20261215_1715_mcp-user-only.md) | F | 企业 MCP 保留用户鉴权并移除 Agent 令牌 | u010240195 | 无独立 D：按已确认的分步回退要求执行，保留 MCP 用户令牌，未单独立项设计。 |

<a id="module-jiuwenswarm-server-runtime-agent_adapter"></a>

## jiuwenswarm/server/runtime/agent_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F-20261118-1150-team-document-memory](F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_01_minimal-mode](F_minimal_minimal-mode.md) | F | 独立 minimal 后端模式 | MengHan18 | 无独立 D：依据跨仓 docs_design/F-极简模式开发/02_方案/01_JiuwenSwarm极简模式方案.md v2，未另分配仓内 D 编号。 |
| [F_20261027_1843_ttse-plugin-rail](F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [F_20261027_2015_bilingual-progressive-tool-discovery](F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261029_1757_mcp-app-agent-stack-refresh](F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261103_1149_builtin-skill-catalog](F_20261103_1149_builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [F_20261103_1501_app-role-session](F_20261103_1501_app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D_20261103_1444_app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261111_1755_team-leader-goal](F_20261111_1755_team-goal-config_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](../designs/active/D_20261111_1722_team-goal-config/design.md) |
| [F_20261123_1526_bundled-agent-memory](F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261130_1419_ag-ui-host-execution](F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261201_1200_todo-write-consumer-migration](F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261202_1533_managed-chat-chrome](F_20261202_1533_managed-chat-chrome.md) | F | 外部 Chrome 按单 Agent 会话并行 | ShowHsiang | 无独立 D：用户明确选择每个会话独立进程和登录态，复用已有 SDK 实例机制，无独立设计文档。 |
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [F_20261204_0808_swarm-shield-cutover](F_20261204_0808_swarm-shield-cutover.md) | F | JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾） | GYHHelloworld | 无独立 D：方案与取舍见桌面任务规划《shield整合-任务规划.md》v2 及 P1-shield整合设计.md（跨仓设计， 本仓未建 D 记录）；本 F 记录 swarm 侧实际实施、决策与验证。 |
| [F_20261204_1022_session-hitt-toggle](F_20261204_1022_session-hitt-toggle.md) | F | 会话级人类成员（HITT）开关 | alan_cheng | 无独立 D：照搬会话级调度模式 / 启动即建队开关的既有链路，只多一个布尔字段，无独立设计文档。 |
| [F_20261205_1142_openjiuwen-security-jiuwenbox](F_20261205_1142_openjiuwen-security-jiuwenbox.md) | F | Swarm 本机 JiuwenBox 切换至 openjiuwen-security | NickFuryXXX | 无独立 D：本次按已确认的本地启动和调用范围迁移，沿用 sandbox 配置契约。 |
| [F_20261205_1755_session-leader-harness](F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [F_20261207_1540_session-state](F_20261207_1540_session-state.md) | F | session.state / ops.session.state 会话运行状态只读查询 | 刘瑜 | 无独立 D：用户已确认本地《会话状态查询方案.html》的 01、04、05、06、08 节并要求开发；没有独立 D 标识，不补造历史设计编号。 |
| [F_20261208_2115_web-background-notification](F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |
| [F_20261209_1122_plugin-package-api-v2](F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| [F_20261209_1537_design-dead-code-cleanup](F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |
| [F_20261210_1050_deferred_tool_catalog_prefix](F_20261210_1050_deferred-tool-catalog-prefix.md) | F | 默认渐进式工具目录前置与短描述 | yanzhijun | 无独立 D：用户明确指定仅调整默认延迟工具的首份逐项目录，未独立建 D。 |
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |
| [F_20261210_1702_request-time-runtime-attachment](F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |
| [F_20261213_1214_first-turn-read-dedup](F_20261213_1214_first-turn-read-dedup.md) | F | 首轮会话读取、共享工具注册与项目记忆 Git 查询去重 | kdgmpw | 无独立 D：沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-jiuwenswarm-server-runtime-design"></a>

## jiuwenswarm/server/runtime/design

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1537_design-dead-code-cleanup](F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |

<a id="module-jiuwenswarm-server-runtime-designer"></a>

## jiuwenswarm/server/runtime/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1537_design-dead-code-cleanup](F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |

<a id="module-jiuwenswarm-server-runtime-gateway_adapter"></a>

## jiuwenswarm/server/runtime/gateway_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1816_im-tui-document-memory](F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |

<a id="module-jiuwenswarm-server-runtime-marketplace"></a>

## jiuwenswarm/server/runtime/marketplace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1039_app-hub](F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261124_1556_app-market-ai-roles](F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |

<a id="module-jiuwenswarm-server-runtime-mcp"></a>

## jiuwenswarm/server/runtime/mcp

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1122_mcp-api-v2](F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |

<a id="module-jiuwenswarm-server-runtime-session"></a>

## jiuwenswarm/server/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1501_app-role-session](F_20261103_1501_app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](../designs/active/D_20261103_1444_app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](../designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| [F_20261130_1419_ag-ui-host-execution](F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [F_20261202_1750_session-state-diagnostics](F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261205_0004_session-model-mode](F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261207_1540_session-state](F_20261207_1540_session-state.md) | F | session.state / ops.session.state 会话运行状态只读查询 | 刘瑜 | 无独立 D：用户已确认本地《会话状态查询方案.html》的 01、04、05、06、08 节并要求开发；没有独立 D 标识，不补造历史设计编号。 |
| [F_20261208_1630_session-tag](F_20261208_1630_session-tag.md) | F | session.tag / ops.session.tag 当前会话标签写入与重命名 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的本地 HTML 方案实施；无独立编号 D 文档。添加、删除及用户后续追加的原子重命名共用一个带 action 的 Ops/Event，列表查询与筛选排除。 |
| [F_20261208_1630_session-tags](F_20261208_1630_session-tags.md) | F | session.tags / ops.session.tags 当前会话标签查询 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的会话标签 HTML 方案实施；无独立编号 D 文档。范围为当前会话标签读取、添加、删除及用户追加的原子重命名。 |
| [F_20261208_1650_server-memory-equivalent-changes](F_20261208_1650_server-memory-optimization_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](../designs/proposals/D_20261208_1641_server-memory-optimization/design.md) |
| [F_20261209_0920_committed-history-memory](F_20261209_0920_server-memory-optimization_committed-history-memory.md) | F | 已提交会话历史的读取峰值优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](../designs/proposals/D_20261208_1641_server-memory-optimization/design.md) |
| [F_20261210_1135_eval-mode-assembly-trim](F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |
| [F_20261210_1701_web-project-workspace-snapshot](F_20261210_1701_web-project-workspace-snapshot.md) | F | Web 项目多目录与聊天目录快照 | zhongxiaotian | D-20261208-1508-multi-root-workspace（非本仓或待定位） |
| [F_20261213_1214_first-turn-read-dedup](F_20261213_1214_first-turn-read-dedup.md) | F | 首轮会话读取、共享工具注册与项目记忆 Git 查询去重 | kdgmpw | 无独立 D：沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。 |
| [F_20261214_1744_session-metadata](F_20261214_1744_session-metadata.md) | F | session.metadata 事件与会话属性查询 Ops | 刘瑜 | 无独立 D：沿用会话查询链和已有关联记录，公开当前会话的基础属性与宿主版本。 |
| [F_20261214_2023_normal-evaluation](F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |

<a id="module-jiuwenswarm-server-runtime-skill"></a>

## jiuwenswarm/server/runtime/skill

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1149_builtin-skill-catalog](F_20261103_1149_builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [F_20261204_1044_my-skills-batch-uninstall](F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](../designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](../designs/active/D_20261204_1537_skills-list-page/design.md) |

<a id="module-jiuwenswarm-server-sandbox"></a>

## jiuwenswarm/server/sandbox

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261205_1142_openjiuwen-security-jiuwenbox](F_20261205_1142_openjiuwen-security-jiuwenbox.md) | F | Swarm 本机 JiuwenBox 切换至 openjiuwen-security | NickFuryXXX | 无独立 D：本次按已确认的本地启动和调用范围迁移，沿用 sandbox 配置契约。 |

<a id="module-jiuwenswarm-server-supervisor"></a>

## jiuwenswarm/server/supervisor

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261123_1801_team-worker-automatic-recovery](F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261202_1750_session-state-diagnostics](F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261207_1601_session_state_demolition](F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |

<a id="module-jiuwenswarm-server-worker"></a>

## jiuwenswarm/server/worker

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261123_1801_team-worker-automatic-recovery](F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261202_1750_session-state-diagnostics](F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261205_1142_openjiuwen-security-jiuwenbox](F_20261205_1142_openjiuwen-security-jiuwenbox.md) | F | Swarm 本机 JiuwenBox 切换至 openjiuwen-security | NickFuryXXX | 无独立 D：本次按已确认的本地启动和调用范围迁移，沿用 sandbox 配置契约。 |
| [F_20261207_1601_session_state_demolition](F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| [F_20261208_2115_web-background-notification](F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |
| [F_20261211_0901_session-runtime-prewarm](F_20261211_0901_session-runtime-prewarm.md) | F | Work、Code、Normal 新会话实例预热 | kdgmpw | 无独立 D：依据用户确认的完整实例预热池方向实施。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-mcpApps"></a>

## mcpApps

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261211_1650_generic-host-oauth](F_20261211_1650_generic-host-oauth.md) | F | 声明式远程 MCP OAuth 与令牌生命周期 | DuHu | 无独立 D：维护者要求以原生 OAuth 为基础补齐通用能力；契约在 specs/mcpApps/host-oauth-lifecycle.md。 |

<a id="module-packages-ptc-v8-native"></a>

## packages/ptc-v8-native

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [F_20261218_1559_ptc-helper-streaming](F_20261218_1559_ptc-helper-streaming.md) | F | PTC helpers 按完成顺序流式产出 | yangzequ | D-20261217-1531-ptc-mode-design（非本仓或待定位） |

<a id="module-scripts"></a>

## scripts

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1528_unified-observability-config](F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261120_1707_multica_acp](F_20261120_1707_multica-acp-code_multica-acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | [D-20261211-1305-multica-acp-code](../designs/proposals/D_20261211_1305_multica-acp-code/design.md) |
| [F_20261212_1411_first-turn-performance](F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| [F_20261213_1744_first-turn-attribution](F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |

<a id="module-session-management"></a>

## session-management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261216_0853_first-turn-ipc-evaluation](F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |
| [F_20261217_1148_project-session-index](F_20261217_1148_project-session-index.md) | F | 项目会话索引首次构建与查询回退 | kdgmpw | [D-20261217-1148-project-session-index](../designs/active/D_20261217_1148_project-session-index/design.md) |

<a id="module-tenant-management"></a>

## tenant-management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_2023_enterprise-http-memory](F_20261215_2023_enterprise-http-memory.md) | F | 企业版单人会话接入集群 HTTP 记忆服务 | xy3pe | 无独立 D：按已明确的业务集群单实例和跨会话要求直接适配已有插件，未单独立项设计。 |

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

<a id="module-web-ui"></a>

## web-ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261217_1148_project-session-index](F_20261217_1148_project-session-index.md) | F | 项目会话索引首次构建与查询回退 | kdgmpw | [D-20261217-1148-project-session-index](../designs/active/D_20261217_1148_project-session-index/design.md) |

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

<a id="module-unclassified"></a>

## 未分类

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261023_extensions-v2_backend-management-requests](F_20261023_extensions-v2_backend-management-requests.md) | F | 后端包管理请求接入 | 待确认 | 待核实 |
| [F_20261023_extensions-v2_management-failure-recovery](F_20261023_extensions-v2_management-failure-recovery.md) | F | 失败回滚与结果未知核对 | 待确认 | 待核实 |
| [F_20261023_extensions-v2_management-serialization](F_20261023_extensions-v2_management-serialization.md) | F | 管理操作并发控制 | 待确认 | 待核实 |
| [F_20261023_extensions-v2_management-shutdown](F_20261023_extensions-v2_management-shutdown.md) | F | 停机撤销与上下文释放 | 待确认 | 待核实 |
| [F_20261026_extensions-v2_session-cwd](F_20261026_extensions-v2_session-cwd.md) | F | session.cwd / ops.session.cwd 特性设计 | 待确认 | 待核实 |
| [F_20261027_extensions-v2_session-repo](F_20261027_extensions-v2_session-repo.md) | F | session.repo / ops.session.repo 特性设计 | 待确认 | 待核实 |
| [F_20261028_extensions-v2_session-start](F_20261028_extensions-v2_session-start.md) | F | session.start 特性设计 | 待确认 | 待核实 |
| [F_20261028_extensions-v2_session-usage](F_20261028_extensions-v2_session-usage.md) | F | session.usage / ops.session.usage 特性设计 | 待确认 | 待核实 |
| [F_20261029_extensions-v2_session-attach](F_20261029_extensions-v2_session-attach.md) | F | session.attach 特性设计 | 待确认 | 待核实 |
| [F_20261029_extensions-v2_session-detach](F_20261029_extensions-v2_session-detach.md) | F | session.detach 特性设计 | 待确认 | 待核实 |
| [F_20261029_extensions-v2_session-end](F_20261029_extensions-v2_session-end.md) | F | session.end 特性设计 | 待确认 | 待核实 |
| [F_20261031_extensions-v2_session-root](F_20261031_extensions-v2_session-root.md) | F | session.root / ops.session.root 特性设计 | 待确认 | 待核实 |
| [F_20261031_extensions-v2_session-turns](F_20261031_extensions-v2_session-turns.md) | F | session.turns / ops.session.turns 特性设计 | 待确认 | 待核实 |
| [F_20261102_extensions-v2_store-persistence](F_20261102_extensions-v2_store-persistence.md) | F | store 持久化接入设计方案 | 待确认 | 待核实 |
| [F_20261104_extensions-v2_extension-cli](F_20261104_extensions-v2_extension-cli.md) | F | 扩展包终端管理设计方案 | 待确认 | 待核实 |
| [F_20261104_extensions-v2_prompt-context](F_20261104_extensions-v2_prompt-context.md) | F | `prompt.context` 用户消息上下文事件设计方案 | 待确认 | 待核实 |
| [F_20261104_jiuwenmate_group-directory-attachment](F_20261104_jiuwenmate_group-directory-attachment.md) | F | Agent 群目录动态上下文设计方案 | 待确认 | 待核实 |
| [F_20261205_message-collapse](F_20261205_message-collapse.md) | F | 会话内长消息折叠设计方案 | 待确认 | 待核实 |
| [F_20261205_team-area_member-conversation-mode](F_20261205_team-area_member-conversation-mode.md) | F | 团队成员对话模式设计方案 | 待确认 | 待核实 |
| [F_extensions-v2_activation-and-attribution](F_extensions-v2_activation-and-attribution.md) | F | 候选发布与包归属设计方案 | 待确认 | 待核实 |
| [F_extensions-v2_assembly-and-source](F_extensions-v2_assembly-and-source.md) | F | 启动装配与包来源设计方案 | 待确认 | 待核实 |
| [F_extensions-v2_control-plane](F_extensions-v2_control-plane.md) | F | 包加载控制面复用与安装存储设计方案 | 待确认 | 待核实 |
| [F_extensions-v2_domain-install-report](F_extensions-v2_domain-install-report.md) | F | AgentServer 按域加载与安装报告 | 待确认 | 待核实 |
| [F_extensions-v2_frontend-render](F_extensions-v2_frontend-render.md) | F | 前端槽位渲染设计方案 | 待确认 | 待核实 |
| [F_extensions-v2_platform-events](F_extensions-v2_platform-events.md) | F | WebUI 平台事件与能力注册设计方案 | 待确认 | 待核实 |
| [F_extensions-v2_registry-facade](F_extensions-v2_registry-facade.md) | F | 扩展包管理门面与生命周期设计方案 | 待确认 | 待核实 |
| [F_extensions-v2_render-service](F_extensions-v2_render-service.md) | F | 渲染服务与下行帧设计方案 | 待确认 | 待核实 |
| [F_extensions-v2_server-run-command](F_extensions-v2_server-run-command.md) | F | server.run_command 特性设计 | 待确认 | 待核实 |
| [F_extensions-v2_session-append](F_extensions-v2_session-append.md) | F | session.append / ops.session.append 特性设计 | 待确认 | 待核实 |
| [F_extensions-v2_session-authorize](F_extensions-v2_session-authorize.md) | F | session.authorize / ops.session.authorize 特性设计 | 待确认 | 待核实 |
| [F_extensions-v2_session-compact](F_extensions-v2_session-compact.md) | F | session.compact / ops.session.compact 特性设计 | 待确认 | 待核实 |
| [F_extensions-v2_session-messages](F_extensions-v2_session-messages.md) | F | session.messages / ops.session.messages 特性设计 | 待确认 | 待核实 |
| [F_extensions-v2_session-model](F_extensions-v2_session-model.md) | F | session.model / ops.session.model 特性设计 | 待确认 | 待核实 |
| [F_extensions-v2_session-receive](F_extensions-v2_session-receive.md) | F | session.receive 特性设计 | 待确认 | 待核实 |
| [F_extensions-v2_session-send](F_extensions-v2_session-send.md) | F | session.send 特性设计 | 待确认 | 待核实 |
| [F_extensions-v2_settings-location](F_extensions-v2_settings-location.md) | F | application.settings 的 location 扩展设计 | 待确认 | 待核实 |
| [F_extensions-v2_system-plugin-enable](F_extensions-v2_system-plugin-enable.md) | F | 系统插件启用状态 | 待确认 | 待核实 |
| [F_extensions-v2_system-plugin-list-api](F_extensions-v2_system-plugin-list-api.md) | F | 系统插件接口 2.0 开发方案 | 待确认 | 待核实 |
| [F_extensions-v2_system-plugin-recovery](F_extensions-v2_system-plugin-recovery.md) | F | 系统插件还原 | 待确认 | 待核实 |
| [F_extensions-v2_token-weather-glass](F_extensions-v2_token-weather-glass.md) | F | 独立 TokenWeather 状态条设计 | 待确认 | 待核实 |
| [F_extensions-v2_ui-contributions](F_extensions-v2_ui-contributions.md) | F | 界面项声明、挂载与上行交互设计方案 | 待确认 | 待核实 |
| [F_webui_antd-components](F_webui_antd-components.md) | F | WebUI 组件目录与渲染适配 | 待确认 | 待核实 |
| [F_webui_client-capabilities](F_webui_client-capabilities.md) | F | Web 浏览器能力与组件扩展实现记录 | 待确认 | 待核实 |
| [F_webui_plugin-panel-launcher](F_webui_plugin-panel-launcher.md) | F | 右侧工作区插件页签与空白页 | 待确认 | 待核实 |
