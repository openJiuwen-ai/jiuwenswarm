---
title: 故障修复 B索引
author: sync_documents.py
generated: true
---

# 故障修复 B索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [agent-core/sandbox](#module-agent-core-sandbox) |
| [agent-gateway/channel_manager/web](#module-agent-gateway-channel_manager-web) |
| [agent-gateway/extensions/runtime_management_extension](#module-agent-gateway-extensions-runtime_management_extension) |
| [agent-harness](#module-agent-harness) |
| [agent-runtime](#module-agent-runtime) |
| [agent-server](#module-agent-server) |
| [agent_gateway/channel_manager/im_platforms/xiaoyi](#module-agent_gateway-channel_manager-im_platforms-xiaoyi) |
| [agent_gateway/message_handler](#module-agent_gateway-message_handler) |
| [app-market](#module-app-market) |
| [builtin-skills](#module-builtin-skills) |
| [cron](#module-cron) |
| [desktop](#module-desktop) |
| [extension-runtime](#module-extension-runtime) |
| [extension-webui](#module-extension-webui) |
| [gateway/channel_manager/web](#module-gateway-channel_manager-web) |
| [gateway/e2a](#module-gateway-e2a) |
| [jiuwenbox/src/jiuwenbox/proxy](#module-jiuwenbox-src-jiuwenbox-proxy) |
| [jiuwenbox/src/jiuwenbox/server](#module-jiuwenbox-src-jiuwenbox-server) |
| [jiuwenswarm](#module-jiuwenswarm) |
| [jiuwenswarm/agents](#module-jiuwenswarm-agents) |
| [jiuwenswarm/agents/harness](#module-jiuwenswarm-agents-harness) |
| [jiuwenswarm/agents/harness/code](#module-jiuwenswarm-agents-harness-code) |
| [jiuwenswarm/agents/harness/code/rails/heartbeat](#module-jiuwenswarm-agents-harness-code-rails-heartbeat) |
| [jiuwenswarm/agents/harness/common](#module-jiuwenswarm-agents-harness-common) |
| [jiuwenswarm/agents/harness/common/memory](#module-jiuwenswarm-agents-harness-common-memory) |
| [jiuwenswarm/agents/harness/common/plugins](#module-jiuwenswarm-agents-harness-common-plugins) |
| [jiuwenswarm/agents/harness/common/prompt](#module-jiuwenswarm-agents-harness-common-prompt) |
| [jiuwenswarm/agents/harness/common/rails](#module-jiuwenswarm-agents-harness-common-rails) |
| [jiuwenswarm/agents/harness/common/rails/eternal_conversation](#module-jiuwenswarm-agents-harness-common-rails-eternal_conversation) |
| [jiuwenswarm/agents/harness/common/recommendation](#module-jiuwenswarm-agents-harness-common-recommendation) |
| [jiuwenswarm/agents/harness/common/rsi](#module-jiuwenswarm-agents-harness-common-rsi) |
| [jiuwenswarm/agents/harness/common/tools](#module-jiuwenswarm-agents-harness-common-tools) |
| [jiuwenswarm/agents/harness/common/tools/cron](#module-jiuwenswarm-agents-harness-common-tools-cron) |
| [jiuwenswarm/agents/harness/minimal](#module-jiuwenswarm-agents-harness-minimal) |
| [jiuwenswarm/agents/harness/ptc](#module-jiuwenswarm-agents-harness-ptc) |
| [jiuwenswarm/agents/harness/team](#module-jiuwenswarm-agents-harness-team) |
| [jiuwenswarm/agents/swarm](#module-jiuwenswarm-agents-swarm) |
| [jiuwenswarm/channels/cli](#module-jiuwenswarm-channels-cli) |
| [jiuwenswarm/channels/desktop](#module-jiuwenswarm-channels-desktop) |
| [jiuwenswarm/channels/desktop/electron](#module-jiuwenswarm-channels-desktop-electron) |
| [jiuwenswarm/channels/desktop/office_addins](#module-jiuwenswarm-channels-desktop-office_addins) |
| [jiuwenswarm/channels/tui](#module-jiuwenswarm-channels-tui) |
| [jiuwenswarm/channels/web](#module-jiuwenswarm-channels-web) |
| [jiuwenswarm/channels/web/frontend](#module-jiuwenswarm-channels-web-frontend) |
| [jiuwenswarm/channels/web/frontend/src](#module-jiuwenswarm-channels-web-frontend-src) |
| [jiuwenswarm/channels/web/frontend/src/components](#module-jiuwenswarm-channels-web-frontend-src-components) |
| [jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel](#module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel-index-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel](#module-jiuwenswarm-channels-web-frontend-src-components-AppMarketPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel](#module-jiuwenswarm-channels-web-frontend-src-components-ArtifactsPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/ChatPanel](#module-jiuwenswarm-channels-web-frontend-src-components-ChatPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket](#module-jiuwenswarm-channels-web-frontend-src-components-ConnectorMarket) |
| [jiuwenswarm/channels/web/frontend/src/components/CronPanel](#module-jiuwenswarm-channels-web-frontend-src-components-CronPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane](#module-jiuwenswarm-channels-web-frontend-src-components-DesktopBrowserPane) |
| [jiuwenswarm/channels/web/frontend/src/components/InteractionSlot](#module-jiuwenswarm-channels-web-frontend-src-components-InteractionSlot) |
| [jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-PersonalContext-AddContentDrawer-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-SkillGraphPanel-index-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/SkillPanel](#module-jiuwenswarm-channels-web-frontend-src-components-SkillPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/UpdatePanel](#module-jiuwenswarm-channels-web-frontend-src-components-UpdatePanel) |
| [jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowGraphView-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowTreeView-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/ui/EntityHeader](#module-jiuwenswarm-channels-web-frontend-src-components-ui-EntityHeader) |
| [jiuwenswarm/channels/web/frontend/src/features/designer](#module-jiuwenswarm-channels-web-frontend-src-features-designer) |
| [jiuwenswarm/channels/web/frontend/src/features/designer/components](#module-jiuwenswarm-channels-web-frontend-src-features-designer-components) |
| [jiuwenswarm/channels/web/frontend/src/features/groupChat](#module-jiuwenswarm-channels-web-frontend-src-features-groupChat) |
| [jiuwenswarm/channels/web/frontend/src/features/reaSetup](#module-jiuwenswarm-channels-web-frontend-src-features-reaSetup) |
| [jiuwenswarm/channels/web/frontend/src/features/rsi](#module-jiuwenswarm-channels-web-frontend-src-features-rsi) |
| [jiuwenswarm/channels/web/frontend/src/features/sessionAssets](#module-jiuwenswarm-channels-web-frontend-src-features-sessionAssets) |
| [jiuwenswarm/channels/web/frontend/src/features/settings](#module-jiuwenswarm-channels-web-frontend-src-features-settings) |
| [jiuwenswarm/channels/web/frontend/src/features/settings/modules/models](#module-jiuwenswarm-channels-web-frontend-src-features-settings-modules-models) |
| [jiuwenswarm/channels/web/frontend/src/features/workspace](#module-jiuwenswarm-channels-web-frontend-src-features-workspace) |
| [jiuwenswarm/channels/web/frontend/src/i18n/locales](#module-jiuwenswarm-channels-web-frontend-src-i18n-locales) |
| [jiuwenswarm/channels/web/frontend/src/styles](#module-jiuwenswarm-channels-web-frontend-src-styles) |
| [jiuwenswarm/common](#module-jiuwenswarm-common) |
| [jiuwenswarm/common/config_panel](#module-jiuwenswarm-common-config_panel) |
| [jiuwenswarm/common/credentials](#module-jiuwenswarm-common-credentials) |
| [jiuwenswarm/common/i18n](#module-jiuwenswarm-common-i18n) |
| [jiuwenswarm/common/schema](#module-jiuwenswarm-common-schema) |
| [jiuwenswarm/debug_launcher.py](#module-jiuwenswarm-debug_launcher-py) |
| [jiuwenswarm/enterprise](#module-jiuwenswarm-enterprise) |
| [jiuwenswarm/enterprise/config](#module-jiuwenswarm-enterprise-config) |
| [jiuwenswarm/enterprise/team](#module-jiuwenswarm-enterprise-team) |
| [jiuwenswarm/enterprise/tenant](#module-jiuwenswarm-enterprise-tenant) |
| [jiuwenswarm/extensions/app_market](#module-jiuwenswarm-extensions-app_market) |
| [jiuwenswarm/extensions/runtime_management_extension](#module-jiuwenswarm-extensions-runtime_management_extension) |
| [jiuwenswarm/extensions/tool_revert](#module-jiuwenswarm-extensions-tool_revert) |
| [jiuwenswarm/extensions_v2](#module-jiuwenswarm-extensions_v2) |
| [jiuwenswarm/extensions_v2/event_handlers](#module-jiuwenswarm-extensions_v2-event_handlers) |
| [jiuwenswarm/extensions_v2/webui](#module-jiuwenswarm-extensions_v2-webui) |
| [jiuwenswarm/gateway/channel_manager/web](#module-jiuwenswarm-gateway-channel_manager-web) |
| [jiuwenswarm/instance_manager](#module-jiuwenswarm-instance_manager) |
| [jiuwenswarm/observability](#module-jiuwenswarm-observability) |
| [jiuwenswarm/office/word](#module-jiuwenswarm-office-word) |
| [jiuwenswarm/resources](#module-jiuwenswarm-resources) |
| [jiuwenswarm/resources/agent/workspace/skills](#module-jiuwenswarm-resources-agent-workspace-skills) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-advanced-daily-report) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-workswarm-app-builder) |
| [jiuwenswarm/resources/rea](#module-jiuwenswarm-resources-rea) |
| [jiuwenswarm/runtime](#module-jiuwenswarm-runtime) |
| [jiuwenswarm/runtime/session](#module-jiuwenswarm-runtime-session) |
| [jiuwenswarm/runtime/symphony](#module-jiuwenswarm-runtime-symphony) |
| [jiuwenswarm/server](#module-jiuwenswarm-server) |
| [jiuwenswarm/server/control](#module-jiuwenswarm-server-control) |
| [jiuwenswarm/server/control/store](#module-jiuwenswarm-server-control-store) |
| [jiuwenswarm/server/front](#module-jiuwenswarm-server-front) |
| [jiuwenswarm/server/handlers](#module-jiuwenswarm-server-handlers) |
| [jiuwenswarm/server/ipc](#module-jiuwenswarm-server-ipc) |
| [jiuwenswarm/server/jiuwenmate](#module-jiuwenswarm-server-jiuwenmate) |
| [jiuwenswarm/server/management](#module-jiuwenswarm-server-management) |
| [jiuwenswarm/server/personal_context](#module-jiuwenswarm-server-personal_context) |
| [jiuwenswarm/server/runtime](#module-jiuwenswarm-server-runtime) |
| [jiuwenswarm/server/runtime/agent_adapter](#module-jiuwenswarm-server-runtime-agent_adapter) |
| [jiuwenswarm/server/runtime/assets](#module-jiuwenswarm-server-runtime-assets) |
| [jiuwenswarm/server/runtime/commands](#module-jiuwenswarm-server-runtime-commands) |
| [jiuwenswarm/server/runtime/design](#module-jiuwenswarm-server-runtime-design) |
| [jiuwenswarm/server/runtime/designer](#module-jiuwenswarm-server-runtime-designer) |
| [jiuwenswarm/server/runtime/designer/handlers](#module-jiuwenswarm-server-runtime-designer-handlers) |
| [jiuwenswarm/server/runtime/gateway_adapter](#module-jiuwenswarm-server-runtime-gateway_adapter) |
| [jiuwenswarm/server/runtime/marketplace](#module-jiuwenswarm-server-runtime-marketplace) |
| [jiuwenswarm/server/runtime/mcp](#module-jiuwenswarm-server-runtime-mcp) |
| [jiuwenswarm/server/runtime/session](#module-jiuwenswarm-server-runtime-session) |
| [jiuwenswarm/server/runtime/skill](#module-jiuwenswarm-server-runtime-skill) |
| [jiuwenswarm/server/supervisor](#module-jiuwenswarm-server-supervisor) |
| [jiuwenswarm/server/utils](#module-jiuwenswarm-server-utils) |
| [jiuwenswarm/server/worker](#module-jiuwenswarm-server-worker) |
| [packages/jiuwenswarm-office-addin](#module-packages-jiuwenswarm-office-addin) |
| [sandbox-service](#module-sandbox-service) |
| [scripts](#module-scripts) |
| [session-management](#module-session-management) |
| [skill-management](#module-skill-management) |
| [symphony-integration](#module-symphony-integration) |
| [team-agent](#module-team-agent) |
| [tests/fixtures/ttse_plugin](#module-tests-fixtures-ttse_plugin) |
| [tests/unit_tests/agentserver](#module-tests-unit_tests-agentserver) |
| [tests/unit_tests/common](#module-tests-unit_tests-common) |
| [tests/unit_tests/gateway](#module-tests-unit_tests-gateway) |
| [tests/unit_tests/personal_context](#module-tests-unit_tests-personal_context) |
| [tests/unit_tests/server](#module-tests-unit_tests-server) |
| [tests/unit_tests/server/extensions](#module-tests-unit_tests-server-extensions) |
| [web-ui](#module-web-ui) |
| [未分类](#module-unclassified) |

<a id="module-agent-core-sandbox"></a>

## agent-core/sandbox

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261228_1730_jiuwenbox-gateway-idle-evict](jiuwenswarm/server/B_20261228_1730_jiuwenbox-gateway-idle-evict.md) | B | AgentServer 网关 idle 驱逐误删仍在使用的 jiuwenbox 共享沙箱 | hanjiahui | 无独立 D：无独立设计文档。根因与主修复在 agent-core 沙箱网关；本仓只同步 idle_ttl_seconds 注释，使其与 Box reaper 回收语义一致。主修复记录见 agent-core B_20261228_1730_jiuwenbox-gateway-idle-evict。 |

<a id="module-agent-gateway-channel_manager-web"></a>

## agent-gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1704_skills-uninstall-missing-name-400](extensions/B_20261124_1704_skills-uninstall-missing-name-400.md) | B | 企业版 Skill 卸载缺 name/null 返回 HTTP 500 改为 400 | meizi6 | 无独立 D：无独立 D；依据现有北向 POST /skills/actions/uninstall 与南向 DELETE /skills/{name} 契约，将路径占位符缺失归类为客户端入参错误。 |

<a id="module-agent-gateway-extensions-runtime_management_extension"></a>

## agent-gateway/extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1704_skills-uninstall-missing-name-400](extensions/B_20261124_1704_skills-uninstall-missing-name-400.md) | B | 企业版 Skill 卸载缺 name/null 返回 HTTP 500 改为 400 | meizi6 | 无独立 D：无独立 D；依据现有北向 POST /skills/actions/uninstall 与南向 DELETE /skills/{name} 契约，将路径占位符缺失归类为客户端入参错误。 |

<a id="module-agent-harness"></a>

## agent-harness

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261215_2007_remote-image-reference](jiuwenswarm/agents/harness/common/prompt/B_20261215_2007_remote-image-reference.md) | B | 保留用户消息中的远程图片引用 | zhongxiaotian | 无独立 D：恢复既有图片引用的可见性，沿用 Work 和 Code 的消息投影契约。 |
| [B_20261218_1454_native-context-checkpoint](jiuwenswarm/server/runtime/session/B_20261218_1454_native-context-checkpoint.md) | B | 移除与 Core 步骤检查点重复的 Swarm 上下文快照写入 | 刘瑜 | 无独立 D：沿用 Core 的 S_02_session-step-checkpoints 和 Swarm 的历史回放、审批恢复契约，无独立设计。 |
| [B_20261221_1749_a4p-web-tool-approval](jiuwenswarm/agents/harness/common/rails/B_20261221_1749_a4p-web-tool-approval.md) | B | 定时写入预授权后 Web 会话无法审批启用任务 | yukuanj | 无独立 D：依据 Web 交互审批与定时任务预授权的现有分工修复，无独立设计。 |
| [B_20261226_1716_upload-content-and-deliverable-path](jiuwenswarm/B_20261226_1716_upload-content-and-deliverable-path.md) | B | 伪装成文档的压缩包可借软链接下载服务器文件 | yuzengjie01 | 无独立 D：修复既有上传校验与文件交付缺少路径校验的缺陷，不引入新方案。 |
| [B_20261228_2227_a4p-recursive-directory-scopes](jiuwenswarm/agents/harness/common/a4p/B_20261228_2227_a4p-recursive-directory-scopes.md) | B | A4P 目录汇总重复申请与递归文件范围 | yukuanj | 无独立 D：按问题 GitHub-16341 的截图、现有文件授权逻辑与用户确认的四工具递归范围修复，无独立设计文档。 |
| [B_20261230_1058_git-bash-discovery](jiuwenswarm/agents/harness/B_20261230_1058_git-bash-discovery.md) | B | Windows 上提示词与命令执行找到的 Git Bash 不一致 | chenran (L) | 无独立 D：普通缺陷修复，依据 GitHub #16585 / GitCode #8756，无独立设计。 |

<a id="module-agent-runtime"></a>

## agent-runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261214_1650_stream-cancel-late-output](jiuwenswarm/server/runtime/agent_adapter/B_20261214_1650_stream-cancel-late-output.md) | B | 单 Agent 停止后迟到的输出阻塞生产者退出 | zhongxiaotian | 无独立 D：修复已有的流式执行清理逻辑，沿用 ExecutionDriver 的取消和输出所有权约定。 |
| [B_20261216_1529_a4p-hot-reload](jiuwenswarm/server/runtime/agent_adapter/B_20261216_1529_a4p-hot-reload.md) | B | 个人版 A4P 开关保存后会话仍沿用旧值 | yukuanj | 无独立 D：修复既有 Web 配置保存与下一轮请求的行为不一致，无独立设计。 |
| [B_20261225_1839_team-compact-leader-context](jiuwenswarm/server/runtime/agent_adapter/B_20261225_1839_team-compact-leader-context.md) | B | 企业版 Team 模式手动压缩误用外层空壳上下文 | hanxinyang | 无独立 D：修复团队会话手动压缩与用量快照取错上下文对象的问题，沿用既有手动压缩和团队 leader 上下文契约，无独立设计。 |
| [B_20261229_0944_forced-local-memory-shutdown](jiuwenswarm/server/supervisor/B_20261229_0944_forced-local-memory-shutdown.md) | B | 强制结束托管 Local 后清理运行记录并标记关停失败 | y00841611 | 无独立 D：修复现有 Worker 托管 Local 的强退回执和运行记录，沿用既有生命周期协议，无独立设计。 |

<a id="module-agent-server"></a>

## agent-server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_team-idle-marker-lost-finalize-race](openjiuwen-core/B_20261209_team-idle-marker-lost-finalize-race.md) | B | Team 轮次未提交带版本的空闲状态，客户端持续显示执行中 | douran | 待核实 |
| [B_20261215_1039_team-observer-round-state](jiuwenswarm/server/runtime/session/B_20261215_1039_team-observer-round-state.md) | B | 集群首轮挂流提前置闲与后续轮次恢复漏提交 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| [B_20261215_1544_symphony-subagent-todo](jiuwenswarm/agents/harness/common/rails/B_20261215_1544_symphony-subagent-todo.md) | B | Symphony 子智能体提交产物后待办仍显示进行中 | lin-xiaoyu | 无独立 D：复用子智能体已有的待办存储和活动事件，沿用节点产物提交契约。 |
| [B_20261216_1641_clip-order-video-references](jiuwenswarm/server/runtime/designer/B_20261216_1641_clip-order-video-references.md) | B | 修复重跑背景音乐后镜头被串联为视频参考 | Huang, Zeyu | 无独立 D：修复现有分镜排序与画布素材输入的语义冲突，沿用镜头独立生成的约定，无独立设计。 |
| [B_20261217_1611_design-media-worker-timeouts](jiuwenswarm/server/runtime/designer/B_20261217_1611_design-media-worker-timeouts.md) | B | 修复 Design 长程任务 Agent 遗漏超时覆写 | Huang, Zeyu | 无独立 D：修复已有媒体生成流程的超时配置，沿用各模型的执行时限，无独立设计。 |
| [B_20261218_1013_web-unanswered-clarification-admission](jiuwenswarm/server/runtime/B_20261218_1013_web-unanswered-clarification-admission.md) | B | Unanswered clarification blocks fresh Web chat input | Chu Phan Hien | 无独立 D：Restores existing fresh-input and explicit-answer semantics using the existing continuation recovery path. No independent design or wire contract change. |
| [B_20261225_1155_worker-stall-dumps](jiuwenswarm/server/worker/B_20261225_1155_worker-stall-dumps.md) | B | 移除 Worker 卡顿时的定时全线程抓栈 | 刘瑜 | 无独立 D：沿用现有心跳和 Supervisor 恢复协议，仅调整卡顿取证方式。 |
| [B_20261226_1716_upload-content-and-deliverable-path](jiuwenswarm/B_20261226_1716_upload-content-and-deliverable-path.md) | B | 伪装成文档的压缩包可借软链接下载服务器文件 | yuzengjie01 | 无独立 D：修复既有上传校验与文件交付缺少路径校验的缺陷，不引入新方案。 |
| [B_20261228_1730_jiuwenbox-gateway-idle-evict](jiuwenswarm/server/B_20261228_1730_jiuwenbox-gateway-idle-evict.md) | B | AgentServer 网关 idle 驱逐误删仍在使用的 jiuwenbox 共享沙箱 | hanjiahui | 无独立 D：无独立设计文档。根因与主修复在 agent-core 沙箱网关；本仓只同步 idle_ttl_seconds 注释，使其与 Box reaper 回收语义一致。主修复记录见 agent-core B_20261228_1730_jiuwenbox-gateway-idle-evict。 |
| [B_20261229_0944_forced-local-memory-shutdown](jiuwenswarm/server/supervisor/B_20261229_0944_forced-local-memory-shutdown.md) | B | 强制结束托管 Local 后清理运行记录并标记关停失败 | y00841611 | 无独立 D：修复现有 Worker 托管 Local 的强退回执和运行记录，沿用既有生命周期协议，无独立设计。 |
| [B_20261229_1130_prewarm-drain-timeout](jiuwenswarm/server/runtime/B_20261229_1130_prewarm-drain-timeout.md) | B | 限制前台请求等待已取消预热任务清理的时间 | kdgmpw | 无独立 D：本次局部修复沿用 AgentWarmPool 的会话接管和取消语义，无独立设计。 |
| [RECHECK_20261209_live-stack-bugs](RECHECK_20261209_live-stack-bugs.md) | B | 真实栈复核 Bug 清单（2026-12-09） | douran | 待核实 |

<a id="module-agent_gateway-channel_manager-im_platforms-xiaoyi"></a>

## agent_gateway/channel_manager/im_platforms/xiaoyi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261028_1445_xiaoyi-team-join-delivery](gateway/channel_manager/im_platforms/xiaoyi/B_20261028_1445_xiaoyi-team-join-delivery.md) | B | 小艺成员加入团队后仅在通知栏收到 Team Leader 消息 | zhongxiaotian | 无独立 D：当前团队席位和 fan-out 契约未变化，本次仅修复小艺平台任务生命周期。 |

<a id="module-agent_gateway-message_handler"></a>

## agent_gateway/message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261028_1445_xiaoyi-team-join-delivery](gateway/channel_manager/im_platforms/xiaoyi/B_20261028_1445_xiaoyi-team-join-delivery.md) | B | 小艺成员加入团队后仅在通知栏收到 Team Leader 消息 | zhongxiaotian | 无独立 D：当前团队席位和 fan-out 契约未变化，本次仅修复小艺平台任务生命周期。 |

<a id="module-app-market"></a>

## app-market

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261226_1122_app-market-transient-backups](jiuwenswarm/extensions/app_market/B_20261226_1122_app-market-transient-backups.md) | B | 应用市场取消长期归档并保留更新回滚 | kdgmpw | 无独立 D：用户在会话中确认取消长期备份、保留临时回滚及历史归档，无独立设计文档。 |

<a id="module-builtin-skills"></a>

## builtin-skills

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261226_1606_app-builder-builtin-sync](jiuwenswarm/server/runtime/skill/B_20261226_1606_app-builder-builtin-sync.md) | B | 修复 App Builder 因缺少历史指纹而无法更新 | kdgmpw | 无独立 D：用户明确要求内置 App Builder 始终跟随随包版本，无独立设计文档。 |

<a id="module-cron"></a>

## cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261221_1749_a4p-web-tool-approval](jiuwenswarm/agents/harness/common/rails/B_20261221_1749_a4p-web-tool-approval.md) | B | 定时写入预授权后 Web 会话无法审批启用任务 | yukuanj | 无独立 D：依据 Web 交互审批与定时任务预授权的现有分工修复，无独立设计。 |
| [B_20261228_2227_a4p-recursive-directory-scopes](jiuwenswarm/agents/harness/common/a4p/B_20261228_2227_a4p-recursive-directory-scopes.md) | B | A4P 目录汇总重复申请与递归文件范围 | yukuanj | 无独立 D：按问题 GitHub-16341 的截图、现有文件授权逻辑与用户确认的四工具递归范围修复，无独立设计文档。 |

<a id="module-desktop"></a>

## desktop

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261211_1511_app-market-pending-open](jiuwenswarm/channels/desktop/B_20261211_1511_app-market-pending-open.md) | B | 应用市场重复打开等待原生窗口实际加载结果 | taozhenyu | 无独立 D：局部修复桌面窗口打开结果，沿用应用市场窗口和导航所有权规约。 |
| [B_20261215_1230_electron-locked-dependencies](scripts/B_20261215_1230_electron-locked-dependencies.md) | B | 修复 Windows Electron 打包重复刷新 JiuwenMemory 导致的依赖校验失败 | XinchenZzz | 无独立 D：恢复既有锁文件约束，沿用外层依赖准备和冻结产物校验流程。 |
| [B_20261231_1141_single-file-picker](jiuwenswarm/channels/desktop/B_20261231_1141_single-file-picker.md) | B | 修复单文件选择误开父目录并支持按后缀过滤 | lizhiyuan | 无独立 D：问题单 8759 修复现有单文件选择接口，未单独立项设计。 |

<a id="module-extension-runtime"></a>

## extension-runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261221_1938_extension-cli-install](extension-runtime/B_20261221_1938_extension-cli-install.md) | B | 终端无法安装独立 WebUI 插件和组合包 | lizhiyuan | 无独立 D：修复现有终端入口与宿主安装协议的差异，沿用包管理器和本机连接，无独立设计。 |
| [B_20261222_1517_session-state-command-errors](extension-runtime/B_20261222_1517_session-state-command-errors.md) | B | /session_state 查询失败时返回错误码 | 刘瑜 | 无独立 D：沿用 S_08 会话查询和 S_22 状态查询契约，修正已有示例的错误处理。 |
| [B_20261225_1727_system-plugin-dependency-cycles](jiuwenswarm/extensions_v2/B_20261225_1727_system-plugin-dependency-cycles.md) | B | 系统插件循环依赖重复提示与单独开启时遗漏关联插件 | lizhiyuan | 无独立 D：修复现有系统插件冲突弹窗，处理范围和兼容协议见包管理规约 S_02 及模块冲突检测设计。 |
| [B_20261228_1226_bundle-member-choices](jiuwenswarm/extensions_v2/B_20261228_1226_bundle-member-choices.md) | B | 组合包切回已安装版本后成员没有恢复 | lizhiyuan | 无独立 D：沿用 S_02 对已安装版本和冲突选择的约定，修正版本切换和回执处理。 |

<a id="module-extension-webui"></a>

## extension-webui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261221_1625_theme-surface-slots](jiuwenswarm/channels/web/frontend/B_20261221_1625_theme-surface-slots.md) | B | 主题壁纸下项目目录条透明度与输入框不一致，侧栏、悬停和对话气泡不跟随主题 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 的配色部件，只扩展其 tokens 白名单并修正样式读取的变量，无独立 D。 |
| [B_20261223_1725_popup-surface-slot](jiuwenswarm/channels/web/frontend/B_20261223_1725_popup-surface-slot.md) | B | 主题壁纸下弹出层随面板不透明度变透明，内容重叠看不清 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 已有的弹出层变量，修正各弹出层读取的变量，并把它加入 tokens 白名单，无独立 D。 |

<a id="module-gateway-channel_manager-web"></a>

## gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261102_1644_cron-web-default-project-id](gateway/channel_manager/B_20261102_1644_cron-web-default-project-id.md) | B | 前端未选项目创建定时任务落库 project_id 回退为空串 | kdgmpw | 无独立 D：恢复 4b00671f6（#5713）已实现的行为，属于对该修复在企业版合入后被回退的局部回归修复，无独立设计。 |
| [B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed](jiuwenswarm/server/B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed.md) | B | 企业版 swarmflow 审批回复送达后 UI 无反馈：后台 run 事件帧在 gateway WebChannel 全断 request-target-gone（缺陷 A）+ swarmflow_reply 被 worker 分发层吞掉未达适配器（缺陷 B） | taoliankuan123 | 无独立 D：2026-12-21 tlk 实测两笔 swarmflow 会话取证（B_20261219_1800 修复上线后的验证轮）。租约/保活层已被证实修复生效，本单记录其下游暴露出的两个独立缺陷：缺陷 A/B 均已定案并修复（2026-12-21）：缺陷 A 落在 agent-gateway release 分支 `fix/web-outbound-session-fallback-release`（3a9eb70c0，请求级目标失效后回退会话桶，develop 与 release 该策略一致、非 cherry-pick 缺失而是设计适配缺失）；缺陷 B 根因为多租户 AgentManager 池 TTL/LRU 淘汰 dispose 了宿主等待中 run 的 Manager（回复到达秒级触发 cleanup 的实测实锤），落在 jiuwenswarm `fix/agentserver-run-keepalive-release`（e62143a573，run 存活期续约池槽位，与租约续期同构）。 |
| [B_20261223_2004_rea-mcp-status-downgrade](gateway/channel_manager/B_20261223_2004_rea-mcp-status-downgrade.md) | B | rea.status.get 瞬态探针失败持久降级 MCP 状态且无自愈路径 | gunner_beat | 无独立 D：局部缺陷修复，无独立设计；降级写本身是既有设计（有单测钉死），本修复只收敛读路径副作用并补恢复路径。 |
| [B_20261225_1542_rea-transition-steps-parallel](gateway/channel_manager/B_20261225_1542_rea-transition-steps-parallel.md) | B | 并行安装的阶段切换全局清扫误收尾其它组件运行中步骤与未注册 stage 所属步骤 | gunner_beat | 无独立 D：局部缺陷修复，无独立设计；清扫语义按"组件级并行、作业级顺序"收窄，复用既有步骤状态机，不改变 RPC 与前端契约。 |

<a id="module-gateway-e2a"></a>

## gateway/e2a

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed](jiuwenswarm/server/B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed.md) | B | 企业版 swarmflow 审批回复送达后 UI 无反馈：后台 run 事件帧在 gateway WebChannel 全断 request-target-gone（缺陷 A）+ swarmflow_reply 被 worker 分发层吞掉未达适配器（缺陷 B） | taoliankuan123 | 无独立 D：2026-12-21 tlk 实测两笔 swarmflow 会话取证（B_20261219_1800 修复上线后的验证轮）。租约/保活层已被证实修复生效，本单记录其下游暴露出的两个独立缺陷：缺陷 A/B 均已定案并修复（2026-12-21）：缺陷 A 落在 agent-gateway release 分支 `fix/web-outbound-session-fallback-release`（3a9eb70c0，请求级目标失效后回退会话桶，develop 与 release 该策略一致、非 cherry-pick 缺失而是设计适配缺失）；缺陷 B 根因为多租户 AgentManager 池 TTL/LRU 淘汰 dispose 了宿主等待中 run 的 Manager（回复到达秒级触发 cleanup 的实测实锤），落在 jiuwenswarm `fix/agentserver-run-keepalive-release`（e62143a573，run 存活期续约池槽位，与租约续期同构）。 |

<a id="module-jiuwenbox-src-jiuwenbox-proxy"></a>

## jiuwenbox/src/jiuwenbox/proxy

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_0538_proxy-route-lifecycle](jiuwenbox/proxy/B_20261204_0538_proxy-route-lifecycle.md) | B | 修复推理隐私代理路由生命周期（删除、删除最后路由、更新、停止与监听关停） | yuanyujie1993 | 无独立 D：针对 InferencePrivacyProxyManager 路由增删改停与 InferencePrivacyProxy 监听关停的一组缺陷修复，不修改 REST 接口与路由状态语义，未配置代理时仍返回 503。 |

<a id="module-jiuwenbox-src-jiuwenbox-server"></a>

## jiuwenbox/src/jiuwenbox/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_2040_sandbox-idle-reaper-busy-guard](jiuwenbox/server/B_20261124_2040_sandbox-idle-reaper-busy-guard.md) | B | 沙箱空闲回收补齐忙状态判定与在途操作保护 | Xiangju Zhu | 无独立 D：针对 jiuwenbox SandboxManager 空闲回收判定与活跃时间戳更新的最小修复，不修改对外 HTTP 协议与默认 TTL 配置，无独立设计文档。 |

<a id="module-jiuwenswarm"></a>

## jiuwenswarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261030_2020_pause-refires-consumed-popups](jiuwenswarm/server/runtime/agent_adapter/B_20261030_2020_pause-refires-consumed-popups.md) | B | 暂停/取消后已消费的 human 弹窗被重放层重投 | xiajing | 无独立 D：重放层过滤由主干既有机制承载，本修复补触发层清场与消费层去重两段。 |
| [B_20261031_0946_ttse-codecheck-boundaries](jiuwenswarm/B_20261031_0946_ttse-codecheck-boundaries.md) | B | TTSE 相关 CodeCheck 受保护访问与关闭条件复杂度修复 | xinyang_bali | 无独立 D：按用户提供的 20 项 CodeCheck 清单修复实现边界，沿用当前 TTSE 通用运行契约，无独立 D。 |
| [B_20261031_1053_atomgit-review](jiuwenswarm/server/B_20261031_1053_atomgit-review.md) | B | PR 9317 AtomGit 取消、补丁兼容与注销恢复修复 | xinyang_bali | 无独立 D：根据机器人检视修复现有资源生命周期和可选补丁边界，不引入独立方案。 |
| [B_20261118_1127_tui-env-atomic-write](jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |
| [B_20261124_2055_tui-config-get-contract](jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261201_1112_debug-state-atomic-write](jiuwenswarm/B_20261201_1112_debug-state-atomic-write.md) | B | 调试服务状态文件采用先删除后重命名导致状态丢失 | openjiuwen_ai | 无独立 D：与 instance_manager.lock 的 PID 文件修复同构的局部缺陷修复，无独立设计文档。 |
| [B_20261210_2120_debug-ptc-native-build](jiuwenswarm/B_20261210_2120_debug-ptc-native-build.md) | B | PTC-enabled debug startup builds and verifies the native V8 module | yangzequ | 无独立 D：No independent design; follow the native PTC build contract in scripts/build-ptc-v8.psm1. |

<a id="module-jiuwenswarm-agents"></a>

## jiuwenswarm/agents

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261214_2030_trajectory_window_integration](jiuwenswarm/observability/B_20261214_2030_trajectory_window_integration.md) | B | #2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重 | zhanglongmin | 无独立 D：本文记录 JiuwenSwarm 会话回收接入、SQLite 消息去重和待验证项。 |
| [B_20261226_1210_custom-subagent-tool-activity-panel](jiuwenswarm/server/runtime/agent_adapter/B_20261226_1210_custom-subagent-tool-activity-panel.md) | B | 自定义子智能体工具调用与结果不在 Web 右侧面板显示 | yangtao | 无独立 D：修复子智能体活动事件上报与自定义子智能体工具解析，未设独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness"></a>

## jiuwenswarm/agents/harness

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1602_issue-4327-observability](observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261124_1717_main-agent-template-trace](jiuwenswarm/server/runtime/agent_adapter/B_20261124_1717_main-agent-template-trace.md) | B | 企业版 Work、Code 的主 Agent Trace 显示默认名 | 垚垚 | 无独立 D：本次修复企业版 Work、Code 主 Agent 的 Trace 展示名，沿用现有会话配置与观测接口，无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-code"></a>

## jiuwenswarm/agents/harness/code

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |

<a id="module-jiuwenswarm-agents-harness-code-rails-heartbeat"></a>

## jiuwenswarm/agents/harness/code/rails/heartbeat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261027_1553_reminder-tool-routing](jiuwenswarm/agents/harness/common/tools/cron/B_20261027_1553_reminder-tool-routing.md) | B | Code 模式中文提醒错误路由到 heartbeat | MengHan18 | 无独立 D：针对 Issue 5615 的局部工具选路缺陷修复，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common"></a>

## jiuwenswarm/agents/harness/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_2109_worker-failure-history](jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261218_1152_windows-elevation-retry](jiuwenswarm/agents/harness/common/B_20261218_1152_windows-elevation-retry.md) | B | Windows 管理员授权后重复请求与结果误判 | ShowHsiang | 无独立 D：用户确认直接修复现有命令执行与审批行为，不新增权限模式。 |

<a id="module-jiuwenswarm-agents-harness-common-memory"></a>

## jiuwenswarm/agents/harness/common/memory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261128_1329_group-reinstall-team-memory](jiuwenswarm/server/runtime/agent_adapter/B_20261128_1329_group-reinstall-team-memory.md) | B | 专家团重装后恢复团队记忆访问 | zhengpeng | 无独立 D：沿用稳定团队身份和显式成员管理契约。 |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261207_0902_swarm-request-latency](jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261210_1112_config-string-boolean-boundaries](jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [B_20261223_2339_work-http-video-memory](jiuwenswarm/agents/harness/common/memory/B_20261223_2339_work-http-video-memory.md) | B | Work 在 HTTP 连接初始化后补注册视频记忆工具 | ToNy_St4rk | 无独立 D：修复现有 Work 视频记忆工具在 HTTP 路径的装配和注册，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common-plugins"></a>

## jiuwenswarm/agents/harness/common/plugins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_1820_rail-extensions-config-atomic-write](jiuwenswarm/agents/harness/common/plugins/B_20261204_1820_rail-extensions-config-atomic-write.md) | B | Rail 扩展配置单条损坏清空整表且写入非原子 | openjiuwen_ai | 无独立 D：局部修复沿用仓库既有的唯一临时文件 + os.replace 原子写约定，并把加载改为逐条容错，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common-prompt"></a>

## jiuwenswarm/agents/harness/common/prompt

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261128_1501_thinking-language-match-content](jiuwenswarm/agents/harness/common/prompt/B_20261128_1501_thinking-language-match-content.md) | B | 思考过程语言不跟随 match / 输出语言规则 | whds5279 | 无独立 D：无独立 D；对既有 preferred_response_language（en/zh/match）输出语言契约的小范围补强，使可见思考叙述与最终回复同语。 |
| [B_20261130_2035_native-image-input-sdk-context](jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261209_2119_response-language-auto-single-entry](jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| [B_20261211_1518_auto-follows-instruction-span](jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |
| [B_20261214_1944_user-origin-after-compaction](jiuwenswarm/agents/harness/common/prompt/B_20261214_1944_user-origin-after-compaction.md) | B | 修复压缩后用户来源附件被清除 | yanzhijun | 无独立 D：沿用现行模型请求中的用户消息契约。本次修复压缩窗口中的消息识别。 |

<a id="module-jiuwenswarm-agents-harness-common-rails"></a>

## jiuwenswarm/agents/harness/common/rails

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261117_2001_deferred-memory-failure](jiuwenswarm/agents/harness/common/rails/B_20261117_2001_deferred-memory-failure.md) | B | 延迟调用记忆工具时传播失败状态 | ToNy_St4rk | 无独立 D：修复 Issue 6151 和 7320 中已有工具结果契约的状态传播，无独立设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261127_1615_team-leader-context-usage](jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1414_call-goal-ui-language](jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261128_1816_ask-user-disposition-sentinel](jiuwenswarm/agents/harness/common/B_20261128_1816_ask-user-disposition-sentinel.md) | B | ask_user Skip/Cancel 改为语言无关 disposition 哨兵 | whds5279 | 无独立 D：无独立 D；对既有 ask_user 答案协议做语言解耦：Skip/Cancel 从写入中英固定文案改为 disposition 字段 + 裸哨兵，legacy 短语仅识别兼容。 |
| [B_20261130_2035_native-image-input-sdk-context](jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261201_1127_subagent-dispatch-registration-order](jiuwenswarm/agents/harness/common/rails/B_20261201_1127_subagent-dispatch-registration-order.md) | B | 恢复晚注册浏览器的同步派发 | ShowHsiang | 无独立 D：恢复已约定的同步子代理与专家计划共用 task_tool 的行为，不增加工具或模型协议。 |
| [B_20261202_1418_cron-local-tool-calls](jiuwenswarm/agents/harness/common/rails/B_20261202_1418_cron-local-tool-calls.md) | B | 恢复 LOCAL 定时任务会话的工具调用 | XinchenZzz | 无独立 D：恢复 LOCAL 会话已有的工具调用语义，延续原有沙箱保护。 |
| [B_20261203_1126_symphony-beam-history](jiuwenswarm/agents/harness/common/rails/B_20261203_1126_symphony-beam-history.md) | B | 恢复 Symphony Beam 编排卡片的历史回放 | lin-xiaoyu | 无独立 D：恢复现有工具结果和历史回放契约，修复方案在 Issue 排查中确认。 |
| [B_20261214_1544_subagent-parent-permission-approval](jiuwenswarm/agents/harness/common/rails/B_20261214_1544_subagent-parent-permission-approval.md) | B | 子代理工具审批改由父会话弹卡 | cycong_1 | 无独立 D：沿用现有子代理审批注册表和父会话卡片通道，不新增独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common-rails-eternal_conversation"></a>

## jiuwenswarm/agents/harness/common/rails/eternal_conversation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261207_0902_swarm-request-latency](jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |

<a id="module-jiuwenswarm-agents-harness-common-recommendation"></a>

## jiuwenswarm/agents/harness/common/recommendation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1045_ui-lang-over-yaml-zh](jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |

<a id="module-jiuwenswarm-agents-harness-common-rsi"></a>

## jiuwenswarm/agents/harness/common/rsi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261114_1302_terminal-metrics-and-model-errors](jiuwenswarm/agents/harness/common/rsi/B_20261114_1302_terminal-metrics-and-model-errors.md) | B | RSI 终态统计、侧栏运行态和论文模型错误修复 | l_x_d | 无独立 D：按用户确认修复现有行为及 Issue 6558、6539、6532，无独立设计。 |
| [B_20261119_1104_paper-snapshot-restart](jiuwenswarm/agents/harness/common/rsi/B_20261119_1104_paper-snapshot-restart.md) | B | 论文优化历史快照的重启恢复 | l_x_d | 无独立 D：按确认的重启恢复用例修复既有行为，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common-tools"></a>

## jiuwenswarm/agents/harness/common/tools

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_0210_enterprise-team-file-live-delivery](jiuwenswarm/agents/harness/common/tools/B_20261126_0210_enterprise-team-file-live-delivery.md) | B | 企业版团队会话文件卡片丢失：投递优先级反转与网关补发 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_0956_spreadsheet-out-of-range-paging](jiuwenswarm/agents/harness/common/tools/B_20261126_0956_spreadsheet-out-of-range-paging.md) | B | read_spreadsheet 越界分页与仅表头文件的矛盾提示 | openjiuwen_ai | 无独立 D：内置工具只读分页提示的缺陷修复，无独立设计方案，按 Issue |
| [B_20261201_1112_user-todos-atomic-write](jiuwenswarm/agents/harness/common/tools/B_20261201_1112_user-todos-atomic-write.md) | B | 用户待办文件直接截断写导致写入失败时整份清单丢失 | openjiuwen_ai | 无独立 D：单函数原子写改造，无契约变化，无独立设计文档。 |
| [B_20261203_2354_diff-ignore-blank-line-numbers](jiuwenswarm/agents/harness/common/tools/B_20261203_2354_diff-ignore-blank-line-numbers.md) | B | diff_files 在 ignore_blank_lines=true 时输出的行号不是文件真实行号 | yuanyujie1993 | 无独立 D：内置工具输出行号的缺陷修复，不改变工具参数、描述与提示词，无独立设计方案。 |
| [B_20261203_2355_user-todos-separator-data-loss](jiuwenswarm/agents/harness/common/tools/B_20261203_2355_user-todos-separator-data-loss.md) | B | 用户待办描述含 '---' 行或标题含换行时被截断并在下次写入时永久丢失 | yuanyujie1993 | 无独立 D：待办文件格式的向后兼容转义，旧文件读法不变，无契约变化。 |
| [B_20261224_1416_skill-delivery-metadata](jiuwenswarm/agents/harness/common/tools/B_20261224_1416_skill-delivery-metadata.md) | B | 技能包交付前缺少 SKILL.md 元数据校验 | zhangmeiliang | 无独立 D：交付前复用既有导入元数据校验，沿用文件卡片和下载令牌协议。 |

<a id="module-jiuwenswarm-agents-harness-common-tools-cron"></a>

## jiuwenswarm/agents/harness/common/tools/cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261027_1553_reminder-tool-routing](jiuwenswarm/agents/harness/common/tools/cron/B_20261027_1553_reminder-tool-routing.md) | B | Code 模式中文提醒错误路由到 heartbeat | MengHan18 | 无独立 D：针对 Issue 5615 的局部工具选路缺陷修复，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-minimal"></a>

## jiuwenswarm/agents/harness/minimal

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |

<a id="module-jiuwenswarm-agents-harness-ptc"></a>

## jiuwenswarm/agents/harness/ptc

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261207_2317_ptc-ci-runtime-boundaries](jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [B_20261212_1634_ptc-code-adapter-composition](jiuwenswarm/B_20261212_1634_ptc-code-adapter-composition.md) | B | PTC Code 模式懒初始化丢失 PTCRail | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |

<a id="module-jiuwenswarm-agents-harness-team"></a>

## jiuwenswarm/agents/harness/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261112_1405_stop-btn-stuck-after-skip](jiuwenswarm/B_20261112_1405_stop-btn-stuck-after-skip.md) | B | 集群模式跳过后停止按钮永久卡死：interrupt 收尾窗口护栏 | xiajing | 无独立 D：依据现场日志与轨迹定位，无独立设计文档；修复范围限定前端状态机护栏，并补后端判据不变量测试。 |
| [B_20261117_0452_team-attach-subscription-inflight](jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261121_1545_team-pause-teardown-admission-race](jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261121_1817_parked-team-busy-snapshot-reseed](jiuwenswarm/B_20261121_1817_parked-team-busy-snapshot-reseed.md) | B | 暂停后页面持续转圈：挂起团队忙闲快照读到内存名册残留 | zhanglongmin | 无独立 D：依据运行日志与逐跳代码核实定位，无独立设计文档；修复走 Core 既有公开契约，不修改 agent-core。 |
| [B_20261126_1045_ui-lang-over-yaml-zh](jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261130_1450_design-paused-follow-up](jiuwenswarm/channels/web/frontend/B_20261130_1450_design-paused-follow-up.md) | B | Design 暂停后追加消息，完成后画布仍只读 | Huang, Zeyu | 无独立 D：修复已有 Design 回合与画布编辑锁的状态衔接。 |
| [B_20261201_2100_turn-language-follows-query](jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_1029_team-mcp-round-auth](jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261208_0913_7871-team-stream-cleanup](jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_1446_team-pause-mailbox-round-fence](jiuwenswarm/B_20261208_1446_team-pause-mailbox-round-fence.md) | B | 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内 | zhanglongmin | 无独立 D：无独立设计文档；依据运行日志时间线与代码逐跳核实定位。围栏机制来源于 B_20261121_1545_team-pause-teardown-admission-race（e4ce18dedd），本次不改变其防误杀语义，仅补全围栏快照对"回合世界"的采集口径。 |
| [B_20261208_2127_enterprise-team-model-selection](jiuwenswarm/server/runtime/agent_adapter/B_20261208_2127_enterprise-team-model-selection.md) | B | 企业版 Team 模型选择被本地目录 restore 成幽灵模型 | zmingh | 无独立 D：无独立 D；修复分两半：网关侧见 agent-gateway 仓 B_20261208_2134（企业模型目录，前端拿到正确模板 UUID）；本仓承担服务端选择透传主体修复。 |
| [B_20261210_1112_config-string-boolean-boundaries](jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim](jiuwenswarm/server/B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim.md) | B | 企业版 swarmflow 人工审批挂起期 run 因租约缺失失联：Pod 回收（形态 1）/ route 漂移回复投错 Pod（形态 2），回复投递 not_active | taoliankuan123 | 无独立 D：根因来自 2026-12-19 tlk 集群日志实锤（审批回复 not_active）+ 代码全链路静态分析；2026-12-21 补充形态 2（route 漂移投错 Pod）实证——同一会话完整时间线取证（gateway route/reply/target-gone + agent-runtime reconcile stale→idle + agent-core 600s 超时）。2026-12-21 按方案 1（worker 侧 run 存活期主动续租）+ 方案 2（adapter 淘汰豁免接通 team_manager 注册表）实施修复：jiuwenswarm 分支 fix/agentserver-run-keepalive-release（run_keepalive 扫描循环 + team_manager.active_runtime_session_ids 聚合查询 + cleanup_session_adapter 豁免 + team_helpers 接入），agent-runtime 分支 fix/session-touch-agentserver-release（mTLS enforce 放行 agentserver 角色调 /api/session/touch）；未实施 pod_id 自钉与 route 亲和钉回（最小化取舍，若 touch 循环回归断链则形态 2 可能重现，依赖回归测试守住）。 |

<a id="module-jiuwenswarm-agents-swarm"></a>

## jiuwenswarm/agents/swarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261106_1132_organization-round-cleanup](jiuwenswarm/agents/swarm/B_20261106_1132_organization-round-cleanup.md) | B | 组织回合澄清等待、失败尝试与初次建卡取消的收尾修复 | “ZhangRan-Zora | 无独立 D：按 PR 9636 三条检视意见修复既有组织生命周期边界，无独立设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261130_1717_group-turn-member-mentions](jiuwenswarm/agents/swarm/B_20261130_1717_group-turn-member-mentions.md) | B | 群聊轮次校验放行合法群成员显式 @ 走 direct 路由 | weichenhao | 无独立 D：无独立 D：日常明确缺陷修复，对齐 S_02_colleague-swarmchat.md 与 group_role.md 允许群成员通过结构化 mentions 互相唤醒协作的既有契约，同时保持“仅用户消息可触发 Team Organization”的不变量。 |
| [B_20261202_1029_team-mcp-round-auth](jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261203_2247_policy-flags-per-message](jiuwenswarm/agents/swarm/B_20261203_2247_policy-flags-per-message.md) | B | 群聊策略 Rail 的委派与组织决策标志按群消息重置 | yuanyujie1993 | 无独立 D：局部缺陷修复。_deliver_pending_owner_answer 的 docstring 与委派拒绝语义本就按“当前消息”定义，修复只让标志的作用域与之一致，不改变契约。 |
| [B_20261214_1948_single-expert-pause-resume](jiuwenswarm/agents/swarm/B_20261214_1948_single-expert-pause-resume.md) | B | 单专家暂停后旧回合将群聊任务卡改为中断 | weichenhao | D-20261208-0953-swarmchat-subtask-control（非本仓或待定位） |
| [B_20261214_2013_expert-team-pause-publication](jiuwenswarm/agents/swarm/B_20261214_2013_expert-team-pause-publication.md) | B | 专家团暂停时进度回复误作最终交付 | weichenhao | D-20261208-0953-swarmchat-subtask-control（非本仓或待定位） |
| [B_20261215_1630_user-audio-reference-removal](jiuwenswarm/server/runtime/designer/B_20261215_1630_user-audio-reference-removal.md) | B | 设计模式上传参考音频后无法删除且 BGM 节点无法生成新音乐 | BarakeelFanseuKamhoua | 无独立 D：让用户参考音频与普通画布节点一样可删除，并在 BGM 节点有提示词时忽略全局上传音频捷径，沿用现有 user_references 元数据与参考节点重建契约，无独立设计文档。 |

<a id="module-jiuwenswarm-channels-cli"></a>

## jiuwenswarm/channels/cli

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261216_2042_extension-read-state-installed-paths](jiuwenswarm/channels/cli/B_20261216_2042_extension-read-state-installed-paths.md) | B | CLI 扩展 read_state 未校验 installed 元素类型导致后续 TypeError | xiaozou-second | 无独立 D：补全既有协议响应校验分支，不改变正常状态契约，无独立设计。 |

<a id="module-jiuwenswarm-channels-desktop"></a>

## jiuwenswarm/channels/desktop

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261119_1416_builtin-extension-discovery](jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261202_2305_desktop-export-zip-mime](jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |

<a id="module-jiuwenswarm-channels-desktop-electron"></a>

## jiuwenswarm/channels/desktop/electron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1634_desktop-app-permissions](jiuwenswarm/channels/desktop/electron/B_20261126_1634_desktop-app-permissions.md) | B | 桌面应用鼠标锁定与全屏权限 | kdgmpw | 无独立 D：局部修复以应用市场分端展示契约和网页版已有权限为依据。 |
| [B_20261201_1615_browser-download-filename](jiuwenswarm/channels/desktop/B_20261201_1615_browser-download-filename.md) | B | 内置浏览器下载记录显示实际保存名 | taozhenyu | 无独立 D：修正现有下载记录的名称展示，沿用 Electron 保存路径和下载记录 IPC 契约。 |
| [B_20261208_1357_browser-member-busy](jiuwenswarm/channels/desktop/B_20261208_1357_browser-member-busy.md) | B | 集群浏览器任务结束后成员页签持续忙碌 | ShowHsiang | 无独立 D：用户确认 issue 14233 现场分析后要求同步分支并修复，沿用现有生命周期及面板状态契约，无独立设计。 |

<a id="module-jiuwenswarm-channels-desktop-office_addins"></a>

## jiuwenswarm/channels/desktop/office_addins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261128_1728_addin-atomic-write](jiuwenswarm/channels/desktop/office_addins/B_20261128_1728_addin-atomic-write.md) | B | Office 加载项文件写入并发与占用失败 | openjiuwen_ai | 无独立 D：局部修复以仓库既有的唯一临时文件 + os.replace 原子写约定为依据，无独立设计。 |
| [B_20261201_1720_pane-borrows-desktop-login](jiuwenswarm/channels/web/B_20261201_1720_pane-borrows-desktop-login.md) | B | Office 侧边栏连接不带登录身份，登录送的免费模型不可选 | zhiwen | 无独立 D：网关按握手读取登录身份的既有约定不变；桌面本地服务在转发侧边栏握手时补上桌面窗口的登录。无独立设计文档，取舍记录在本文。 |

<a id="module-jiuwenswarm-channels-tui"></a>

## jiuwenswarm/channels/tui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261103_1451_hub-default-url-consistency](jiuwenswarm/channels/web/B_20261103_1451_hub-default-url-consistency.md) | B | Swarm Skills Hub 默认地址前后端/文档不一致导致回退域名不可达 | openjiuwen_ai | 无独立 D：纯默认值与文档文案对齐修复，无独立设计；后端默认值（hub_client.DEFAULT_HUB_BASE_URL）与 README 已是正确口径。 |

<a id="module-jiuwenswarm-channels-web"></a>

## jiuwenswarm/channels/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1146_chat-cold-load](jiuwenswarm/channels/web/B_20261031_1146_chat-cold-load.md) | B | 会话嵌套路由冷加载白屏修复 | kdgmpw | 无独立 D：对已有静态服务契约的局部修复，与 nginx 的资源别名保持兼容，无独立设计。 |
| [B_20261102_1104_cron-stable-model-selection](jiuwenswarm/channels/web/B_20261102_1104_cron-stable-model-selection.md) | B | 定时任务模型选择丢失稳定 ID 与执行失败报错不可见修复 | kdgmpw | 无独立 D：稳定选择契约（ModelPicker selection/onSelectionChange、CronJob.model_selection、 chat.error 去重窗口）均为既有实现，本次是 cron 抽屉这一旧契约调用方的迁移补接与 去重键缺维修复，无独立设计。 |
| [B_20261103_1112_raw-file-range-seek](jiuwenswarm/channels/web/B_20261103_1112_raw-file-range-seek.md) | B | /file-api/raw-file 不支持 Range 请求导致 design 模式视频预览进度条不可快进 | openjiuwen_ai | 无独立 D：根因与修法均为标准 HTTP 单区间 Range 语义（对齐 gateway 既有 serve_file_chunks 实现），无独立设计。 |
| [B_20261103_1451_hub-default-url-consistency](jiuwenswarm/channels/web/B_20261103_1451_hub-default-url-consistency.md) | B | Swarm Skills Hub 默认地址前后端/文档不一致导致回退域名不可达 | openjiuwen_ai | 无独立 D：纯默认值与文档文案对齐修复，无独立设计；后端默认值（hub_client.DEFAULT_HUB_BASE_URL）与 README 已是正确口径。 |
| [B_20261117_1019_skill-upload-temp-leak](jiuwenswarm/server/runtime/skill/B_20261117_1019_skill-upload-temp-leak.md) | B | 技能导入的两阶段上传临时目录永久残留 | mengliang0116 | 无独立 D：两阶段上传缺少文件生命周期归属，属实现缺陷的小范围修复，不引入新的架构设计；接口与生命周期契约记录在本文。 |
| [B_20261124_1943_personal-context-failure-detail](jiuwenswarm/server/B_20261124_1943_personal-context-failure-detail.md) | B | 个人知识空间采集失败只显示「采集失败」，无法定位失败阶段与失败文件 | openjiuwen_ai | 无独立 D：只修采集失败诊断信息的透出与展示，不改变采集调度、存储契约和授权流程；无独立设计。 |
| [B_20261126_2042_skill-panel-race-family](jiuwenswarm/channels/web/B_20261126_2042_skill-panel-race-family.md) | B | 技能面板过期回写与专家编辑入口断链修复 | gunner_beat | 无独立 D：对技能/专家面板既有交互契约的局部修复（请求-回写时序与 props 传递），无跨模块契约变化，无独立设计。 |
| [B_20261126_2214_skill-search-race-family](jiuwenswarm/channels/web/B_20261126_2214_skill-search-race-family.md) | B | 在线技能搜索竞态与预览反馈定时器修复 | gunner_beat | 无独立 D：对搜索/预览既有交互契约的局部修复（晚到响应丢弃与定时器互斥），无跨模块契约变化，无独立设计。 |
| [B_20261126_2347_proxy-download-partial-response](jiuwenswarm/channels/web/B_20261126_2347_proxy-download-partial-response.md) | B | 代理下载残响应粘包与 AgentOS 下载整包缓存修复 | gunner_beat | 无独立 D：对 /file-api 代理既有行为的局部修复（响应头写出后的失败处理与响应体转发方式），无跨模块契约变化，无独立设计。 |
| [B_20261201_1720_pane-borrows-desktop-login](jiuwenswarm/channels/web/B_20261201_1720_pane-borrows-desktop-login.md) | B | Office 侧边栏连接不带登录身份，登录送的免费模型不可选 | zhiwen | 无独立 D：网关按握手读取登录身份的既有约定不变；桌面本地服务在转发侧边栏握手时补上桌面窗口的登录。无独立设计文档，取舍记录在本文。 |
| [B_20261201_1756_startup-spinner-reduced-motion](jiuwenswarm/channels/web/B_20261201_1756_startup-spinner-reduced-motion.md) | B | 关闭 Windows 动画效果后启动加载圆圈停转 | Song Haoran | 无独立 D：沿用现有启动流程，修复首屏交接时的加载反馈。 |
| [B_20261202_1029_team-mcp-round-auth](jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261202_1118_system-plugin-version-confirm-contrast](jiuwenswarm/channels/web/B_20261202_1118_system-plugin-version-confirm-contrast.md) | B | 系统插件版本切换确认框在壁纸上难以辨认 | Song Haoran | 无独立 D：确认框沿用主题卡片色，只调整面板底色的透明度。 |
| [B_20261202_1458_plugin-settings-menu-cache](jiuwenswarm/channels/web/B_20261202_1458_plugin-settings-menu-cache.md) | B | 返回设置时插件菜单延迟出现 | Song Haoran | 无独立 D：沿用 S_18 设置目录契约，调整宿主前端持有目录的生命周期。 |
| [B_20261202_2305_desktop-export-zip-mime](jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| [B_20261204_0130_artifact-download-keyboard](jiuwenswarm/channels/web/B_20261204_0130_artifact-download-keyboard.md) | B | 产物列表下载按钮的键盘操作触发预览 | taozhenyu | 无独立 D：修复产物行的事件处理范围，沿用原生按钮动作和现有预览、下载流程。 |
| [B_20261208_1105_mcp-unbind-confirm-wording](jiuwenswarm/channels/web/B_20261208_1105_mcp-unbind-confirm-wording.md) | B | 自定义连接器解绑确认弹窗飞行中翻成卸载文案修复 | yuhaiquan | 无独立 D：沿用 2026-08-19 按钮矩阵既定语义（解绑=disconnect 可重连、断联态卸载=delete_custom 不可逆），仅修弹窗语义来源，无独立 D。 |
| [B_20261208_2038_user-backend-proxy-link-binding](jiuwenswarm/B_20261208_2038_user-backend-proxy-link-binding.md) | B | 企业版 user-backend 合入原样转发后转发请求报 NameError | yechenzhen | 无独立 D：两个已合入的改动在同一个函数上的合并缺陷，没有独立设计；原样转发的设计见 F_20261205_1817_user-backend-passthrough。 |
| [B_20261209_0843_revert-panel-and-request-errors](jiuwenswarm/channels/web/frontend/B_20261209_0843_revert-panel-and-request-errors.md) | B | 撤销面板的取消与入口、标点和原因的语言、请求错误码 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261210_1038_file-api-root-canonicalization](jiuwenswarm/channels/web/B_20261210_1038_file-api-root-canonicalization.md) | B | file-api allowlist 根未 canonical 化，数据目录非规范形态时 auto-harness/.organizations 全 403 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视 A-C5，后端棒）执行，无新增设计文档。 |
| [B_20261211_1843_webui-single-startup-splash](jiuwenswarm/channels/web/frontend/B_20261211_1843_webui-single-startup-splash.md) | B | WebUI 开场先于工作台配置，单次启动只选一个动画 | xiaoyao42 | 无独立 D：依据明确的网页开场时序和优先级要求修复，沿用现有清单与插件宿主，无独立设计。 |
| [B_20261214_1205_team-execution-events-indexed-store](jiuwenswarm/channels/web/B_20261214_1205_team-execution-events-indexed-store.md) | B | 团队成员执行事件去掉 300 全局截断并改为按成员索引存储 | weixin_44262710 | 无独立 D：修复团队成员执行事件全局 300 上限导致的工具调用计数不增反减缺陷，并将前端存储重构为按 id 与成员索引的结构（P0 + P1），不涉及前后端协议变更（P2 按需分页与虚拟化另行立项）。 |
| [B_20261214_2224_asset-import-staging-discard](jiuwenswarm/server/runtime/B_20261214_2224_asset-import-staging-discard.md) | B | 资产两阶段导入失败后暂存包残留到 TTL 才回收 | mengliang0116 | 无独立 D：修复方案由 issue 8399 给出并选定 discard 端点方向（方案 2），与技能上传既有回收链路（#6707 / f61f5ee23）同构，无独立设计文档。 |
| [B_20261217_1458_memory-portal-video-proxy](jiuwenswarm/channels/web/B_20261217_1458_memory-portal-video-proxy.md) | B | 同源 Portal 代理漏转发视频资源接口导致视频记忆入口隐藏 | ToNy_St4rk | 无独立 D：对现有同源 Portal 接入契约的局部修复，沿用 Memory 视频资源 HTTP 协议，无独立设计。 |
| [B_20261224_1746_enterprise-file-download-cookie-dead](jiuwenswarm/B_20261224_1746_enterprise-file-download-cookie-dead.md) | B | 企业版文件下载与预览纯靠登录 cookie，cookie 失效后 401 | zmingh | 无独立 D：用户面门禁凭据契约沿用 S_01（agent-gateway 仓）；续期与失效重登提示复用 managerAuthenticatedFetch 刷新通道与 F_20261203_1441 静默续期先例，本次为前端接线缺陷修复，未立独立 D。 |

<a id="module-jiuwenswarm-channels-web-frontend"></a>

## jiuwenswarm/channels/web/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261030_1250_org-snapshot-removes-mirrored-workers](jiuwenswarm/channels/web/frontend/B_20261030_1250_org-snapshot-removes-mirrored-workers.md) | B | 组织 UI 快照投影整表覆盖导致镜像 workflow worker 从成员面板消失 | xiajing | 无独立 D：对既有"快照完整替换"契约（跨 Team 切换不串数据）的成员级例外修复，属 F_20261027_1026 特性线的验证期 bugfix，无独立设计文档。 |
| [B_20261103_1112_raw-file-range-seek](jiuwenswarm/channels/web/B_20261103_1112_raw-file-range-seek.md) | B | /file-api/raw-file 不支持 Range 请求导致 design 模式视频预览进度条不可快进 | openjiuwen_ai | 无独立 D：根因与修法均为标准 HTTP 单区间 Range 语义（对齐 gateway 既有 serve_file_chunks 实现），无独立设计。 |
| [B_20261105_0941_app-stop-graceful-and-page-close](jiuwenswarm/extensions/app_market/app-stop-graceful-and-page-close.md) | B | 应用市场停止强杀跳过应用清理与页面关闭无感知 | kdgmpw | 无独立 D：修复依据既有契约（app-builder SKILL.md 的"应用负责优雅退出和会话清理、市场只终止进程"与扩展 README 的运行描述），无独立 D；新增契约已固化为 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md。 |
| [B_20261105_1500_start-completion-steals-view](jiuwenswarm/extensions/app_market/start-completion-steals-view.md) | B | 应用启动完成抢走用户后来切换的页面 | kdgmpw | 无独立 D：依据 S_01_app-market-browser-containers 与 S_02_app-market-stop-and-page-lifecycle 的“按稳定 app_id 复用页面、失败/停止不误关其他页面”契约；本次修复补充用户意图排序，无独立 D。 |
| [B_20261107_1505_6226-forwarding-replay](jiuwenswarm/server/supervisor/B_20261107_1505_6226-forwarding-replay.md) | B | 历史回放触发转发队列溢出及前端计时不收尾 | kdgmpw | 无独立 D：对现有有界转发及前端终态处理的小范围修复，无独立设计。 |
| [B_20261112_1405_stop-btn-stuck-after-skip](jiuwenswarm/B_20261112_1405_stop-btn-stuck-after-skip.md) | B | 集群模式跳过后停止按钮永久卡死：interrupt 收尾窗口护栏 | xiajing | 无独立 D：依据现场日志与轨迹定位，无独立设计文档；修复范围限定前端状态机护栏，并补后端判据不变量测试。 |
| [B_20261113_1416_cron-drawer-double-submit](jiuwenswarm/channels/web/frontend/B_20261113_1416_cron-drawer-double-submit.md) | B | 定时任务抽屉确认按钮无提交中防护，慢响应窗口内双击创建重复任务 | gunner_beat | 无独立 D：交互层缺陷修复，复用同仓库 HeartbeatPanel 既有 submitting 机制，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261116_1652_cli-auth-effect-loop](jiuwenswarm/channels/web/B_20261116_1652_cli-auth-effect-loop.md) | B | CLI MCP 授权因父级重渲染重复开窗和请求 | TwZhang | 无独立 D：用户明确授权修复现有 CLI 授权生命周期缺陷，无独立设计。 |
| [B_20261116_1701_my-plugin-installed-only](jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261117_1522_team-plan-toggle-lock](jiuwenswarm/B_20261117_1522_team-plan-toggle-lock.md) | B | 集群会话计划模式开关是假开关：建队后冻结并让位动态工作流 | chenchunzhou | 无独立 D：由 issue 6361 现象逆向定位，无独立设计文档；方案与取舍记录在 OpenSpec 变更 issue-6361-team-plan-toggle-lock 的 proposal/design/specs，修复范围限定 Web 前端开关闸门与提示文案。 |
| [B_20261117_2001_deferred-memory-failure](jiuwenswarm/agents/harness/common/rails/B_20261117_2001_deferred-memory-failure.md) | B | 延迟调用记忆工具时传播失败状态 | ToNy_St4rk | 无独立 D：修复 Issue 6151 和 7320 中已有工具结果契约的状态传播，无独立设计。 |
| [B_20261118_0611_session-mode-switch-retry-and-draft](jiuwenswarm/channels/web/B_20261118_0611_session-mode-switch-retry-and-draft.md) | B | Web 会话内模式切换：重试遇忙核对模式，失败不清空已选技能 | Yanqing-Shi | 无独立 D：共享会话检视（2026-11-17）的两个 P2 问题；实现见 F_20261116_1710_web-session-mode-switch，无独立 D。 |
| [B_20261118_1055_worker-close-after-final-error](jiuwenswarm/channels/web/frontend/B_20261118_1055_worker-close-after-final-error.md) | B | 任务正常收尾后 worker 关闭被渲染为对话错误 | openjiuwen_ai | 无独立 D：只在 Web 前端区分「本轮已收尾」与「处理中失败」，不改 supervisor/gateway 的错误码与生命周期协议；无独立设计。 |
| [B_20261118_1527_session-delete-plan-runtime](jiuwenswarm/channels/web/frontend/B_20261118_1527_session-delete-plan-runtime.md) | B | 侧边栏删除会话漏清 planStore runtime，Plan 模式状态在内存永久残留 | gunner_beat | 无独立 D：会话生命周期清理的一致性补齐，复用 usePlanStore 既有 removeRuntime，无独立设计文档。缺陷检视清单 |
| [B_20261119_1039_video-memory-submit-pending](jiuwenswarm/channels/web/frontend/B_20261119_1039_video-memory-submit-pending.md) | B | 视频记忆任务 pending 导致提交工具持续执行中 | ToNy_St4rk | 无独立 D：现有工具结果状态的局部修复，无独立设计。 |
| [B_20261119_1150_chat-terminal-reasoning-close](jiuwenswarm/channels/web/frontend/B_20261119_1150_chat-terminal-reasoning-close.md) | B | 消息出错后思考段不收口，「思考中…」永久转圈直到下次发消息 | gunner_beat | 无独立 D：交互层缺陷修复，复用同文件 chat.processing_status(false) 分支已有的「终态兜底收口」口径（幂等空操作），无独立设计文档。 |
| [B_20261121_1529_skill-install-toast-display-name-width](jiuwenswarm/channels/web/frontend/B_20261121_1529_skill-install-toast-display-name-width.md) | B | 技能安装成功提示显示英文 slug 与提示条固定过宽修复 | yuhaiquan | 无独立 D：由 issue |
| [B_20261125_0115_cron-pin-sidebar-blackhole](jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |
| [B_20261125_1146_design-shared-path-regressions](jiuwenswarm/channels/web/B_20261125_1146_design-shared-path-regressions.md) | B | Design 公共路径历史回归防护 | Huang, Zeyu | 无独立 D：依据历史 issue 和当前公共路径契约补回归测试，无独立设计方案；不重构产品代码。 |
| [B_20261125_1157_chat-session-viewport-restore](jiuwenswarm/channels/web/frontend/B_20261125_1157_chat-session-viewport-restore.md) | B | 跨主导航返回会话时恢复阅读位置 | taozhenyu | 无独立 D：局部体验缺陷修复，沿用现有虚拟时间线和会话滚动恢复契约，无独立设计文档。 |
| [B_20261126_1221_team-file-card-duplicate](jiuwenswarm/channels/web/frontend/B_20261126_1221_team-file-card-duplicate.md) | B | 团队模式 chat.file 二次投递使文件卡片重复渲染为两张 | chen hui | 无独立 D：事件时序契约缺陷修复，无独立 D；依据前端 team-leader 消息按 teamStream.requestId 关联的既有契约与各事件处理器的去重守卫约定。 |
| [B_20261126_1420_channel-settings-failure-feedback](jiuwenswarm/channels/web/frontend/B_20261126_1420_channel-settings-failure-feedback.md) | B | 渠道设置页保存/加载失败反馈缺失——保存失败零提示、单渠道加载失败整列表永久骨架 | gunner_beat | 无独立 D：交互反馈层缺陷修复，复用 FormDialog 既有 status 插槽与骨架/横幅/toast 三层反馈位，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261126_1628_upload-doc-block-auto-title](jiuwenswarm/B_20261126_1628_upload-doc-block-auto-title.md) | B | 会话自动标题被【上传文档】协议块污染 | whds5279 | 无独立 D：修复既有标题生成与上传协议块注入的跨层契约冲突，不引入新方案。 |
| [B_20261126_1750_source-skill-display-name-ledger](jiuwenswarm/server/runtime/skill/B_20261126_1750_source-skill-display-name-ledger.md) | B | 企业源技能广场改名后账本 display_name 冻结及前后端展示优先级不一致 | meizi6 | 无独立 D：线上缺陷（Issue |
| [B_20261126_1940_enterprise-agent-switch-route](jiuwenswarm/channels/web/B_20261126_1940_enterprise-agent-switch-route.md) | B | Open a new conversation after an enterprise Agent switch | linda | 无独立 D：Minimal fix explicitly approved in the task; no separate design document. |
| [B_20261126_2000_agent-mgmt-confirm-dialog-i18n](jiuwenswarm/channels/web/frontend/B_20261126_2000_agent-mgmt-confirm-dialog-i18n.md) | B | 专家团卸载与专家删除确认框原生 window.confirm 按钮文案无法随应用 i18n 切换 | whds5279 | 无独立 D：交互层缺陷修复，复用既有 ConfirmDialog 组件与 agentManagement.confirm / common.cancel\|confirm\|loading 文案契约，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261126_2208_application-menu-slot-flicker](jiuwenswarm/extensions_v2/B_20261126_2208_application-menu-slot-flicker.md) | B | 左侧导航栏 application.menu 槽位切换会话时入口闪烁 | kusanagima | 无独立 D：依据 GitCode issue |
| [B_20261127_1143_chat-reply-loss](jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1515_restore-chat-error-indicator](jiuwenswarm/channels/web/frontend/B_20261127_1515_restore-chat-error-indicator.md) | B | 恢复失败轮次的会话侧栏错误标记 | lizhiyuan | 无独立 D：复用现有 chat.error 事件和侧栏失败状态，修复历史恢复遗漏。 |
| [B_20261127_1547_webui-slot-capacity](extensions/B_20261127_1547_webui-slot-capacity.md) | B | WebUI 槽位容量与投递回滚修复 | kusanagima | 无独立 D：基于现有 WebUI 槽位和投递契约的缺陷修复，无独立设计文档。 |
| [B_20261128_0922_external-cli-switch-save-loading](jiuwenswarm/channels/web/frontend/B_20261128_0922_external-cli-switch-save-loading.md) | B | 三方 CLI agent 开关保存往返期间仅置灰无处理中反馈，被读成状态延迟 | yuhaiquan | 无独立 D：由 GitCode issue |
| [B_20261128_0955_local-app-delete-safeguards](jiuwenswarm/extensions/app_market/B_20261128_0955_local-app-delete-safeguards.md) | B | 本地应用删除确认、目录保护与清理反馈 | kdgmpw | 无独立 D：在允许删除本地应用目录之后收紧同一删除路径的确认与保护条件，沿用 S_03 契约，无独立设计。 |
| [B_20261128_1027_skill-graph-disabled-state](jiuwenswarm/channels/web/frontend/B_20261128_1027_skill-graph-disabled-state.md) | B | 技能图谱开关关闭时的页面误报 | lin-xiaoyu | 无独立 D：按现有编排开关和技能检索状态契约修复 Web 消费方。 |
| [B_20261128_1406_system-plugin-zip-confirmation](jiuwenswarm/extensions_v2/B_20261128_1406_system-plugin-zip-confirmation.md) | B | 上传系统插件 ZIP 时缺少多插件开启提醒 | lizhiyuan | 无独立 D：沿用插件广场已有的启用状态判断与确认弹窗，在上传入口补齐同一交互。 |
| [B_20261128_1430_webui-filetree-stale-receipt](extensions/B_20261128_1430_webui-filetree-stale-receipt.md) | B | WebUI FileTree 帧先于回执到达导致 stale 误报与状态机加固 | kusanagima | 无独立 D：基于现有 WebUI 组件交互与渲染帧契约的缺陷修复，无独立设计文档。 |
| [B_20261128_1659_team-sidebar-spin-idle-sync](jiuwenswarm/channels/web/frontend/B_20261128_1659_team-sidebar-spin-idle-sync.md) | B | 专家团结束后侧栏空转——metadata idle 强制灭本地处理中灯 | zhangxiangyu52 | 无独立 D：事件丢帧 / 守卫过严导致的运行态校正缺口修复，无独立 D；依据既有 session.get_metadata 运行态校正与 chat.processing_status 终态契约。 |
| [B_20261130_0936_free-model-campaign-error-display](jiuwenswarm/channels/web/frontend/B_20261130_0936_free-model-campaign-error-display.md) | B | 免费模型配置获取失败被误报为“活动已结束”——四态横幅与错误分类修复 | weixin_44262710 | 无独立 D：前端展示层缺陷修复，复用现有免费模型横幅、authStore 与模型选择器；无独立设计文档。社区 issue |
| [B_20261130_1225_team-worker-interruption](jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261130_1450_design-paused-follow-up](jiuwenswarm/channels/web/frontend/B_20261130_1450_design-paused-follow-up.md) | B | Design 暂停后追加消息，完成后画布仍只读 | Huang, Zeyu | 无独立 D：修复已有 Design 回合与画布编辑锁的状态衔接。 |
| [B_20261130_1519_app-publish-version-authority](jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| [B_20261130_2109_worker-failure-history](jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261130_2154_goal-stream-terminal-busy](jiuwenswarm/B_20261130_2154_goal-stream-terminal-busy.md) | B | Web 单 Agent Goal 已完成但输入区仍显示执行中 | lizhiyuan | 无独立 D：本次为既有 Web Goal 流状态机的竞态修复，沿用 goal.updated、chat.processing_status、request_id 与 metadata settle barrier 的现有契约，无独立设计文档。 |
| [B_20261201_1009_approval-resume-session-input](jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |
| [B_20261201_1423_launcher-composer-overlap](jiuwenswarm/channels/web/frontend/B_20261201_1423_launcher-composer-overlap.md) | B | 应用形态悬浮启动器遮挡会话输入框的发送按钮与模型选择器 | weixin_44262710 | 无独立 D：复用悬浮启动器既有的视口约束与拖动持久化契约，新增基于控件自标记的角位避让，不改拖动位置语义。 |
| [B_20261201_1918_iframe-bridge-session-isolation](jiuwenswarm/channels/web/frontend/B_20261201_1918_iframe-bridge-session-isolation.md) | B | 插件桥接来源校验及轨迹选择会话隔离修复 | wangcan103 | 无独立 D：根据用户确认的四条检视意见修复现有宿主集成，无独立设计文档。 |
| [B_20261202_1139_composer-model-name-overflow](jiuwenswarm/channels/web/frontend/B_20261202_1139_composer-model-name-overflow.md) | B | 过长模型名称撑破输入框操作行并挤压发送按钮 | weixin_44262710 | 无独立 D：纯前端弹性布局缺陷修复，约束模型选择器宽度并固定图标按钮尺寸，不新增组件或状态。 |
| [B_20261202_1208_todo-progress-stuck](jiuwenswarm/channels/web/frontend/B_20261202_1208_todo-progress-stuck.md) | B | 对话结束后右侧「最近任务」进度条永久旋转：todo 终态无收敛写入点 | ZHANgPP_ | 无独立 D：依据会话轨迹（history.jsonl）、gateway 日志与前端源码定位；修复范围限定前端 todo 终态收敛与渲染门控。 |
| [B_20261202_1530_session-error-lifecycle](jiuwenswarm/channels/web/frontend/B_20261202_1530_session-error-lifecycle.md) | B | 会话条目红叹号在任务成功收尾后不消失——会话级错误的四处收尾清理修复 | gunner_beat | 无独立 D：前端展示层缺陷修复，复用现有 setSessionError / sidebar indicator 数据链；无独立设计文档。 |
| [B_20261202_1702_macos-git-availability](jiuwenswarm/server/runtime/session/B_20261202_1702_macos-git-availability.md) | B | 修复 macOS 项目 Git 不可用时的分支名误报 | kdgmpw | 无独立 D：修复现有项目 Git 接口的错误归类，沿用项目与会话管理文档定义的 Git 状态。 |
| [B_20261202_1811_team-turn-end-history-replay-timeline](jiuwenswarm/channels/web/frontend/B_20261202_1811_team-turn-end-history-replay-timeline.md) | B | 集群轮末历史回放抹掉实时 team 成员消息时间线 | weixin_44262710 | 无独立 D：前端历史回放合并策略修复，复用现有 team 消息形态与 history 恢复路径，无独立设计文档。 |
| [B_20261203_0854_team-reply-history](jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261203_1615_team-round-status-owner](jiuwenswarm/channels/web/frontend/B_20261203_1615_team-round-status-owner.md) | B | Team 终态恢复与下一轮状态归属修复 | 刘瑜 | 无独立 D：修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。 |
| [B_20261204_0252_group-chat-mention-caret](jiuwenswarm/channels/web/frontend/B_20261204_0252_group-chat-mention-caret.md) | B | 群聊在草稿中间 @ 成员时忽略光标 | taozhenyu | 无独立 D：群聊草稿的局部交互修正，沿用现有成员提及与发送契约。 |
| [B_20261207_1500_updater-config-single-source](jiuwenswarm/common/B_20261207_1500_updater-config-single-source.md) | B | 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂） | zhuxiangju | 无独立 D：常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。 |
| [B_20261208_0917_design-landing-model-validation-draft](jiuwenswarm/channels/web/frontend/B_20261208_0917_design-landing-model-validation-draft.md) | B | 设计欢迎页在模型校验期间丢失编辑 | xiaoxd16 | 无独立 D：修复沿用设计欢迎页首条提示一次提交的既有交互约定。 |
| [B_20261208_1109_skill-card-export-entry](jiuwenswarm/channels/web/frontend/B_20261208_1109_skill-card-export-entry.md) | B | 「我的技能」卡片缺少导出入口（仅详情页可导出） | zhuxiangju | 无独立 D：常规前端缺陷修复，复用既有统一资产导出（assets.export）与详情页菜单约定，无独立 D 文档。 |
| [B_20261209_0915_queue-edit-draft-skills](jiuwenswarm/channels/web/frontend/B_20261209_0915_queue-edit-draft-skills.md) | B | 编辑排队任务后下一条消息携带旧草稿技能 | xiaoxd16 | 无独立 D：队列编辑恢复任务正文及原有技能标签，附件仍须经确认舍弃。 |
| [B_20261209_0945_web-request-id-collision](jiuwenswarm/channels/web/frontend/B_20261209_0945_web-request-id-collision.md) | B | Web 多页面并发请求 ID 撞号导致 session.get_metadata 被拒、模式误显示为单 Agent | zhuxiangju | 无独立 D：常规前端缺陷修复，不改变请求 ID 的使用契约（仍以 req_ 开头的不透明字符串），无独立 D 文档。 |
| [B_20261209_1046_background-output-phase](jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |
| [B_20261209_1555_mcp-connect-flow-single-flight](jiuwenswarm/channels/web/frontend/B_20261209_1555_mcp-connect-flow-single-flight.md) | B | MCP 连接续跑流程无并发守卫，两条 connectNext 链交错静默漏连 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 首项 B-M8）执行，无新增设计文档。 |
| [B_20261210_0905_spreadsheet-scatter-x-axis](jiuwenswarm/channels/web/frontend/B_20261210_0905_spreadsheet-scatter-x-axis.md) | B | 工作簿预览把散点图的 X 值画成等距分类 | xiaoxd16 | 无独立 D：沿用工作簿预览对已有散点图的支持，按文件记录的坐标和绘图样式还原数据。 |
| [B_20261211_1800_webui-versions-and-disabled-reload](jiuwenswarm/extensions_v2/B_20261211_1800_webui-versions-and-disabled-reload.md) | B | WebUI 插件版本读取与禁用后的重载 | xiaoyao42 | 无独立 D：修复既有 V2 插件发布与重载行为，沿用 S_02 包管理协议，无独立设计。 |
| [B_20261211_1843_webui-single-startup-splash](jiuwenswarm/channels/web/frontend/B_20261211_1843_webui-single-startup-splash.md) | B | WebUI 开场先于工作台配置，单次启动只选一个动画 | xiaoyao42 | 无独立 D：依据明确的网页开场时序和优先级要求修复，沿用现有清单与插件宿主，无独立设计。 |
| [B_20261214_1138_skill-tooltip-stale-lifecycle](jiuwenswarm/channels/web/frontend/B_20261214_1138_skill-tooltip-stale-lifecycle.md) | B | 悬停中卸载的合成按钮把 fixed tooltip 永久留在屏幕上 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 B-L9②）执行，无新增设计文档。 |
| [B_20261214_1525_calendar-modal-month-reset](jiuwenswarm/channels/web/frontend/B_20261214_1525_calendar-modal-month-reset.md) | B | 日期范围日历翻月后关闭再打开不回当前月，翻页状态跨开关残留 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 B-L9④）执行，无新增设计文档。 |
| [B_20261214_2030_trajectory_window_integration](jiuwenswarm/observability/B_20261214_2030_trajectory_window_integration.md) | B | #2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重 | zhanglongmin | 无独立 D：本文记录 JiuwenSwarm 会话回收接入、SQLite 消息去重和待验证项。 |
| [B_20261214_2132_connector-connect-failure-visibility](jiuwenswarm/channels/web/frontend/B_20261214_2132_connector-connect-failure-visibility.md) | B | 连接器连接失败可见化三连修复（失败红提示/探测期卡片可见/失败态不被刷新冲掉） | joker320 | 无独立 D：对齐 install() 既有失败态约定与后端 connect_failed 响应契约的局部修复。 |
| [B_20261215_0852_connector-detail-cache-after-save](jiuwenswarm/channels/web/frontend/B_20261215_0852_connector-detail-cache-after-save.md) | B | 自定义连接器保存后 detail 缓存不失效，详情页与编辑表单回填旧值 | joker320 | 无独立 D：补齐 invalidateDetail 注释既有操作清单在 registerCustom 的漏调，无独立设计。 |
| [B_20261215_1436_agent-group-connector-install](jiuwenswarm/server/runtime/B_20261215_1436_agent-group-connector-install.md) | B | 专家团成员缺少连接器时导入仍显示已安装 | weichenhao | 无独立 D：依据 GitCode 8164 号工单修复既有导入与安装流程。 |
| [B_20261215_1612_connector-edit-success-toast](jiuwenswarm/channels/web/frontend/B_20261215_1612_connector-edit-success-toast.md) | B | 自定义连接器编辑保存成功 Toast 恒提示"已创建成功"，文案不分编辑/创建场景 | joker320 | 无独立 D：对齐 successKey 常量表既有分场景 i18n 文案键惯例的局部修复，无独立设计。 |
| [B_20261215_1940_connector-register-connect-background](jiuwenswarm/channels/web/frontend/B_20261215_1940_connector-register-connect-background.md) | B | 连接器保存同步等待 connect 阻塞界面，感知"保存不起" | joker320 | 无独立 D：复用 connect() 既有状态机把 registerCustom 的自动连接后台化的局部修复，无独立设计。 |
| [B_20261216_1506_skill-detail-limit](jiuwenswarm/server/runtime/marketplace/B_20261216_1506_skill-detail-limit.md) | B | Skill 发布时缺少 SkillHub 具体上传错误的中英文提示 | waunlee | 无独立 D：发布记录新增可选的错误原因和参数，复用现有发布流程与网页语言包。 |
| [B_20261217_1159_permission-switch-silent-failure](jiuwenswarm/B_20261217_1159_permission-switch-silent-failure.md) | B | Web 权限档位切换静默失败无反馈、提交失败后乐观档位残留 | GYHHelloworld | 无独立 D：无独立 D；会话权限档（permission_selection）契约沿用 12-14 会话权限档隔离提交的既有设计，本修复不改契约只补失败反馈与显示回滚。 |
| [B_20261217_1343_jiuwenmate-placeholder-model-hint](B_20261217_1343_jiuwenmate-placeholder-model-hint.md) | B | 小九模型选择器静默丢弃未生效模型连接（占位 api_key 命中黑名单无引导） | ZHANgPP_ | 无独立 D：目录静默过滤契约（holes 保位 + name#index 寻址）不变的局部修复，仅透出被丢弃条目。 |
| [B_20261217_2012_expert-plaza-search](jiuwenswarm/channels/web/frontend/B_20261217_2012_expert-plaza-search.md) | B | 专家广场按关键词搜索时混入无关的已安装专家 | dingchi | 无独立 D：修复现有广场搜索与个人目录的展示边界，沿用 agent_templates.list 契约，无独立设计。 |
| [B_20261225_1700_enterprise-preset-name-conflict](jiuwenswarm/server/runtime/mcp/B_20261225_1700_enterprise-preset-name-conflict.md) | B | 企业版预置连接器与广场/自定义同名后运行时身份冲突 | meizi6 | 无独立 D：依据企业连接器整体设计中运行时身份为 mcp.servers[].name 的约定，以及 GitCode issue 8876 的已确认处理规则；无独立 D 文档。 |
| [B_20261228_0852_icon-button-accessible-names](jiuwenswarm/channels/web/frontend/B_20261228_0852_icon-button-accessible-names.md) | B | 聊天区图标按钮缺少可访问名称 | xiaozouwyx | 无独立 D：仅补 aria-label 属性与回归用例，不改交互、布局或状态逻辑。 |
| [B_20261228_0903_model-settings-placeholder-badge](jiuwenswarm/channels/web/frontend/B_20261228_0903_model-settings-placeholder-badge.md) | B | 设置→模型 占位或不可用连接缺少行内警示 | xiaozouwyx | 无独立 D：复用 jiuwenmate 目录已落地的不可用分类（placeholder/incomplete/invalid），仅把分类抽到 common 并在 models.list 透出，前端按 reason 渲染徽章。 |
| [B_20261228_1749_enterprise-expert-chat-create-skill](jiuwenswarm/channels/web/frontend/B_20261228_1749_enterprise-expert-chat-create-skill.md) | B | 企业版聊天创建专家预选了不存在的内置总目录技能 | whds5279 | 无独立 D：前端入口预选技能与会话模式的局部修复，无独立设计。 |
| [B_20261229_1155_enterprise-agent-picker](jiuwenswarm/channels/web/frontend/B_20261229_1155_enterprise-agent-picker.md) | B | 企业版历史会话的 Agent 选择页无法滚动到列表末尾 | yandong1109 | 无独立 D：企业版历史会话选择页的局部修复，沿用原有身份匹配和跳转规则，无独立设计。 |
| [B_20261231_1025_heartbeat-interval-input-draft](jiuwenswarm/channels/web/frontend/B_20261231_1025_heartbeat-interval-input-draft.md) | B | 心跳间隔输入清空后回填最小值导致输入拼接，非整数草稿被静默改写 | mengliang0116 | 无独立 D：纯前端交互缺陷修复，沿用 HeartbeatPanel 既有表单值与提交门禁，无独立 D。社区 issue 与修复 PR 为事实源：GitCode issue |

<a id="module-jiuwenswarm-channels-web-frontend-src"></a>

## jiuwenswarm/channels/web/frontend/src

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261215_1242_prefer-system-ui-font](jiuwenswarm/channels/web/frontend/B_20261215_1242_prefer-system-ui-font.md) | B | 界面字体改为系统 UI 优先并移除全局负字距 | yuhaiquan | 无独立 D：按外部字体显示优化提案与 WorkBuddy 同机对比结论直接实施，无独立设计文档；取舍决策记录于正文。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components"></a>

## jiuwenswarm/channels/web/frontend/src/components

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |
| [B_20261130_1120_agent-uninstall-confirm](jiuwenswarm/channels/web/frontend/B_20261130_1120_agent-uninstall-confirm.md) | B | 专家详情页卸载缺二次确认 | gunner_beat | 无独立 D：对既有确认弹窗契约的局部补齐（卸载入口对齐既有确认模式），无跨模块契约变化，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel-index-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AppMarketPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ArtifactsPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0806_xlsx-preview-timezone](jiuwenswarm/channels/web/frontend/B_20261202_0806_xlsx-preview-timezone.md) | B | XLSX 产物预览保留工作簿中的日期时间 | taozhenyu | 无独立 D：XLSX 预览中日期序列的局部格式化修复，沿用现有预览入口和工作簿格式。 |
| [B_20261213_0921_json-preview-number-literals](jiuwenswarm/channels/web/frontend/B_20261213_0921_json-preview-number-literals.md) | B | 成果和文件预览保留 JSON 中的原始数字 | xiaoxd16 | 无独立 D：沿用已有 JSON 缩进、JSON Lines 数组预览和复制行为，保留源文件中的数字。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ChatPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/ChatPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1120_rea-assigned-issue-closure](jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261201_1627_skill-description-scalar-coercion](jiuwenswarm/server/B_20261201_1627_skill-description-scalar-coercion.md) | B | 技能 description 为 YAML 对象时前端渲染崩溃 | gunner_beat | 无独立 D：对 SKILL.md frontmatter 解析契约的坏数据防御补齐，无跨模块契约变化，无独立设计。 |
| [B_20261202_1126_file-size-unit-carry-residual](jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ConnectorMarket"></a>

## jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |
| [B_20261130_1129_plugin-uninstall-confirm-busy](jiuwenswarm/channels/web/frontend/B_20261130_1129_plugin-uninstall-confirm-busy.md) | B | 插件卸载确认弹窗飞行中可重复提交 | gunner_beat | 无独立 D：对既有确认弹窗契约的局部补齐（busy 透传对齐 MCP 详情页同款），无跨模块契约变化，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-CronPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/CronPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1753_cron-expression-tab-draft](jiuwenswarm/channels/web/frontend/B_20261201_1753_cron-expression-tab-draft.md) | B | 定时任务切换执行计划标签时恢复手写 Cron 表达式 | taozhenyu | 无独立 D：补齐执行计划编辑器的标签页草稿行为，沿用已有表单和调度协议。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-DesktopBrowserPane"></a>

## jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |
| [B_20261208_1357_browser-member-busy](jiuwenswarm/channels/desktop/B_20261208_1357_browser-member-busy.md) | B | 集群浏览器任务结束后成员页签持续忙碌 | ShowHsiang | 无独立 D：用户确认 issue 14233 现场分析后要求同步分支并修复，沿用现有生命周期及面板状态契约，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-InteractionSlot"></a>

## jiuwenswarm/channels/web/frontend/src/components/InteractionSlot

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-PersonalContext-AddContentDrawer-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-SkillGraphPanel-index-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-SkillPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/SkillPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261121_1529_skill-install-toast-display-name-width](jiuwenswarm/channels/web/frontend/B_20261121_1529_skill-install-toast-display-name-width.md) | B | 技能安装成功提示显示英文 slug 与提示条固定过宽修复 | yuhaiquan | 无独立 D：由 issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-UpdatePanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/UpdatePanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowGraphView-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowTreeView-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ui-EntityHeader"></a>

## jiuwenswarm/channels/web/frontend/src/components/ui/EntityHeader

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261120_1024_entity-header-tag-overflow](jiuwenswarm/channels/web/frontend/B_20261120_1024_entity-header-tag-overflow.md) | B | 实体头部标签溢出处理 | 待确认 | 无独立 D：按用户确认的 jiuwenclaw 修复方案迁入同源缺陷修复，无独立设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-designer"></a>

## jiuwenswarm/channels/web/frontend/src/features/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261210_1507_compose-audio-edges](jiuwenswarm/server/runtime/designer/B_20261210_1507_compose-audio-edges.md) | B | 修复断开音乐连线后成片仍混入 BGM | 一个不留意 | 无独立 D：用户明确要求以当前连边作为所有音乐来源参与成片的唯一拓扑依据，直接修复 Issue 8081，无独立设计。 |
| [B_20261214_0918_designer-mention-scroll](jiuwenswarm/channels/web/frontend/B_20261214_0918_designer-mention-scroll.md) | B | 设计模式使用方向键时保持高亮素材可见 | xiaoxd16 | 无独立 D：恢复现有键盘选择的可见性，沿用素材过滤、排序、数量上限和插入规则。 |
| [B_20261214_1545_bgm-fallback-warning](jiuwenswarm/server/runtime/design/B_20261214_1545_bgm-fallback-warning.md) | B | BGM 生成失败后画布静默无提示，run 仍报 completed | BarakeelFanseuKamhoua | .agents/agent-docs/specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md（非本仓或待定位） |
| [B_20261215_1021_design-audio-preview-rerun-playback](jiuwenswarm/channels/web/frontend/B_20261215_1021_design-audio-preview-rerun-playback.md) | B | 设计模式音频预览：重跑换源时丢失播放点击或误恢复播放 | BarakeelFanseuKamhoua | 无独立 D：只调整媒体节点缓存键状态机和音频预览播放意图的清理时机，不改动画布布局、节点生成链路和互斥播放仲裁。 |
| [B_20261215_1630_user-audio-reference-removal](jiuwenswarm/server/runtime/designer/B_20261215_1630_user-audio-reference-removal.md) | B | 设计模式上传参考音频后无法删除且 BGM 节点无法生成新音乐 | BarakeelFanseuKamhoua | 无独立 D：让用户参考音频与普通画布节点一样可删除，并在 BGM 节点有提示词时忽略全局上传音频捷径，沿用现有 user_references 元数据与参考节点重建契约，无独立设计文档。 |
| [B_20261222_1534_designer-chat-drafts](jiuwenswarm/channels/web/frontend/B_20261222_1534_designer-chat-drafts.md) | B | Keep unsent Designer chat drafts with their canvas session | BarakeelFanseuKamhoua | 无独立 D：Reuse the existing in-memory chat session lifecycle. |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-designer-components"></a>

## jiuwenswarm/channels/web/frontend/src/features/designer/components

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-groupChat"></a>

## jiuwenswarm/channels/web/frontend/src/features/groupChat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-reaSetup"></a>

## jiuwenswarm/channels/web/frontend/src/features/reaSetup

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261127_1021_rea-offline-cancel-recovery](jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1718_rea-live-mcp-availability](jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1120_rea-assigned-issue-closure](jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-rsi"></a>

## jiuwenswarm/channels/web/frontend/src/features/rsi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261114_1302_terminal-metrics-and-model-errors](jiuwenswarm/agents/harness/common/rsi/B_20261114_1302_terminal-metrics-and-model-errors.md) | B | RSI 终态统计、侧栏运行态和论文模型错误修复 | l_x_d | 无独立 D：按用户确认修复现有行为及 Issue 6558、6539、6532，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-sessionAssets"></a>

## jiuwenswarm/channels/web/frontend/src/features/sessionAssets

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1036_asset-mention-email-boundary](jiuwenswarm/channels/web/B_20261126_1036_asset-mention-email-boundary.md) | B | 素材 @ 引用在邮箱地址中误匹配 | openjiuwen_ai | 无独立 D：前端文本解析边界缺陷，无独立设计方案，按 Issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261112_1716_affinity-status-read](jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings-modules-models"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings/modules/models

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261116_1636_custom-model-reasoning-policy](jiuwenswarm/channels/web/frontend/B_20261116_1636_custom-model-reasoning-policy.md) | B | 自定义模型误展示推理配置修复 | lizhiyuan | 无独立 D：用户已确认的既有设置页能力边界收敛；不新增模型发现或跨仓接口，属于局部回归修复。 |
| [B_20261117_1727_model-output-token-limit](jiuwenswarm/channels/web/frontend/B_20261117_1727_model-output-token-limit.md) | B | 模型单次最大输出配置修复 | lizhiyuan | 无独立 D：用户在本轮会话确认的模型设置范围调整，未形成独立设计文档。 |
| [B_20261201_1510_free-model-quota-label](jiuwenswarm/channels/web/B_20261201_1510_free-model-quota-label.md) | B | 免费模型额度标签写明为剩余额度 | weixin_44262710 | 无独立 D：仅修正现有免费模型卡片的额度文案歧义，不涉及新契约，无独立设计。 |
| [B_20261201_1617_free-model-quota-refresh-text](jiuwenswarm/B_20261201_1617_free-model-quota-refresh-text.md) | B | 免费模型卡片写死“每周一8点刷新”，与后端每日刷新策略不符 | weixin_44262710 | 无独立 D：恢复已约定的“按额度接口 reset_period/reset_at 展示刷新节奏”契约，仅改前端展示，不调整后端额度策略。 |
| [B_20261207_1055_models-group-default-feedback](jiuwenswarm/channels/web/frontend/B_20261207_1055_models-group-default-feedback.md) | B | 模型组设为默认保存失败静默吞与保存后目录刷新竞态 | gunner_beat | 无独立 D：对既有模型设置保存链路的局部缺陷修复（失败反馈就近可见 + 刷新守卫对齐 loadModels 既有模式），无跨模块契约变化，无独立设计。 |
| [B_20261209_1758_realtime-config-validation](jiuwenswarm/channels/web/frontend/B_20261209_1758_realtime-config-validation.md) | B | 实时全双工配置在保存前显示重名和必填校验 | yzdnh123 | 无独立 D：按用户要求沿用配置界面的 Form 字段错误，不另建报错系统。 |
| [B_20261214_1013_multimodal-card-action-tooltips](jiuwenswarm/channels/web/B_20261214_1013_multimodal-card-action-tooltips.md) | B | 多模态模型卡片修改和删除按钮补充悬停提示 | weixin_44262710 | 无独立 D：仅补齐现有多模态模型卡片图标按钮缺失的原生 title 悬停提示，不涉及新契约，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-workspace"></a>

## jiuwenswarm/channels/web/frontend/src/features/workspace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-i18n-locales"></a>

## jiuwenswarm/channels/web/frontend/src/i18n/locales

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1510_free-model-quota-label](jiuwenswarm/channels/web/B_20261201_1510_free-model-quota-label.md) | B | 免费模型额度标签写明为剩余额度 | weixin_44262710 | 无独立 D：仅修正现有免费模型卡片的额度文案歧义，不涉及新契约，无独立设计。 |
| [B_20261201_1617_free-model-quota-refresh-text](jiuwenswarm/B_20261201_1617_free-model-quota-refresh-text.md) | B | 免费模型卡片写死“每周一8点刷新”，与后端每日刷新策略不符 | weixin_44262710 | 无独立 D：恢复已约定的“按额度接口 reset_period/reset_at 展示刷新节奏”契约，仅改前端展示，不调整后端额度策略。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-styles"></a>

## jiuwenswarm/channels/web/frontend/src/styles

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261215_1242_prefer-system-ui-font](jiuwenswarm/channels/web/frontend/B_20261215_1242_prefer-system-ui-font.md) | B | 界面字体改为系统 UI 优先并移除全局负字距 | yuhaiquan | 无独立 D：按外部字体显示优化提案与 WorkBuddy 同机对比结论直接实施，无独立设计文档；取舍决策记录于正文。 |

<a id="module-jiuwenswarm-common"></a>

## jiuwenswarm/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261103_1636_builtin-catalog-upgrade](jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [B_20261112_1716_affinity-status-read](jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| [B_20261112_2025_permission-profile-refresh](jiuwenswarm/server/B_20261112_2025_permission-profile-refresh.md) | B | 刷新后智能审批档位错误回显为默认权限 | nypdmax | 无独立 D：补齐既有 config.get/config.set 权限档位回显契约，无独立设计；审批决策与持久化格式不变。 |
| [B_20261119_1416_builtin-extension-discovery](jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261120_1735_upsert-empty-temperature](jiuwenswarm/common/B_20261120_1735_upsert-empty-temperature.md) | B | models.upsert 将空串 temperature 原样落库，与文档约定的空串转 null 不符 | openjiuwen_ai | 无独立 D：仅统一 upsert 与 replace_all 对空串 temperature 的归一化口径，不改模型配置结构与合并语义；无独立设计。 |
| [B_20261120_2339_singleton-model-is-default](jiuwenswarm/common/B_20261120_2339_singleton-model-is-default.md) | B | models.upsert 对单条 model_name 强制 is_default=true，请求 false 被静默改写 | openjiuwen_ai | 无独立 D：仅调整 is_default 的读取推断规则，不改变写入契约、模型分组结构与选择兜底；无独立设计。 |
| [B_20261121_0108_pypi-update-version-baseline](jiuwenswarm/common/B_20261121_0108_pypi-update-version-baseline.md) | B | 更新检查用打包源版本比较、并展示非最新版本的 whl，导致每日构建显示可升级到更旧的版本 | openjiuwen_ai | 无独立 D：仅修正更新检查的版本基线取值与 PyPI 源对最新版本文件的归属判定，不改变更新源配置、安装方式与前端展示契约；无独立设计。 |
| [B_20261124_1602_issue-4327-observability](observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261124_2201_rea-npx-readiness](jiuwenswarm/common/B_20261124_2201_rea-npx-readiness.md) | B | 系统 Node 安装后 REA 被误判未就绪并反复回到一键安装 | xiaotian077 | 无独立 D：对既有 REA 安装就绪判定的局部缺陷修复，不新增架构方案。 |
| [B_20261125_1146_design-shared-path-regressions](jiuwenswarm/channels/web/B_20261125_1146_design-shared-path-regressions.md) | B | Design 公共路径历史回归防护 | Huang, Zeyu | 无独立 D：依据历史 issue 和当前公共路径契约补回归测试，无独立设计方案；不重构产品代码。 |
| [B_20261125_2150_windows-installer-restore-bootstrap](scripts/B_20261125_2150_windows-installer-restore-bootstrap.md) | B | Windows 安装器恢复进程隔离初始化与分派测试修正 | XinchenZzz | 无独立 D：对 Issue 7056 已有恢复事务的局部故障修复及测试适配，没有新增独立设计。 |
| [B_20261126_1631_shared-workspace-dir-metadata](jiuwenswarm/common/B_20261126_1631_shared-workspace-dir-metadata.md) | B | 共享卷上工作区准备因已存在目录元数据 EPERM 导致 AgentServer 启动失败 | wangmingqi | 无独立 D：对既有工作区模板播种行为的局部缺陷修复与语义收紧，不新增架构方案。 |
| [B_20261127_1021_rea-offline-cancel-recovery](jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261127_1718_rea-live-mcp-availability](jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261128_0953_symphony-init-logs](jiuwenswarm/common/B_20261128_0953_symphony-init-logs.md) | B | 全新初始化在 wheel 所在目录生成 logs | lin-xiaoyu | 无独立 D：修复配置迁移的导入时机，沿用现有的迁移和校验契约。 |
| [B_20261128_1100_legacy-skill-graph-migration](jiuwenswarm/runtime/B_20261128_1100_legacy-skill-graph-migration.md) | B | 升级后导入旧版技能图谱 | lin-xiaoyu | 无独立 D：恢复技能图谱的升级兼容，由现有 Core 发布流程维护新版图谱。 |
| [B_20261128_1414_call-goal-ui-language](jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261129_1726_builtin-skill-duplicate-install](jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [B_20261130_1120_rea-assigned-issue-closure](jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [B_20261130_1533_team-migration-links](jiuwenswarm/common/B_20261130_1533_team-migration-links.md) | B | 团队 Skill 视图迁移兼容根内成员工作区链接 | 刘瑜 | 无独立 D：修正迁移校验与既有 Core 成员工作区链接布局的兼容性，无独立设计。 |
| [B_20261202_1029_team-mcp-round-auth](jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261202_2305_desktop-export-zip-mime](jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261207_1500_updater-config-single-source](jiuwenswarm/common/B_20261207_1500_updater-config-single-source.md) | B | 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂） | zhuxiangju | 无独立 D：常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [B_20261208_1704_login-model-same-name](jiuwenswarm/common/B_20261208_1704_login-model-same-name.md) | B | 登录免费模型与自配模型同名时并存 | zhangfuzhi | 无独立 D：局部修复登录模型与自配模型的合并规则，沿用按名字选登录模型、请求级凭据的既有契约，没有独立设计。 |
| [B_20261209_1453_enterprise_export_download_routing_triple](jiuwenswarm/common/B_20261209_1453_enterprise_export_download_routing_triple.md) | B | 企业版资产导出签发 verified 下载并补齐路由三元组 | whds5279 | 无独立 D：与 agent-gateway B_20261209_1436_enterprise_export_download 配套。企业导出避开 AgentOS 路径根，并把 group/bot/user 写入短效 URL。 |
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261210_1112_config-string-boolean-boundaries](jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [B_20261215_1242_prefer-system-ui-font](jiuwenswarm/channels/web/frontend/B_20261215_1242_prefer-system-ui-font.md) | B | 界面字体改为系统 UI 优先并移除全局负字距 | yuhaiquan | 无独立 D：按外部字体显示优化提案与 WorkBuddy 同机对比结论直接实施，无独立设计文档；取舍决策记录于正文。 |
| [B_20261215_1433_mcp-env-resolver-empty-store](jiuwenswarm/common/B_20261215_1433_mcp-env-resolver-empty-store.md) | B | 凭证库为空时 ${VAR} 占位符不回退系统环境变量，连接器把字面量发出去 | joker320 | 无独立 D：对齐 build_mcp_credential_resolver 与 connect_mcp 预检既有口径的一致性局部修复。 |
| [B_20261217_1524_mixed-root-archive-reject](jiuwenswarm/common/B_20261217_1524_mixed-root-archive-reject.md) | B | 混合根资产包被当作单根包接受，顶层散落文件被静默忽略 | owen_20251203 | 无独立 D：无独立设计文档；属既有单根包判定契约的小范围修复，只补全判定口径，不改变解包流程与产物结构。 |
| [B_20261218_1115_litellm-agent-id-spend-attribution](jiuwenswarm/common/B_20261218_1115_litellm-agent-id-spend-attribution.md) | B | 一体机模型调用未携带 agent_id，LiteLLM 消费日志无法按产品线归因 | liangfuqi | 无独立 D：仅在一体机的 LiteLLM 请求体上补齐归因字段，不改模型选择、路由、计费与请求参数语义；无独立设计。 |
| [B_20261218_1600_login-models-block-model-list](jiuwenswarm/common/B_20261218_1600_login-models-block-model-list.md) | B | 登录服务卡住时自定义模型列表超时 | zhangfuzhi | 无独立 D：局部修复，方案由用户确认后直接实施，没有独立设计；主要改动见 agent-gateway 仓同名记录。 |
| [B_20261223_1439_workspace-secrets](jiuwenswarm/server/runtime/B_20261223_1439_workspace-secrets.md) | B | 修复市场发布密钥明文存储与 MCP 凭据弱密钥问题 | kdgmpw | 无独立 D：用户确认方案 A，参照 GitCode PR 13020、13021，未单独立项设计。 |
| [B_20261224_1419_mcp-prewarm-registration](jiuwenswarm/server/runtime/agent_adapter/B_20261224_1419_mcp-prewarm-registration.md) | B | Web 首轮重复启动已预热的 MCP，多服务串行等待 | zhongxiaotian | 无独立 D：直接修复已有启动预热复用契约，并让独立注册并发执行，未设独立设计。 |
| [B_20261228_0903_model-settings-placeholder-badge](jiuwenswarm/channels/web/frontend/B_20261228_0903_model-settings-placeholder-badge.md) | B | 设置→模型 占位或不可用连接缺少行内警示 | xiaozouwyx | 无独立 D：复用 jiuwenmate 目录已落地的不可用分类（placeholder/incomplete/invalid），仅把分类抽到 common 并在 models.list 透出，前端按 reason 渲染徽章。 |

<a id="module-jiuwenswarm-common-config_panel"></a>

## jiuwenswarm/common/config_panel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261117_1727_model-output-token-limit](jiuwenswarm/channels/web/frontend/B_20261117_1727_model-output-token-limit.md) | B | 模型单次最大输出配置修复 | lizhiyuan | 无独立 D：用户在本轮会话确认的模型设置范围调整，未形成独立设计文档。 |
| [B_20261118_1127_tui-env-atomic-write](jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |
| [B_20261124_2055_tui-config-get-contract](jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_2035_native-image-input-sdk-context](jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [B_20261210_1112_config-string-boolean-boundaries](jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |

<a id="module-jiuwenswarm-common-credentials"></a>

## jiuwenswarm/common/credentials

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1422_exec-windows-argv](jiuwenswarm/common/credentials/B_20261201_1422_exec-windows-argv.md) | B | exec 凭据命令在 Windows 上被 POSIX 规则拆分导致反斜杠路径失效 | openjiuwen_ai | 无独立 D：平台相关的命令拆分缺陷修复，接口与配置形态不变，无独立设计文档。 |
| [B_20261201_1438_exec-stdout-decoding](jiuwenswarm/common/credentials/B_20261201_1438_exec-stdout-decoding.md) | B | exec 凭据命令的 stdout 使用文本模式解码导致非 UTF-8 密钥静默为空 | openjiuwen_ai | 无独立 D：与 exec 命令拆分修复同模块的第二个缺陷，聚焦解码路径，无独立设计文档。 |

<a id="module-jiuwenswarm-common-i18n"></a>

## jiuwenswarm/common/i18n

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_2100_turn-language-follows-query](jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261211_1518_auto-follows-instruction-span](jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |

<a id="module-jiuwenswarm-common-schema"></a>

## jiuwenswarm/common/schema

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_2119_response-language-auto-single-entry](jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| [B_20261210_1507_compose-audio-edges](jiuwenswarm/server/runtime/designer/B_20261210_1507_compose-audio-edges.md) | B | 修复断开音乐连线后成片仍混入 BGM | 一个不留意 | 无独立 D：用户明确要求以当前连边作为所有音乐来源参与成片的唯一拓扑依据，直接修复 Issue 8081，无独立设计。 |
| [B_20261211_1518_auto-follows-instruction-span](jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |

<a id="module-jiuwenswarm-debug_launcher-py"></a>

## jiuwenswarm/debug_launcher.py

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261120_1958_debug-worker-shutdown-budget](jiuwenswarm/B_20261120_1958_debug-worker-shutdown-budget.md) | B | Debug 重启提前终止正常清理中的 Worker | alan_cheng | 无独立 D：用户确认经真实子进程对照验证的局部修复；保留已有生命周期和身份保护，无独立设计文档。 |

<a id="module-jiuwenswarm-enterprise"></a>

## jiuwenswarm/enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261214_2030_trajectory_window_integration](jiuwenswarm/observability/B_20261214_2030_trajectory_window_integration.md) | B | #2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重 | zhanglongmin | 无独立 D：本文记录 JiuwenSwarm 会话回收接入、SQLite 消息去重和待验证项。 |

<a id="module-jiuwenswarm-enterprise-config"></a>

## jiuwenswarm/enterprise/config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1045_ui-lang-over-yaml-zh](jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261128_1414_call-goal-ui-language](jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261201_2100_turn-language-follows-query](jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261209_2119_response-language-auto-single-entry](jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| [B_20261210_2146_team-quota-notice-ui-language](jiuwenswarm/enterprise/config/B_20261210_2146_team-quota-notice-ui-language.md) | B | Team 配额 notice 跟随 UI 语言，不跟会话锁 | whds5279 | 无独立 D：无独立 D。沿用 preferred_language 偏好轨道与 chat.send ui_language；配额类 chat.notice 按操作者界面语拼句，不进入 resolve_turn_language_state。 |
| [B_20261211_1518_auto-follows-instruction-span](jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |

<a id="module-jiuwenswarm-enterprise-team"></a>

## jiuwenswarm/enterprise/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_0210_enterprise-team-file-live-delivery](jiuwenswarm/agents/harness/common/tools/B_20261126_0210_enterprise-team-file-live-delivery.md) | B | 企业版团队会话文件卡片丢失：投递优先级反转与网关补发 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_0212_team-delete-partial-quota-release](jiuwenswarm/server/B_20261126_0212_team-delete-partial-quota-release.md) | B | 团队部分删除后配额占用残留：按会话清理与实体保留 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261210_2146_team-quota-notice-ui-language](jiuwenswarm/enterprise/config/B_20261210_2146_team-quota-notice-ui-language.md) | B | Team 配额 notice 跟随 UI 语言，不跟会话锁 | whds5279 | 无独立 D：无独立 D。沿用 preferred_language 偏好轨道与 chat.send ui_language；配额类 chat.notice 按操作者界面语拼句，不进入 resolve_turn_language_state。 |
| [B_20261221_1122_team-catalog-quota-deleted-session](jiuwenswarm/B_20261221_1122_team-catalog-quota-deleted-session.md) | B | 企业版新建任务与团队面板报「配额状态不可用 / session was permanently deleted」 | zmingh | 无独立 D：无独立 D，跨两仓定点修复；网关侧目录态分流见 agent-gateway B_20261221_1122_team-catalog-quota-deleted-session。 |
| [B_20261224_1111_swarmflow-gate-config-get-empty-identity](jiuwenswarm/server/runtime/gateway_adapter/B_20261224_1111_swarmflow-gate-config-get-empty-identity.md) | B | 管理面 swarmflow 条件策略（user_id in ('test')）下 web 欢迎页工作流开关不显示：config.get 门禁信号以空身份解析策略 | taoliankuan123 | 无独立 D：修复现有门禁信号的身份透传缺口，不新增配置项或解析路径；策略存储、匹配器（e2a.match_expressions）与管理面下发链路均不动。front/TUI 面板路径（config_service）同单修复：get_panel 共享读维持空身份基线（_PANEL_READS 合并缓存要求身份无关），per-user 叠加移至 _handle_config_request 请求级（2026-12-24 检视意见采纳）。 |

<a id="module-jiuwenswarm-enterprise-tenant"></a>

## jiuwenswarm/enterprise/tenant

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_2207_agent-pool-aging-limits](jiuwenswarm/enterprise/tenant/B_20261130_2207_agent-pool-aging-limits.md) | B | 企业版 AgentManager 池不会老化：补容量/TTL 可配与默认槽 pin | hjh0606 | 无独立 D：对齐 issue |

<a id="module-jiuwenswarm-extensions-app_market"></a>

## jiuwenswarm/extensions/app_market

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261103_1433_npc-session-project](jiuwenswarm/extensions/app_market/npc-session-project.md) | B | 微缩生活岛 NPC 会话归属错误 | kdgmpw | 无独立 D：根据明确的故障修复要求落实既有项目绑定接口，无独立设计。 |
| [B_20261105_0941_app-stop-graceful-and-page-close](jiuwenswarm/extensions/app_market/app-stop-graceful-and-page-close.md) | B | 应用市场停止强杀跳过应用清理与页面关闭无感知 | kdgmpw | 无独立 D：修复依据既有契约（app-builder SKILL.md 的"应用负责优雅退出和会话清理、市场只终止进程"与扩展 README 的运行描述），无独立 D；新增契约已固化为 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md。 |
| [B_20261105_1130_stale-page-cache-port-reuse](jiuwenswarm/extensions/app_market/stale-page-cache-port-reuse.md) | B | 端口复用后启动新应用显示上一个应用的缓存页面 | kdgmpw | 无独立 D：依据页面容器契约（specs/jiuwenswarm/channels/desktop/S_01_app-market-browser-containers.md 与 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md）；缓存约束已补入 S_02 不变量与应用开发技能，无独立 D。 |
| [B_20261105_1459_web-url-host-403](jiuwenswarm/extensions/app_market/web-url-host-403.md) | B | Web 应用入口 403：静态服务未放行应用专属 localhost 主机 | kdgmpw | 无独立 D：依据 S_02_app-market-stop-and-page-lifecycle 的 Web 入口与来源隔离契约；本次修复使实现重新满足既有契约，无独立 D。 |
| [B_20261119_1416_builtin-extension-discovery](jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261124_1429_local-app-removal-and-conversion](jiuwenswarm/extensions/app_market/B_20261124_1429_local-app-removal-and-conversion.md) | B | 应用市场本地清理和 Hub 转换的一致性 | kdgmpw | 无独立 D：本次修正应用市场登记、目录归属与转换行为，沿用 S_03 契约和现有项目接口，无独立设计。 |
| [B_20261126_2025_installed-app-icon-expiry](jiuwenswarm/extensions/app_market/B_20261126_2025_installed-app-icon-expiry.md) | B | Hub 应用安装后的图标链接过期 | kdgmpw | 无独立 D：修复本地展示依赖临时链接的问题，沿用 S_03 的 Hub 应用包装和登记契约。 |
| [B_20261128_0955_local-app-delete-safeguards](jiuwenswarm/extensions/app_market/B_20261128_0955_local-app-delete-safeguards.md) | B | 本地应用删除确认、目录保护与清理反馈 | kdgmpw | 无独立 D：在允许删除本地应用目录之后收紧同一删除路径的确认与保护条件，沿用 S_03 契约，无独立设计。 |
| [B_20261130_0958_app-reinstall-isolation](jiuwenswarm/extensions/app_market/B_20261130_0958_app-reinstall-isolation.md) | B | 应用重新下载时的任务互斥和目录归属 | kdgmpw | 无独立 D：沿用 S_03 的本地转换和安装事务契约，补充 #7346 的重新下载规则。 |
| [B_20261130_1519_app-publish-version-authority](jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |

<a id="module-jiuwenswarm-extensions-runtime_management_extension"></a>

## jiuwenswarm/extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1704_skills-uninstall-missing-name-400](extensions/B_20261124_1704_skills-uninstall-missing-name-400.md) | B | 企业版 Skill 卸载缺 name/null 返回 HTTP 500 改为 400 | meizi6 | 无独立 D：无独立 D；依据现有北向 POST /skills/actions/uninstall 与南向 DELETE /skills/{name} 契约，将路径占位符缺失归类为客户端入参错误。 |
| [B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim](jiuwenswarm/server/B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim.md) | B | 企业版 swarmflow 人工审批挂起期 run 因租约缺失失联：Pod 回收（形态 1）/ route 漂移回复投错 Pod（形态 2），回复投递 not_active | taoliankuan123 | 无独立 D：根因来自 2026-12-19 tlk 集群日志实锤（审批回复 not_active）+ 代码全链路静态分析；2026-12-21 补充形态 2（route 漂移投错 Pod）实证——同一会话完整时间线取证（gateway route/reply/target-gone + agent-runtime reconcile stale→idle + agent-core 600s 超时）。2026-12-21 按方案 1（worker 侧 run 存活期主动续租）+ 方案 2（adapter 淘汰豁免接通 team_manager 注册表）实施修复：jiuwenswarm 分支 fix/agentserver-run-keepalive-release（run_keepalive 扫描循环 + team_manager.active_runtime_session_ids 聚合查询 + cleanup_session_adapter 豁免 + team_helpers 接入），agent-runtime 分支 fix/session-touch-agentserver-release（mTLS enforce 放行 agentserver 角色调 /api/session/touch）；未实施 pod_id 自钉与 route 亲和钉回（最小化取舍，若 touch 循环回归断链则形态 2 可能重现，依赖回归测试守住）。 |

<a id="module-jiuwenswarm-extensions-tool_revert"></a>

## jiuwenswarm/extensions/tool_revert

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_0849_revert-gateway-plugin-proxy](jiuwenswarm/extensions/tool_revert/B_20261209_0849_revert-gateway-plugin-proxy.md) | B | 撤销的 Gateway 插件改用公共转发、不再改协议枚举、复用开关解析 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |

<a id="module-jiuwenswarm-extensions_v2"></a>

## jiuwenswarm/extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_2208_application-menu-slot-flicker](jiuwenswarm/extensions_v2/B_20261126_2208_application-menu-slot-flicker.md) | B | 左侧导航栏 application.menu 槽位切换会话时入口闪烁 | kusanagima | 无独立 D：依据 GitCode issue |
| [B_20261127_1615_team-leader-context-usage](jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1406_system-plugin-zip-confirmation](jiuwenswarm/extensions_v2/B_20261128_1406_system-plugin-zip-confirmation.md) | B | 上传系统插件 ZIP 时缺少多插件开启提醒 | lizhiyuan | 无独立 D：沿用插件广场已有的启用状态判断与确认弹窗，在上传入口补齐同一交互。 |
| [B_20261130_1035_command-session-context](jiuwenswarm/server/B_20261130_1035_command-session-context.md) | B | server.run_command 未传递会话目录和模型快照 | 刘瑜 | 无独立 D：按现有会话查询和命令事件契约修复入口资料采集，无独立设计变更。 |
| [B_20261130_1423_web-composer-command-text](jiuwenswarm/server/B_20261130_1423_web-composer-command-text.md) | B | Web 带正文的 plan 与 fork 被误判为未知命令 | 刘瑜 | 无独立 D：修复 Web 普通消息与 Worker 命令入口冲突；2026-12-02 按明确需求扩展为恢复 0.2.8 的原文与未命中回退语义，无独立设计文档。 |
| [B_20261211_1800_webui-versions-and-disabled-reload](jiuwenswarm/extensions_v2/B_20261211_1800_webui-versions-and-disabled-reload.md) | B | WebUI 插件版本读取与禁用后的重载 | xiaoyao42 | 无独立 D：修复既有 V2 插件发布与重载行为，沿用 S_02 包管理协议，无独立设计。 |
| [B_20261211_1843_webui-single-startup-splash](jiuwenswarm/channels/web/frontend/B_20261211_1843_webui-single-startup-splash.md) | B | WebUI 开场先于工作台配置，单次启动只选一个动画 | xiaoyao42 | 无独立 D：依据明确的网页开场时序和优先级要求修复，沿用现有清单与插件宿主，无独立设计。 |

<a id="module-jiuwenswarm-extensions_v2-event_handlers"></a>

## jiuwenswarm/extensions_v2/event_handlers

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |

<a id="module-jiuwenswarm-extensions_v2-webui"></a>

## jiuwenswarm/extensions_v2/webui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261127_1547_webui-slot-capacity](extensions/B_20261127_1547_webui-slot-capacity.md) | B | WebUI 槽位容量与投递回滚修复 | kusanagima | 无独立 D：基于现有 WebUI 槽位和投递契约的缺陷修复，无独立设计文档。 |

<a id="module-jiuwenswarm-gateway-channel_manager-web"></a>

## jiuwenswarm/gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261127_1021_rea-offline-cancel-recovery](jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1718_rea-live-mcp-availability](jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [B_20261203_2355_rea-install-single-runner](jiuwenswarm/gateway/channel_manager/web/B_20261203_2355_rea-install-single-runner.md) | B | 并发 REA 安装请求为同一安装任务启动两个 runner | yuanyujie1993 | 无独立 D：安装任务去重的局部并发缺陷修复，不改变任务协议与前端交互。 |

<a id="module-jiuwenswarm-instance_manager"></a>

## jiuwenswarm/instance_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261128_1746_pid-file-atomic-write](jiuwenswarm/instance_manager/B_20261128_1746_pid-file-atomic-write.md) | B | 实例 PID 文件写入非原子与占用失败 | openjiuwen_ai | 无独立 D：局部修复以仓库既有的唯一临时文件 + os.replace 原子写约定为依据，无独立设计。 |
| [B_20261210_1144_default-instance-persisted-ports](jiuwenswarm/instance_manager/B_20261210_1144_default-instance-persisted-ports.md) | B | default 实例状态只探基组端口不读持久化回退端口，回退启动后 --status 误报 stopped、--stop 空转 | gunner_heart | 无独立 D：按后端模块检视第一轮 IM-H1（唯一高危）执行，无新增设计文档。 |
| [B_20261225_1514_windows-stop-owned-listener-fallback](jiuwenswarm/instance_manager/B_20261225_1514_windows-stop-owned-listener-fallback.md) | B | Windows 下 launcher 已死而子服务存活时 stop 永远失败且不清理孤儿 | gunner_beat | 无独立 D：局部缺陷修复，无独立设计；修复将 Windows 停止分支对齐到 POSIX 已有的 owned-listener 兜底语义，复用既有归属校验机制。 |

<a id="module-jiuwenswarm-observability"></a>

## jiuwenswarm/observability

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1602_issue-4327-observability](observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261214_2030_trajectory_window_integration](jiuwenswarm/observability/B_20261214_2030_trajectory_window_integration.md) | B | #2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重 | zhanglongmin | 无独立 D：本文记录 JiuwenSwarm 会话回收接入、SQLite 消息去重和待验证项。 |
| [B_20261224_1147_trajectory-archive-recycle](observability/B_20261224_1147_trajectory-archive-recycle.md) | B | 会话轨迹库 schema 归档目录无删除路径导致磁盘只增不减 | xuxiangdong1 | 无独立 D：修复 observability schema 归档生命周期缺陷，无独立 D 文档。 |

<a id="module-jiuwenswarm-office-word"></a>

## jiuwenswarm/office/word

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0036_rewording-goes-through-cards](jiuwenswarm/office/word/B_20261202_0036_rewording-goes-through-cards.md) | B | Word 里要求把一段改得更简洁，直接改了正文而没有先给建议卡片 | zhiwen | 无独立 D：Word 人设"改动含义的修改走建议卡片"的既有规则不变，本次只把改写措辞明确归入该规则。无独立设计文档，取舍记录在本文。 |

<a id="module-jiuwenswarm-resources"></a>

## jiuwenswarm/resources

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1602_issue-4327-observability](observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261207_1500_updater-config-single-source](jiuwenswarm/common/B_20261207_1500_updater-config-single-source.md) | B | 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂） | zhuxiangju | 无独立 D：常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills"></a>

## jiuwenswarm/resources/agent/workspace/skills

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261103_1636_builtin-catalog-upgrade](jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [B_20261104_1509_catalog-script-paths](jiuwenswarm/resources/B_20261104_1509_catalog-script-paths.md) | B | 内置能力搬迁后的生成目录与 PPT 同步路径回归 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [B_20261127_1452_builtin-catalog-direct-naming](jiuwenswarm/server/runtime/skill/B_20261127_1452_builtin-catalog-direct-naming.md) | B | 内置能力总目录未列出子技能名称导致点名失效 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261103_1433_npc-session-project](jiuwenswarm/extensions/app_market/npc-session-project.md) | B | 微缩生活岛 NPC 会话归属错误 | kdgmpw | 无独立 D：根据明确的故障修复要求落实既有项目绑定接口，无独立设计。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-advanced-daily-report"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261119_1547_daily-report-todo-collection](jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report/B_20261119_1547_daily-report-todo-collection.md) | B | 日报技能的待办采集始终为空 | liujiayu75 | 无独立 D：采集路径与现行存储契约不一致导致的实现缺陷；按 workspace todo.json 契约修复，无独立设计。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-workswarm-app-builder"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261105_1459_web-url-host-403](jiuwenswarm/extensions/app_market/web-url-host-403.md) | B | Web 应用入口 403：静态服务未放行应用专属 localhost 主机 | kdgmpw | 无独立 D：依据 S_02_app-market-stop-and-page-lifecycle 的 Web 入口与来源隔离契约；本次修复使实现重新满足既有契约，无独立 D。 |

<a id="module-jiuwenswarm-resources-rea"></a>

## jiuwenswarm/resources/rea

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |

<a id="module-jiuwenswarm-runtime"></a>

## jiuwenswarm/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261117_0452_team-attach-subscription-inflight](jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261120_0927_unknown-answer-source-hang](jiuwenswarm/runtime/B_20261120_0927_unknown-answer-source-hang.md) | B | 未知 source 的 answers 请求在团队会话中排队死锁、无终止帧 | openjiuwen_ai | 无独立 D：仅收紧既有 chat.send answers 校验的适用条件，不改变交互恢复协议、source 白名单与会话 lane 语义；无独立设计。 |
| [B_20261121_1545_team-pause-teardown-admission-race](jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261121_1817_parked-team-busy-snapshot-reseed](jiuwenswarm/B_20261121_1817_parked-team-busy-snapshot-reseed.md) | B | 暂停后页面持续转圈：挂起团队忙闲快照读到内存名册残留 | zhanglongmin | 无独立 D：依据运行日志与逐跳代码核实定位，无独立设计文档；修复走 Core 既有公开契约，不修改 agent-core。 |
| [B_20261128_1105_npc-team-attachment-mode](jiuwenswarm/runtime/B_20261128_1105_npc-team-attachment-mode.md) | B | 原生 NPC Team 只读订阅模式错配 | kdgmpw | 无独立 D：修复现有原生 NPC Team 的只读观察契约。 |
| [B_20261130_1225_team-worker-interruption](jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261207_0902_swarm-request-latency](jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261208_0913_7871-team-stream-cleanup](jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_1446_team-pause-mailbox-round-fence](jiuwenswarm/B_20261208_1446_team-pause-mailbox-round-fence.md) | B | 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内 | zhanglongmin | 无独立 D：无独立设计文档；依据运行日志时间线与代码逐跳核实定位。围栏机制来源于 B_20261121_1545_team-pause-teardown-admission-race（e4ce18dedd），本次不改变其防误杀语义，仅补全围栏快照对"回合世界"的采集口径。 |
| [B_20261208_1745_revert-delete-abort](jiuwenswarm/runtime/B_20261208_1745_revert-delete-abort.md) | B | 放弃删除后恢复聊天接纳，向页面说明撤销依赖缺失 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261214_1931_session-equipment-stateless](runtime/B_20261214_1931_session-equipment-stateless.md) | B | 默认 MCP 配置查询产生未命名会话 | kdgmpw | 无独立 D：恢复默认配置接口已有的无状态语义。 |
| [B_20261214_2030_trajectory_window_integration](jiuwenswarm/observability/B_20261214_2030_trajectory_window_integration.md) | B | #2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重 | zhanglongmin | 无独立 D：本文记录 JiuwenSwarm 会话回收接入、SQLite 消息去重和待验证项。 |
| [B_20261216_1159_team-request-stream-outcome](jiuwenswarm/server/runtime/session/B_20261216_1159_team-request-stream-outcome.md) | B | 团队业务请求交付终止性错误后误记成功 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| [B_20261216_1459_plan-approval-wait](jiuwenswarm/server/runtime/session/B_20261216_1459_plan-approval-wait.md) | B | 单 Agent 计划审批等待时持续显示处理中 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |

<a id="module-jiuwenswarm-runtime-session"></a>

## jiuwenswarm/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1009_approval-resume-session-input](jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |

<a id="module-jiuwenswarm-runtime-symphony"></a>

## jiuwenswarm/runtime/symphony

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1147_skillpack-candidate-storage](jiuwenswarm/runtime/B_20261202_1147_skillpack-candidate-storage.md) | B | 修复个人版 SkillPack 候选重复落盘 | lin-xiaoyu | 无独立 D：本次根据已确认的 SkillPack 修复计划调整宿主侧候选存储与确认回放。 |
| [B_20261203_2355_symphony-snapshot-off-loop](jiuwenswarm/runtime/B_20261203_2355_symphony-snapshot-off-loop.md) | B | 修复 SkillPack 证据快照在事件循环上哈希成员技能 | yuanyujie1993 | 无独立 D：对既有 SkillPack 经验沉淀流程的小范围修复，仅把只读的成员哈希移出事件循环，不改变契约。 |

<a id="module-jiuwenswarm-server"></a>

## jiuwenswarm/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261029_0927_missing-supervisor-entry](jiuwenswarm/server/B_20261029_0927_missing-supervisor-entry.md) | B | 重启 AgentServer 时缺少 supervisor 启动函数 | xinyang_bali | 无独立 D：用户请求重启时发现当前工作区入口不完整，恢复既有 Front/Worker 启动契约。 |
| [B_20261031_1042_pr9317-review](jiuwenswarm/server/B_20261031_1042_pr9317-review.md) | B | PR 9317 插件模式校验与 Front 遗留启动链清理 | xinyang_bali | 无独立 D：根据 openJiuwen-bot 检视意见清理现有实现，不引入新接口或架构方案，无独立 D。 |
| [B_20261116_1540_interrupt-intent-contract](jiuwenswarm/server/B_20261116_1540_interrupt-intent-contract.md) | B | chat.interrupt 未知 intent 静默假成功：WS/HTTP 双入口统一契约校验 | ZHANGPP_ | 无独立 D：依据联调现场与 PR 检视意见定位，无独立设计文档；修复限定 intent 契约校验范围，并补回归测试。 |
| [B_20261124_2055_tui-config-get-contract](jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261125_1412_personal-edition-enterprise-team-methods](jiuwenswarm/server/B_20261125_1412_personal-edition-enterprise-team-methods.md) | B | 个人版收到企业 team 控制面方法时落入聊天分支：服务端入口补 edition 闸门 | mingo007 | 无独立 D：依据代码逐跳核实定位，无独立设计文档；修复只在服务端入口补一次 edition 判定，不改企业 handler 与协议枚举。 |
| [B_20261125_1658_unhandled-known-method-no-chat-fallback](jiuwenswarm/server/B_20261125_1658_unhandled-known-method-no-chat-fallback.md) | B | 枚举内未接 handler 的方法落入聊天分支：runtime 两个入口补通用兜底 | mingo007 | 无独立 D：静态审计全部枚举成员的认领层，确认只有 4 个聊天入口方法允许落入 chat 执行器；兜底不维护 175 方法白名单，而是挂在两个入口的收口点上。 |
| [B_20261126_0212_team-delete-partial-quota-release](jiuwenswarm/server/B_20261126_0212_team-delete-partial-quota-release.md) | B | 团队部分删除后配额占用残留：按会话清理与实体保留 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_1621_health-native-telemetry-exclusion](jiuwenswarm/server/B_20261126_1621_health-native-telemetry-exclusion.md) | B | 健康探测排除 FastAPI 原生遥测 | jrr | 无独立 D：对既有健康接口的小范围修复，无独立设计文档；依据 Issue 7091 及已确认的精确路径排除方案。 |
| [B_20261127_1718_rea-live-mcp-availability](jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1225_team-worker-interruption](jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261207_0902_swarm-request-latency](jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261214_2030_trajectory_window_integration](jiuwenswarm/observability/B_20261214_2030_trajectory_window_integration.md) | B | #2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重 | zhanglongmin | 无独立 D：本文记录 JiuwenSwarm 会话回收接入、SQLite 消息去重和待验证项。 |
| [B_20261216_1459_plan-approval-wait](jiuwenswarm/server/runtime/session/B_20261216_1459_plan-approval-wait.md) | B | 单 Agent 计划审批等待时持续显示处理中 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| [B_20261216_1750_oauth-callback-gate-personal-default](jiuwenswarm/server/B_20261216_1750_oauth-callback-gate-personal-default.md) | B | 个人版未配共享密钥时 OAuth 回调被内部 token 门控恒拒，授权闭环卡在 wait_auth 超时 | dufengyang | [D-20261215-1106-qcc-mcp-oauth](../designs/proposals/D-20261215-1106-qcc-mcp-oauth/design.md) |

<a id="module-jiuwenswarm-server-control"></a>

## jiuwenswarm/server/control

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261112_1716_affinity-status-read](jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| [B_20261112_2025_permission-profile-refresh](jiuwenswarm/server/B_20261112_2025_permission-profile-refresh.md) | B | 刷新后智能审批档位错误回显为默认权限 | nypdmax | 无独立 D：补齐既有 config.get/config.set 权限档位回显契约，无独立设计；审批决策与持久化格式不变。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |

<a id="module-jiuwenswarm-server-control-store"></a>

## jiuwenswarm/server/control/store

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261125_0115_cron-pin-sidebar-blackhole](jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |

<a id="module-jiuwenswarm-server-front"></a>

## jiuwenswarm/server/front

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_2055_tui-config-get-contract](jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261217_1226_internal-metadata-read-replay](jiuwenswarm/server/B_20261217_1226_internal-metadata-read-replay.md) | B | 内部例行读取会话元数据时重复回放状态帧，追加型 IM 渠道出重复气泡 | liangfuqi | 无独立 D：本修复收窄既有「恢复查询统一回放」契约的触发条件，不引入新协议；回放窗口与版本化状态帧语义见 S_01_session-execution-state-contract，无独立设计。 |

<a id="module-jiuwenswarm-server-handlers"></a>

## jiuwenswarm/server/handlers

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261210_1112_config-string-boolean-boundaries](jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [B_20261221_1122_team-catalog-quota-deleted-session](jiuwenswarm/B_20261221_1122_team-catalog-quota-deleted-session.md) | B | 企业版新建任务与团队面板报「配额状态不可用 / session was permanently deleted」 | zmingh | 无独立 D：无独立 D，跨两仓定点修复；网关侧目录态分流见 agent-gateway B_20261221_1122_team-catalog-quota-deleted-session。 |

<a id="module-jiuwenswarm-server-ipc"></a>

## jiuwenswarm/server/ipc

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261110_1042_issue6191-ipc-recovery](jiuwenswarm/server/ipc/B_20261110_1042_issue6191-ipc-recovery.md) | B | IPC 突发积压与降级就绪重连导致 Runtime 失败 | 刘瑜 | 无独立 D：对现有有界 IPC 和 Runtime 恢复状态机的小范围修复，无独立设计。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261204_1057_control-thread-isolation](jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [B_20261214_1425_session-burst-backpressure](jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |

<a id="module-jiuwenswarm-server-jiuwenmate"></a>

## jiuwenswarm/server/jiuwenmate

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261217_1343_jiuwenmate-placeholder-model-hint](B_20261217_1343_jiuwenmate-placeholder-model-hint.md) | B | 小九模型选择器静默丢弃未生效模型连接（占位 api_key 命中黑名单无引导） | ZHANgPP_ | 无独立 D：目录静默过滤契约（holes 保位 + name#index 寻址）不变的局部修复，仅透出被丢弃条目。 |
| [B_20261228_0903_model-settings-placeholder-badge](jiuwenswarm/channels/web/frontend/B_20261228_0903_model-settings-placeholder-badge.md) | B | 设置→模型 占位或不可用连接缺少行内警示 | xiaozouwyx | 无独立 D：复用 jiuwenmate 目录已落地的不可用分类（placeholder/incomplete/invalid），仅把分类抽到 common 并在 models.list 透出，前端按 reason 渲染徽章。 |

<a id="module-jiuwenswarm-server-management"></a>

## jiuwenswarm/server/management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261210_1112_config-string-boolean-boundaries](jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |

<a id="module-jiuwenswarm-server-personal_context"></a>

## jiuwenswarm/server/personal_context

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1943_personal-context-failure-detail](jiuwenswarm/server/B_20261124_1943_personal-context-failure-detail.md) | B | 个人知识空间采集失败只显示「采集失败」，无法定位失败阶段与失败文件 | openjiuwen_ai | 无独立 D：只修采集失败诊断信息的透出与展示，不改变采集调度、存储契约和授权流程；无独立设计。 |

<a id="module-jiuwenswarm-server-runtime"></a>

## jiuwenswarm/server/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261110_1849_group-lock-cancellation](jiuwenswarm/server/runtime/B_20261110_1849_group-lock-cancellation.md) | B | 群任务取消期间等待文件锁清理完成 | ShowHsiang | 无独立 D：修复现有群锁的取消清理契约，不新增管理器或调整任务并发策略。 |
| [B_20261116_1701_my-plugin-installed-only](jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261128_1329_group-reinstall-team-memory](jiuwenswarm/server/runtime/agent_adapter/B_20261128_1329_group-reinstall-team-memory.md) | B | 专家团重装后恢复团队记忆访问 | zhengpeng | 无独立 D：沿用稳定团队身份和显式成员管理契约。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261202_2318_agent-template-import-package-id](jiuwenswarm/server/runtime/B_20261202_2318_agent-template-import-package-id.md) | B | 专家导出后导入把显示名当包 ID 导致非法名导入失败且标识漂移 | CharlesWang2030 | 无独立 D：本次为专家包身份解析缺陷修复，沿用既有 agent_template 包规范，无独立设计文档 |
| [B_20261203_2358_expert-batch-metadata-off-loop](jiuwenswarm/server/runtime/B_20261203_2358_expert-batch-metadata-off-loop.md) | B | 批量邀请专家团的会话元数据读写移出事件循环 | yuanyujie1993 | 无独立 D：只把 expert_team_batch.py 中已有的同步会话元数据读写移到工作线程（读用 asyncio.to_thread，写在取消时等待完成），不改 team_helpers、锁、协议与读写顺序。 |
| [B_20261207_0902_swarm-request-latency](jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261207_1159_dll-guard-stream-context](jiuwenswarm/server/runtime/B_20261207_1159_dll-guard-stream-context.md) | B | DLL Guard 流式上下文关闭 | NickFuryXXX | 无独立 D：修复现有 DLL Guard 包装器的流式清理行为。 |
| [B_20261208_1745_revert-delete-abort](jiuwenswarm/runtime/B_20261208_1745_revert-delete-abort.md) | B | 放弃删除后恢复聊天接纳，向页面说明撤销依赖缺失 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_0831_revert-lock-cron-code-mode](jiuwenswarm/server/runtime/B_20261209_0831_revert-lock-cron-code-mode.md) | B | 工具撤销的工作区锁随轮次释放，定时任务不记录，code 模式接入 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_0843_revert-panel-and-request-errors](jiuwenswarm/channels/web/frontend/B_20261209_0843_revert-panel-and-request-errors.md) | B | 撤销面板的取消与入口、标点和原因的语言、请求错误码 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_0947_revert-action-text-in-page-language](jiuwenswarm/server/runtime/B_20261209_0947_revert-action-text-in-page-language.md) | B | 中文页面的撤销单和结果里动作说明、结果消息仍是英文 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_1031_revert-reason-list](jiuwenswarm/server/runtime/B_20261209_1031_revert-reason-list.md) | B | 中文页面里含分号的撤销原因仍显示英文 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261210_2036_portal-local-operator-session](jiuwenswarm/server/runtime/B_20261210_2036_portal-local-operator-session.md) | B | 个人版 Local Portal 未签发本机 Operator 会话 | xwh | 无独立 D：无独立 D；修复个人版 Local 连接未按现有 Portal 契约签发本机 Operator 会话的局部缺陷。 |
| [B_20261211_1117_acp-cross-process-resume](jiuwenswarm/server/runtime/B_20261211_1117_acp-cross-process-resume.md) | B | 修复 ACP 跨进程恢复时关闭会话装配器 | alan_cheng | 无独立 D：修复原生 ACP 已声明的持久会话恢复能力，沿用既有会话协议。 |
| [B_20261214_1948_single-expert-pause-resume](jiuwenswarm/agents/swarm/B_20261214_1948_single-expert-pause-resume.md) | B | 单专家暂停后旧回合将群聊任务卡改为中断 | weichenhao | D-20261208-0953-swarmchat-subtask-control（非本仓或待定位） |
| [B_20261214_2013_expert-team-pause-publication](jiuwenswarm/agents/swarm/B_20261214_2013_expert-team-pause-publication.md) | B | 专家团暂停时进度回复误作最终交付 | weichenhao | D-20261208-0953-swarmchat-subtask-control（非本仓或待定位） |
| [B_20261215_1436_agent-group-connector-install](jiuwenswarm/server/runtime/B_20261215_1436_agent-group-connector-install.md) | B | 专家团成员缺少连接器时导入仍显示已安装 | weichenhao | 无独立 D：依据 GitCode 8164 号工单修复既有导入与安装流程。 |
| [B_20261223_2339_work-http-video-memory](jiuwenswarm/agents/harness/common/memory/B_20261223_2339_work-http-video-memory.md) | B | Work 在 HTTP 连接初始化后补注册视频记忆工具 | ToNy_St4rk | 无独立 D：修复现有 Work 视频记忆工具在 HTTP 路径的装配和注册，无独立设计。 |
| [B_20261224_1938_expert-avatar-downloads](jiuwenswarm/server/runtime/B_20261224_1938_expert-avatar-downloads.md) | B | 专家目录头像通过签名下载降低响应体积 | zhangyaomaggie | 无独立 D：用户已批准工作区 expert-catalog-avatars 修订 2，复用专家团现有的签名下载契约。 |

<a id="module-jiuwenswarm-server-runtime-agent_adapter"></a>

## jiuwenswarm/server/runtime/agent_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_0946_ttse-codecheck-boundaries](jiuwenswarm/B_20261031_0946_ttse-codecheck-boundaries.md) | B | TTSE 相关 CodeCheck 受保护访问与关闭条件复杂度修复 | xinyang_bali | 无独立 D：按用户提供的 20 项 CodeCheck 清单修复实现边界，沿用当前 TTSE 通用运行契约，无独立 D。 |
| [B_20261031_1042_pr9317-review](jiuwenswarm/server/B_20261031_1042_pr9317-review.md) | B | PR 9317 插件模式校验与 Front 遗留启动链清理 | xinyang_bali | 无独立 D：根据 openJiuwen-bot 检视意见清理现有实现，不引入新接口或架构方案，无独立 D。 |
| [B_20261031_1053_atomgit-review](jiuwenswarm/server/B_20261031_1053_atomgit-review.md) | B | PR 9317 AtomGit 取消、补丁兼容与注销恢复修复 | xinyang_bali | 无独立 D：根据机器人检视修复现有资源生命周期和可选补丁边界，不引入独立方案。 |
| [B_20261106_1132_organization-round-cleanup](jiuwenswarm/agents/swarm/B_20261106_1132_organization-round-cleanup.md) | B | 组织回合澄清等待、失败尝试与初次建卡取消的收尾修复 | “ZhangRan-Zora | 无独立 D：按 PR 9636 三条检视意见修复既有组织生命周期边界，无独立设计。 |
| [B_20261117_0452_team-attach-subscription-inflight](jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261119_2249_deep-adapter-sync-build](jiuwenswarm/server/runtime/agent_adapter/B_20261119_2249_deep-adapter-sync-build.md) | B | DeepAdapter 冷启动同步构建阻塞事件循环 | yangzequ | 无独立 D：本次是对现有 DeepAdapter 创建链路的局部阻塞修复，无独立设计文档。 |
| [B_20261121_1545_team-pause-teardown-admission-race](jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261124_1214_skill-index-refresh-event-loop-block](jiuwenswarm/server/runtime/skill/B_20261124_1214_skill-index-refresh-event-loop-block.md) | B | Skill 安装与索引刷新同步 rglob 扫描阻塞 Worker 事件循环 | Xiangju Zhu | 无独立 D：针对异步事件循环被同步磁盘扫描阻塞的运行时缺陷修复，不改变外部 RPC 协议与 agent-data.json 产物格式，无独立前置设计文档。 |
| [B_20261124_1717_main-agent-template-trace](jiuwenswarm/server/runtime/agent_adapter/B_20261124_1717_main-agent-template-trace.md) | B | 企业版 Work、Code 的主 Agent Trace 显示默认名 | 垚垚 | 无独立 D：本次修复企业版 Work、Code 主 Agent 的 Trace 展示名，沿用现有会话配置与观测接口，无独立设计文档。 |
| [B_20261126_1045_ui-lang-over-yaml-zh](jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261126_1052_team-memory-rail-race](jiuwenswarm/server/runtime/agent_adapter/B_20261126_1052_team-memory-rail-race.md) | B | Team 订阅与用户请求并发卸载记忆 Rail | Wang Tao | 无独立 D：按已确认的最小修复方案恢复被动订阅和记忆生命周期契约，无独立新设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261127_1143_chat-reply-loss](jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1615_team-leader-context-usage](jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1245_minimal-workspace-binding](jiuwenswarm/B_20261128_1245_minimal-workspace-binding.md) | B | minimal 首次请求的工作目录绑定与实际输入不一致 | MengHan18 | 无独立 D：修正 minimal 首次目录绑定实现；不改变运行后禁止切换会话根目录的契约，不恢复旧 E2A 导入入口，无独立设计。 |
| [B_20261130_1527_manual-compact-tool-schema](jiuwenswarm/server/B_20261130_1527_manual-compact-tool-schema.md) | B | 手动压缩兼容无参数定义的智能体卡片 | l_x_d | 无独立 D：延续现有的手动压缩与用量查询契约，修正工具定义的统计转换。 |
| [B_20261130_2035_native-image-input-sdk-context](jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261130_2154_goal-stream-terminal-busy](jiuwenswarm/B_20261130_2154_goal-stream-terminal-busy.md) | B | Web 单 Agent Goal 已完成但输入区仍显示执行中 | lizhiyuan | 无独立 D：本次为既有 Web Goal 流状态机的竞态修复，沿用 goal.updated、chat.processing_status、request_id 与 metadata settle barrier 的现有契约，无独立设计文档。 |
| [B_20261201_1009_approval-resume-session-input](jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |
| [B_20261201_1432_existing-session-login-model-switch](jiuwenswarm/server/runtime/agent_adapter/B_20261201_1432_existing-session-login-model-switch.md) | B | 已有单 Agent 会话切换登录模型时清除旧模型选择 | XinchenZzz | 无独立 D：恢复单 Agent 会话已有选模契约，沿用请求级鉴权和会话元数据写入机制。 |
| [B_20261201_2001_code-capability-search](jiuwenswarm/server/runtime/agent_adapter/B_20261201_2001_code-capability-search.md) | B | Code 会话能力检索的恢复与热重载 | lin-xiaoyu | 无独立 D：依据对话中确认的修复方案与现有 Symphony 会话冻结约定，无独立设计文档。 |
| [B_20261201_2100_turn-language-follows-query](jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_1029_team-mcp-round-auth](jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261203_0854_team-reply-history](jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261203_2259_resolve-selection-live-config](jiuwenswarm/server/runtime/agent_adapter/B_20261203_2259_resolve-selection-live-config.md) | B | 个人版 resolve_selection 恢复按实时配置解析模型 | yuanyujie1993 | 无独立 D：恢复 `_resolve_stable_model` 已有的“编辑无需重启即生效”契约，企业版模板 catalog 行为不变，无独立设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [B_20261208_0913_7871-team-stream-cleanup](jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_2127_enterprise-team-model-selection](jiuwenswarm/server/runtime/agent_adapter/B_20261208_2127_enterprise-team-model-selection.md) | B | 企业版 Team 模型选择被本地目录 restore 成幽灵模型 | zmingh | 无独立 D：无独立 D；修复分两半：网关侧见 agent-gateway 仓 B_20261208_2134（企业模型目录，前端拿到正确模板 UUID）；本仓承担服务端选择透传主体修复。 |
| [B_20261209_1046_background-output-phase](jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261209_2119_response-language-auto-single-entry](jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| [B_20261210_1112_config-string-boolean-boundaries](jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [B_20261210_1554_ag-ui-synthetic-final](jiuwenswarm/server/runtime/agent_adapter/B_20261210_1554_ag-ui-synthetic-final.md) | B | AG-UI 客户端工具等待时的文本收尾冲突 | yukuanj | 无独立 D：局部修复，沿用宿主通过 execution.status 确认执行结果的契约。 |
| [B_20261210_2146_team-quota-notice-ui-language](jiuwenswarm/enterprise/config/B_20261210_2146_team-quota-notice-ui-language.md) | B | Team 配额 notice 跟随 UI 语言，不跟会话锁 | whds5279 | 无独立 D：无独立 D。沿用 preferred_language 偏好轨道与 chat.send ui_language；配额类 chat.notice 按操作者界面语拼句，不进入 resolve_turn_language_state。 |
| [B_20261211_1518_auto-follows-instruction-span](jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |
| [B_20261212_1634_ptc-code-adapter-composition](jiuwenswarm/B_20261212_1634_ptc-code-adapter-composition.md) | B | PTC Code 模式懒初始化丢失 PTCRail | yangzequ | [D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md) |
| [B_20261216_1159_team-request-stream-outcome](jiuwenswarm/server/runtime/session/B_20261216_1159_team-request-stream-outcome.md) | B | 团队业务请求交付终止性错误后误记成功 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| [B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim](jiuwenswarm/server/B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim.md) | B | 企业版 swarmflow 人工审批挂起期 run 因租约缺失失联：Pod 回收（形态 1）/ route 漂移回复投错 Pod（形态 2），回复投递 not_active | taoliankuan123 | 无独立 D：根因来自 2026-12-19 tlk 集群日志实锤（审批回复 not_active）+ 代码全链路静态分析；2026-12-21 补充形态 2（route 漂移投错 Pod）实证——同一会话完整时间线取证（gateway route/reply/target-gone + agent-runtime reconcile stale→idle + agent-core 600s 超时）。2026-12-21 按方案 1（worker 侧 run 存活期主动续租）+ 方案 2（adapter 淘汰豁免接通 team_manager 注册表）实施修复：jiuwenswarm 分支 fix/agentserver-run-keepalive-release（run_keepalive 扫描循环 + team_manager.active_runtime_session_ids 聚合查询 + cleanup_session_adapter 豁免 + team_helpers 接入），agent-runtime 分支 fix/session-touch-agentserver-release（mTLS enforce 放行 agentserver 角色调 /api/session/touch）；未实施 pod_id 自钉与 route 亲和钉回（最小化取舍，若 touch 循环回归断链则形态 2 可能重现，依赖回归测试守住）。 |
| [B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed](jiuwenswarm/server/B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed.md) | B | 企业版 swarmflow 审批回复送达后 UI 无反馈：后台 run 事件帧在 gateway WebChannel 全断 request-target-gone（缺陷 A）+ swarmflow_reply 被 worker 分发层吞掉未达适配器（缺陷 B） | taoliankuan123 | 无独立 D：2026-12-21 tlk 实测两笔 swarmflow 会话取证（B_20261219_1800 修复上线后的验证轮）。租约/保活层已被证实修复生效，本单记录其下游暴露出的两个独立缺陷：缺陷 A/B 均已定案并修复（2026-12-21）：缺陷 A 落在 agent-gateway release 分支 `fix/web-outbound-session-fallback-release`（3a9eb70c0，请求级目标失效后回退会话桶，develop 与 release 该策略一致、非 cherry-pick 缺失而是设计适配缺失）；缺陷 B 根因为多租户 AgentManager 池 TTL/LRU 淘汰 dispose 了宿主等待中 run 的 Manager（回复到达秒级触发 cleanup 的实测实锤），落在 jiuwenswarm `fix/agentserver-run-keepalive-release`（e62143a573，run 存活期续约池槽位，与租约续期同构）。 |
| [B_20261224_1419_mcp-prewarm-registration](jiuwenswarm/server/runtime/agent_adapter/B_20261224_1419_mcp-prewarm-registration.md) | B | Web 首轮重复启动已预热的 MCP，多服务串行等待 | zhongxiaotian | 无独立 D：直接修复已有启动预热复用契约，并让独立注册并发执行，未设独立设计。 |
| [B_20261225_1700_enterprise-preset-name-conflict](jiuwenswarm/server/runtime/mcp/B_20261225_1700_enterprise-preset-name-conflict.md) | B | 企业版预置连接器与广场/自定义同名后运行时身份冲突 | meizi6 | 无独立 D：依据企业连接器整体设计中运行时身份为 mcp.servers[].name 的约定，以及 GitCode issue 8876 的已确认处理规则；无独立 D 文档。 |
| [B_20261226_1210_custom-subagent-tool-activity-panel](jiuwenswarm/server/runtime/agent_adapter/B_20261226_1210_custom-subagent-tool-activity-panel.md) | B | 自定义子智能体工具调用与结果不在 Web 右侧面板显示 | yangtao | 无独立 D：修复子智能体活动事件上报与自定义子智能体工具解析，未设独立设计文档。 |
| [B_20261227_1753_dispatch-log-query-preview](jiuwenswarm/server/runtime/agent_adapter/B_20261227_1753_dispatch-log-query-preview.md) | B | 关闭 preview_user_content 后 dispatch 日志仍打出渲染信封的字符数 | xiaozouwyx | 无独立 D：只把 dispatch 日志的 query 预览来源改回用户原文，不改提示词渲染与投递内容，无独立设计。 |

<a id="module-jiuwenswarm-server-runtime-assets"></a>

## jiuwenswarm/server/runtime/assets

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261129_1726_builtin-skill-duplicate-install](jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [B_20261209_1453_enterprise_export_download_routing_triple](jiuwenswarm/common/B_20261209_1453_enterprise_export_download_routing_triple.md) | B | 企业版资产导出签发 verified 下载并补齐路由三元组 | whds5279 | 无独立 D：与 agent-gateway B_20261209_1436_enterprise_export_download 配套。企业导出避开 AgentOS 路径根，并把 group/bot/user 写入短效 URL。 |
| [B_20261214_2224_asset-import-staging-discard](jiuwenswarm/server/runtime/B_20261214_2224_asset-import-staging-discard.md) | B | 资产两阶段导入失败后暂存包残留到 TTL 才回收 | mengliang0116 | 无独立 D：修复方案由 issue 8399 给出并选定 discard 端点方向（方案 2），与技能上传既有回收链路（#6707 / f61f5ee23）同构，无独立设计文档。 |

<a id="module-jiuwenswarm-server-runtime-commands"></a>

## jiuwenswarm/server/runtime/commands

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1035_command-session-context](jiuwenswarm/server/B_20261130_1035_command-session-context.md) | B | server.run_command 未传递会话目录和模型快照 | 刘瑜 | 无独立 D：按现有会话查询和命令事件契约修复入口资料采集，无独立设计变更。 |
| [B_20261130_1423_web-composer-command-text](jiuwenswarm/server/B_20261130_1423_web-composer-command-text.md) | B | Web 带正文的 plan 与 fork 被误判为未知命令 | 刘瑜 | 无独立 D：修复 Web 普通消息与 Worker 命令入口冲突；2026-12-02 按明确需求扩展为恢复 0.2.8 的原文与未命中回退语义，无独立设计文档。 |

<a id="module-jiuwenswarm-server-runtime-design"></a>

## jiuwenswarm/server/runtime/design

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1755_canvas-runtime-push](jiuwenswarm/server/runtime/design/B_20261202_1755_canvas-runtime-push.md) | B | 建图成功后画布没有收到图和执行进度 | Huang, Zeyu | 无独立 D：沿用 Worker 已安装的运行时推送接口和既有画布事件协议。 |
| [B_20261214_1545_bgm-fallback-warning](jiuwenswarm/server/runtime/design/B_20261214_1545_bgm-fallback-warning.md) | B | BGM 生成失败后画布静默无提示，run 仍报 completed | BarakeelFanseuKamhoua | .agents/agent-docs/specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md（非本仓或待定位） |
| [B_20261215_1630_user-audio-reference-removal](jiuwenswarm/server/runtime/designer/B_20261215_1630_user-audio-reference-removal.md) | B | 设计模式上传参考音频后无法删除且 BGM 节点无法生成新音乐 | BarakeelFanseuKamhoua | 无独立 D：让用户参考音频与普通画布节点一样可删除，并在 BGM 节点有提示词时忽略全局上传音频捷径，沿用现有 user_references 元数据与参考节点重建契约，无独立设计文档。 |

<a id="module-jiuwenswarm-server-runtime-designer"></a>

## jiuwenswarm/server/runtime/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1156_design-mode-user-reference](jiuwenswarm/server/runtime/B_20261130_1156_design-mode-user-reference.md) | B | 设计模式下的用户参考图问题记录 | Huang, Zeyu | 无独立 D：按接手讨论沿用统一工作流，修复新建项目的参考图绑定、无人镜头、首帧及拒图错误处理。 |
| [B_20261202_1753_plan-validation-retry](jiuwenswarm/server/runtime/designer/B_20261202_1753_plan-validation-retry.md) | B | 建图最终校验遇到残缺 JSON 后直接结束 | Huang, Zeyu | 无独立 D：沿用建图校验与模型调用的既有契约。 |
| [B_20261210_1507_compose-audio-edges](jiuwenswarm/server/runtime/designer/B_20261210_1507_compose-audio-edges.md) | B | 修复断开音乐连线后成片仍混入 BGM | 一个不留意 | 无独立 D：用户明确要求以当前连边作为所有音乐来源参与成片的唯一拓扑依据，直接修复 Issue 8081，无独立设计。 |
| [B_20261215_1150_audio-output-label-node-name](jiuwenswarm/server/runtime/designer/B_20261215_1150_audio-output-label-node-name.md) | B | 设计模式 BGM 节点在画布与素材库中的名称不一致 | BarakeelFanseuKamhoua | 无独立 D：只把音频产出的 output_ref.label 对齐为画布节点名，并保持按 uri 文件名识别占位/用户参考的既有语义，无独立设计文档。 |
| [B_20261215_1630_user-audio-reference-removal](jiuwenswarm/server/runtime/designer/B_20261215_1630_user-audio-reference-removal.md) | B | 设计模式上传参考音频后无法删除且 BGM 节点无法生成新音乐 | BarakeelFanseuKamhoua | 无独立 D：让用户参考音频与普通画布节点一样可删除，并在 BGM 节点有提示词时忽略全局上传音频捷径，沿用现有 user_references 元数据与参考节点重建契约，无独立设计文档。 |

<a id="module-jiuwenswarm-server-runtime-designer-handlers"></a>

## jiuwenswarm/server/runtime/designer/handlers

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261214_1545_bgm-fallback-warning](jiuwenswarm/server/runtime/design/B_20261214_1545_bgm-fallback-warning.md) | B | BGM 生成失败后画布静默无提示，run 仍报 completed | BarakeelFanseuKamhoua | .agents/agent-docs/specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md（非本仓或待定位） |

<a id="module-jiuwenswarm-server-runtime-gateway_adapter"></a>

## jiuwenswarm/server/runtime/gateway_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_2035_native-image-input-sdk-context](jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261202_2305_desktop-export-zip-mime](jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| [B_20261214_1545_bgm-fallback-warning](jiuwenswarm/server/runtime/design/B_20261214_1545_bgm-fallback-warning.md) | B | BGM 生成失败后画布静默无提示，run 仍报 completed | BarakeelFanseuKamhoua | .agents/agent-docs/specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md（非本仓或待定位） |
| [B_20261215_1630_user-audio-reference-removal](jiuwenswarm/server/runtime/designer/B_20261215_1630_user-audio-reference-removal.md) | B | 设计模式上传参考音频后无法删除且 BGM 节点无法生成新音乐 | BarakeelFanseuKamhoua | 无独立 D：让用户参考音频与普通画布节点一样可删除，并在 BGM 节点有提示词时忽略全局上传音频捷径，沿用现有 user_references 元数据与参考节点重建契约，无独立设计文档。 |
| [B_20261224_1111_swarmflow-gate-config-get-empty-identity](jiuwenswarm/server/runtime/gateway_adapter/B_20261224_1111_swarmflow-gate-config-get-empty-identity.md) | B | 管理面 swarmflow 条件策略（user_id in ('test')）下 web 欢迎页工作流开关不显示：config.get 门禁信号以空身份解析策略 | taoliankuan123 | 无独立 D：修复现有门禁信号的身份透传缺口，不新增配置项或解析路径；策略存储、匹配器（e2a.match_expressions）与管理面下发链路均不动。front/TUI 面板路径（config_service）同单修复：get_panel 共享读维持空身份基线（_PANEL_READS 合并缓存要求身份无关），per-user 叠加移至 _handle_config_request 请求级（2026-12-24 检视意见采纳）。 |

<a id="module-jiuwenswarm-server-runtime-marketplace"></a>

## jiuwenswarm/server/runtime/marketplace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261116_2059_hub-package-root](jiuwenswarm/server/runtime/B_20261116_2059_hub-package-root.md) | B | Hub 安装把包内子资产 manifest 误判为多个包根 | openjiuwen_ai | 无独立 D：仅修正包根识别的深度判定，不改变 Hub 包格式、安装状态机与 marketplace 契约；无独立设计。 |
| [B_20261130_1519_app-publish-version-authority](jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| [B_20261201_1050_hub-install-state-lock](jiuwenswarm/server/runtime/marketplace/B_20261201_1050_hub-install-state-lock.md) | B | Hub 安装账本读-改-写缺乏跨进程锁导致安装记录丢失 | openjiuwen_ai | 无独立 D：复用同目录 extension_install_state 已有的事务与 portalocker 锁实现，属缺陷修复，无独立设计文档。 |
| [B_20261216_1506_skill-detail-limit](jiuwenswarm/server/runtime/marketplace/B_20261216_1506_skill-detail-limit.md) | B | Skill 发布时缺少 SkillHub 具体上传错误的中英文提示 | waunlee | 无独立 D：发布记录新增可选的错误原因和参数，复用现有发布流程与网页语言包。 |
| [B_20261223_1439_workspace-secrets](jiuwenswarm/server/runtime/B_20261223_1439_workspace-secrets.md) | B | 修复市场发布密钥明文存储与 MCP 凭据弱密钥问题 | kdgmpw | 无独立 D：用户确认方案 A，参照 GitCode PR 13020、13021，未单独立项设计。 |

<a id="module-jiuwenswarm-server-runtime-mcp"></a>

## jiuwenswarm/server/runtime/mcp

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261223_1439_workspace-secrets](jiuwenswarm/server/runtime/B_20261223_1439_workspace-secrets.md) | B | 修复市场发布密钥明文存储与 MCP 凭据弱密钥问题 | kdgmpw | 无独立 D：用户确认方案 A，参照 GitCode PR 13020、13021，未单独立项设计。 |
| [B_20261225_1700_enterprise-preset-name-conflict](jiuwenswarm/server/runtime/mcp/B_20261225_1700_enterprise-preset-name-conflict.md) | B | 企业版预置连接器与广场/自定义同名后运行时身份冲突 | meizi6 | 无独立 D：依据企业连接器整体设计中运行时身份为 mcp.servers[].name 的约定，以及 GitCode issue 8876 的已确认处理规则；无独立 D 文档。 |

<a id="module-jiuwenswarm-server-runtime-session"></a>

## jiuwenswarm/server/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261125_0115_cron-pin-sidebar-blackhole](jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |
| [B_20261126_0954_native-npc-team-first-turn](jiuwenswarm/server/runtime/session/B_20261126_0954_native-npc-team-first-turn.md) | B | 原生 NPC 队伍首轮发言失败 | kdgmpw | 无独立 D：修复现有原生 NPC Team 装配契约。 |
| [B_20261126_1308_session-metadata-corrupted-marker](jiuwenswarm/server/runtime/session/B_20261126_1308_session-metadata-corrupted-marker.md) | B | 损坏 metadata.json 的会话在列表中伪装成合法旧会话，团队身份字段静默丢失 | zhangpu | 无独立 D：防御性呈现契约修复，复用 _read_metadata 既有读路径补显式失败状态并在合成层打标、投影层透传，无独立设计文档。 |
| [B_20261126_1628_upload-doc-block-auto-title](jiuwenswarm/B_20261126_1628_upload-doc-block-auto-title.md) | B | 会话自动标题被【上传文档】协议块污染 | whds5279 | 无独立 D：修复既有标题生成与上传协议块注入的跨层契约冲突，不引入新方案。 |
| [B_20261127_1143_chat-reply-loss](jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1615_team-leader-context-usage](jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261130_1415_windows-project-dir-alias](jiuwenswarm/server/runtime/session/B_20261130_1415_windows-project-dir-alias.md) | B | Windows 项目目录尾点/尾空格别名绕过创建查重 | taozhenyu | 无独立 D：对现有项目目录唯一性契约的小范围实现修复，无独立设计文档。 |
| [B_20261130_1510_context-snapshot-lock](jiuwenswarm/server/runtime/session/B_20261130_1510_context-snapshot-lock.md) | B | 上下文快照慢刷盘占用会话锁，导致原生消息落盘超时 | 刘瑜 | 无独立 D：修正现有持久化锁的范围，保留快照格式、原生 checkpoint 提交权威及生命周期围栏，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261201_1550_cross-session-reply](jiuwenswarm/server/runtime/session/B_20261201_1550_cross-session-reply.md) | B | 跨会话消息的结果只靠目标模型自觉回传，发送方等不到下文 | zhiwen | 无独立 D：在跨会话消息既有设计（单向投递、目标需要回信时自行调用发送工具）之上，新增由平台保证的可选回传；无独立设计文档，取舍记录在本文。 |
| [B_20261201_2100_turn-language-follows-query](jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_0036_closed-document-rejects-messages](jiuwenswarm/server/runtime/session/B_20261202_0036_closed-document-rejects-messages.md) | B | 文档关闭后，另一个文档仍能给它的对话发任务 | zhiwen | 无独立 D：会话间消息的既有校验链不变，在发送入口和执行前各加一项文档是否打开的检查。无独立设计文档，取舍记录在本文。 |
| [B_20261202_1702_macos-git-availability](jiuwenswarm/server/runtime/session/B_20261202_1702_macos-git-availability.md) | B | 修复 macOS 项目 Git 不可用时的分支名误报 | kdgmpw | 无独立 D：修复现有项目 Git 接口的错误归类，沿用项目与会话管理文档定义的 Git 状态。 |
| [B_20261203_0854_team-reply-history](jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261207_0902_swarm-request-latency](jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261208_1431_session-list-prewarm](jiuwenswarm/server/runtime/session/B_20261208_1431_session-list-prewarm.md) | B | 预热标记目录进入会话列表 | kdgmpw | 无独立 D：恢复现有会话 ID 契约的小范围修复。 |
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261214_1425_session-burst-backpressure](jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |

<a id="module-jiuwenswarm-server-runtime-skill"></a>

## jiuwenswarm/server/runtime/skill

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261103_0936_skill-action-param-type-validation](jiuwenswarm/server/runtime/skill/B_20261103_0936_skill-action-param-type-validation.md) | B | 技能安装/更新/卸载入口参数类型校验缺失修复 | openjiuwen_ai | 无独立 D：三个入口的参数契约（string 标识、boolean force）已由前端 webHttpClient 与 EnterpriseSkillSourcePanel 既有调用形态声明，本次为入口 类型校验层缺失的补接，无独立设计。 |
| [B_20261103_1636_builtin-catalog-upgrade](jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [B_20261116_1412_skill-import-validation-and-list](jiuwenswarm/server/runtime/skill/B_20261116_1412_skill-import-validation-and-list.md) | B | 技能导入元数据与 ZIP 路径安全校验修复 | zhangzhongteng | 无独立 D：用户确认统一个人版技能导入和市场安装的元数据校验，并修复 ZIP 原始文件名及路径检查；无独立设计。 |
| [B_20261117_1019_skill-upload-temp-leak](jiuwenswarm/server/runtime/skill/B_20261117_1019_skill-upload-temp-leak.md) | B | 技能导入的两阶段上传临时目录永久残留 | mengliang0116 | 无独立 D：两阶段上传缺少文件生命周期归属，属实现缺陷的小范围修复，不引入新的架构设计；接口与生命周期契约记录在本文。 |
| [B_20261124_1214_skill-index-refresh-event-loop-block](jiuwenswarm/server/runtime/skill/B_20261124_1214_skill-index-refresh-event-loop-block.md) | B | Skill 安装与索引刷新同步 rglob 扫描阻塞 Worker 事件循环 | Xiangju Zhu | 无独立 D：针对异步事件循环被同步磁盘扫描阻塞的运行时缺陷修复，不改变外部 RPC 协议与 agent-data.json 产物格式，无独立前置设计文档。 |
| [B_20261126_1750_source-skill-display-name-ledger](jiuwenswarm/server/runtime/skill/B_20261126_1750_source-skill-display-name-ledger.md) | B | 企业源技能广场改名后账本 display_name 冻结及前后端展示优先级不一致 | meizi6 | 无独立 D：线上缺陷（Issue |
| [B_20261129_1726_builtin-skill-duplicate-install](jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| [B_20261201_1448_skill-uninstall-remove-failure](jiuwenswarm/server/runtime/skill/B_20261201_1448_skill-uninstall-remove-failure.md) | B | 技能卸载删除目录失败仍返回成功 | liujiayu75 | 无独立 D：无独立 D；在既有 skills.uninstall 返回契约内补齐删除失败语义，不改变成功路径。 |
| [B_20261201_1627_skill-description-scalar-coercion](jiuwenswarm/server/B_20261201_1627_skill-description-scalar-coercion.md) | B | 技能 description 为 YAML 对象时前端渲染崩溃 | gunner_beat | 无独立 D：对 SKILL.md frontmatter 解析契约的坏数据防御补齐，无跨模块契约变化，无独立设计。 |
| [B_20261207_1111_batch-shared-origin](jiuwenswarm/server/runtime/skill/B_20261207_1111_batch-shared-origin.md) | B | 批量卸载把共享 local 来源当成唯一身份 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](../designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) |
| [B_20261207_1715_teamskills-force-remove-failure](jiuwenswarm/server/runtime/skill/B_20261207_1715_teamskills-force-remove-failure.md) | B | Team Skills Hub force 初始化删除失败仍返回成功 | liujiayu75 | 无独立 D：无独立 D；在既有 Team Skills Hub init 返回契约内补齐删除失败语义，不改变成功路径。 |
| [B_20261224_1416_skill-delivery-metadata](jiuwenswarm/agents/harness/common/tools/B_20261224_1416_skill-delivery-metadata.md) | B | 技能包交付前缺少 SKILL.md 元数据校验 | zhangmeiliang | 无独立 D：交付前复用既有导入元数据校验，沿用文件卡片和下载令牌协议。 |

<a id="module-jiuwenswarm-server-supervisor"></a>

## jiuwenswarm/server/supervisor

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261107_1505_6226-forwarding-replay](jiuwenswarm/server/supervisor/B_20261107_1505_6226-forwarding-replay.md) | B | 历史回放触发转发队列溢出及前端计时不收尾 | kdgmpw | 无独立 D：对现有有界转发及前端终态处理的小范围修复，无独立设计。 |
| [B_20261110_1042_issue6191-ipc-recovery](jiuwenswarm/server/ipc/B_20261110_1042_issue6191-ipc-recovery.md) | B | IPC 突发积压与降级就绪重连导致 Runtime 失败 | 刘瑜 | 无独立 D：对现有有界 IPC 和 Runtime 恢复状态机的小范围修复，无独立设计。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261204_1054_worker-fingerprint-retirement-restart](jiuwenswarm/server/supervisor/B_20261204_1054_worker-fingerprint-retirement-restart.md) | B | Worker 指纹变化后退役完成仍阻断重启 | 刘瑜 | 无独立 D：修复现有常驻 Worker 替换路径，不改变进程归属验证、IPC 协议或最终关闭的成功标准，无独立设计。 |
| [B_20261204_1057_control-thread-isolation](jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [B_20261204_2243_worker-lease-release-race](jiuwenswarm/server/supervisor/B_20261204_2243_worker-lease-release-race.md) | B | 强制结束 Worker 后立即检查生命周期租约导致替换偶发失败 | zzhang-fr | 无独立 D：只把退役后的租约检查从单次尝试改为在原有截止时间内轮询，不改变进程归属验证、IPC 协议或关闭成功标准，无独立设计。 |
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261214_1425_session-burst-backpressure](jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |

<a id="module-jiuwenswarm-server-utils"></a>

## jiuwenswarm/server/utils

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_1840_diff-git-output-utf8-decoding](jiuwenswarm/server/utils/B_20261204_1840_diff-git-output-utf8-decoding.md) | B | DiffService 的 git 输出严格 UTF-8 解码导致变更信息丢失 | openjiuwen_ai | 无独立 D：局部修复对齐同文件与 project_git.py 既有的 errors="replace" 约定，无独立设计。 |
| [B_20261209_1046_background-output-phase](jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |

<a id="module-jiuwenswarm-server-worker"></a>

## jiuwenswarm/server/worker

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261105_1518_worker-dispatch-slot-accounting](jiuwenswarm/server/worker/B_20261105_1518_worker-dispatch-slot-accounting.md) | B | Worker 派发容量排除已返回的 handler | kdgmpw | 无独立 D：按会话中确认的最小修复方案调整 Worker 内部计数。 |
| [B_20261124_2055_tui-config-get-contract](jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261202_1713_frozen-management-adapter-imports](scripts/B_20261202_1713_frozen-management-adapter-imports.md) | B | 修复冻结包缺失按模块名加载的管理适配器 | jackma547 | 无独立 D：打包配置遗漏动态导入模块的缺陷修复，沿用既有 hidden imports 契约，无独立设计文档。 |
| [B_20261203_1615_team-round-status-owner](jiuwenswarm/channels/web/frontend/B_20261203_1615_team-round-status-owner.md) | B | Team 终态恢复与下一轮状态归属修复 | 刘瑜 | 无独立 D：修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。 |
| [B_20261204_1057_control-thread-isolation](jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [B_20261207_0902_swarm-request-latency](jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261208_1200_cron-command-replayed-on-chat-reopen](jiuwenswarm/server/worker/B_20261208_1200_cron-command-replayed-on-chat-reopen.md) | B | 重开聊天使已撤销的定时提醒重新出现 | Song Haoran | 无独立 D：修复会话恢复时重复投递定时命令的实际故障。 |
| [B_20261209_1046_background-output-phase](jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |
| [B_20261209_1932_session_startup_latency](jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261214_1425_session-burst-backpressure](jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |
| [B_20261218_0958_team-quota-dispatch](jiuwenswarm/server/worker/B_20261218_0958_team-quota-dispatch.md) | B | 企业版团队配额查询未到达配额处理器 | xiaoxd16 | 无独立 D：恢复已有团队配额查询的请求分发，沿用现有协议和配额规则。 |
| [B_20261221_1122_team-catalog-quota-deleted-session](jiuwenswarm/B_20261221_1122_team-catalog-quota-deleted-session.md) | B | 企业版新建任务与团队面板报「配额状态不可用 / session was permanently deleted」 | zmingh | 无独立 D：无独立 D，跨两仓定点修复；网关侧目录态分流见 agent-gateway B_20261221_1122_team-catalog-quota-deleted-session。 |
| [B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed](jiuwenswarm/server/B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed.md) | B | 企业版 swarmflow 审批回复送达后 UI 无反馈：后台 run 事件帧在 gateway WebChannel 全断 request-target-gone（缺陷 A）+ swarmflow_reply 被 worker 分发层吞掉未达适配器（缺陷 B） | taoliankuan123 | 无独立 D：2026-12-21 tlk 实测两笔 swarmflow 会话取证（B_20261219_1800 修复上线后的验证轮）。租约/保活层已被证实修复生效，本单记录其下游暴露出的两个独立缺陷：缺陷 A/B 均已定案并修复（2026-12-21）：缺陷 A 落在 agent-gateway release 分支 `fix/web-outbound-session-fallback-release`（3a9eb70c0，请求级目标失效后回退会话桶，develop 与 release 该策略一致、非 cherry-pick 缺失而是设计适配缺失）；缺陷 B 根因为多租户 AgentManager 池 TTL/LRU 淘汰 dispose 了宿主等待中 run 的 Manager（回复到达秒级触发 cleanup 的实测实锤），落在 jiuwenswarm `fix/agentserver-run-keepalive-release`（e62143a573，run 存活期续约池槽位，与租约续期同构）。 |
| [B_20261226_1210_custom-subagent-tool-activity-panel](jiuwenswarm/server/runtime/agent_adapter/B_20261226_1210_custom-subagent-tool-activity-panel.md) | B | 自定义子智能体工具调用与结果不在 Web 右侧面板显示 | yangtao | 无独立 D：修复子智能体活动事件上报与自定义子智能体工具解析，未设独立设计文档。 |

<a id="module-packages-jiuwenswarm-office-addin"></a>

## packages/jiuwenswarm-office-addin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0036_slash-command-plain-notice](packages/jiuwenswarm-office-addin/B_20261202_0036_slash-command-plain-notice.md) | B | 侧边栏输入 /plan、/fork 显示红色 COMMAND_UNKNOWN 错误 | zhiwen | 无独立 D：侧边栏把一轮失败映射为提示的既有方式不变，只新增一种普通提示。无独立设计文档，取舍记录在本文。 |
| [B_20261202_1120_wps-closed-document-leaves](packages/jiuwenswarm-office-addin/B_20261202_1120_wps-closed-document-leaves.md) | B | WPS 关闭的文档仍挂在打开的文件列表里，名称显示为 null | zhiwen | 无独立 D：文档登记靠侧边栏续租、租约到期即撤销的既有约定不变；WPS 侧边栏在文档关闭后自己停止续租，文档再打开时重新登记。无独立设计文档，取舍记录在本文。 |
| [B_20261204_1500_word-edit-card-undo](packages/jiuwenswarm-office-addin/B_20261204_1500_word-edit-card-undo.md) | B | Office Word 中"直接修改"的建议卡片点撤销报"edited since"，撤不回 | zhiwen | 无独立 D：建议卡片用书签记下改动范围、撤销时按书签恢复的既有方式不变，只修正书签覆盖的范围。无独立设计文档，取舍记录在本文。 |

<a id="module-sandbox-service"></a>

## sandbox-service

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261228_1730_jiuwenbox-gateway-idle-evict](jiuwenswarm/server/B_20261228_1730_jiuwenbox-gateway-idle-evict.md) | B | AgentServer 网关 idle 驱逐误删仍在使用的 jiuwenbox 共享沙箱 | hanjiahui | 无独立 D：无独立设计文档。根因与主修复在 agent-core 沙箱网关；本仓只同步 idle_ttl_seconds 注释，使其与 Box reaper 回收语义一致。主修复记录见 agent-core B_20261228_1730_jiuwenbox-gateway-idle-evict。 |

<a id="module-scripts"></a>

## scripts

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |
| [B_20261118_1150_memory-frozen-registration](scripts/B_20261118_1150_memory-frozen-registration.md) | B | 修复冻结后端中 JiuwenMemory 动态实现漏包 | ToNy_St4rk | 无独立 D：按已确认的发布包故障进行局部打包修复，不改变 Memory 的公共接口或运行时配置契约。 |
| [B_20261125_2150_windows-installer-restore-bootstrap](scripts/B_20261125_2150_windows-installer-restore-bootstrap.md) | B | Windows 安装器恢复进程隔离初始化与分派测试修正 | XinchenZzz | 无独立 D：对 Issue 7056 已有恢复事务的局部故障修复及测试适配，没有新增独立设计。 |
| [B_20261130_2035_native-image-input-sdk-context](jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261202_1713_frozen-management-adapter-imports](scripts/B_20261202_1713_frozen-management-adapter-imports.md) | B | 修复冻结包缺失按模块名加载的管理适配器 | jackma547 | 无独立 D：打包配置遗漏动态导入模块的缺陷修复，沿用既有 hidden imports 契约，无独立设计文档。 |
| [B_20261203_1908_frozen-python-script-import](jiuwenswarm/channels/desktop/B_20261203_1908_frozen-python-script-import.md) | B | 桌面 EXE 启动 Python 脚本时恢复同目录导入 | kdgmpw | 无独立 D：局部修复使现有冻结脚本执行入口沿用 Python 的脚本目录搜索行为。 |
| [B_20261216_1327_memory-client-mcp-bundle](scripts/B_20261216_1327_memory-client-mcp-bundle.md) | B | 修复桌面包遗漏第三方 Agent 记忆 MCP 桥接模块 | y00841611 | 无独立 D：修复既有 Local MCP 接入及发布验证，不改变公共接口或自动接管已有记忆服务。 |

<a id="module-session-management"></a>

## session-management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_team-idle-marker-lost-finalize-race](openjiuwen-core/B_20261209_team-idle-marker-lost-finalize-race.md) | B | Team 轮次未提交带版本的空闲状态，客户端持续显示执行中 | douran | 待核实 |
| [B_20261215_1039_team-observer-round-state](jiuwenswarm/server/runtime/session/B_20261215_1039_team-observer-round-state.md) | B | 集群首轮挂流提前置闲与后续轮次恢复漏提交 | douran | [D-20261207-1057-session-execution-state-boundaries](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| [B_20261218_1013_web-unanswered-clarification-admission](jiuwenswarm/server/runtime/B_20261218_1013_web-unanswered-clarification-admission.md) | B | Unanswered clarification blocks fresh Web chat input | Chu Phan Hien | 无独立 D：Restores existing fresh-input and explicit-answer semantics using the existing continuation recovery path. No independent design or wire contract change. |
| [B_20261218_1454_native-context-checkpoint](jiuwenswarm/server/runtime/session/B_20261218_1454_native-context-checkpoint.md) | B | 移除与 Core 步骤检查点重复的 Swarm 上下文快照写入 | 刘瑜 | 无独立 D：沿用 Core 的 S_02_session-step-checkpoints 和 Swarm 的历史回放、审批恢复契约，无独立设计。 |
| [B_20261222_1545_cron-failure-duplicate-history](jiuwenswarm/server/runtime/session/B_20261222_1545_cron-failure-duplicate-history.md) | B | 定时任务失败补写重复写入 chat.error 与 chat.request_completed | liangfuqi | 无独立 D：修复现有错误历史去重契约在 EventBus 平台写入路径的缺口，并补充失败类 completion 的请求级去重，无独立设计文档。 |
| [RECHECK_20261209_live-stack-bugs](RECHECK_20261209_live-stack-bugs.md) | B | 真实栈复核 Bug 清单（2026-12-09） | douran | 待核实 |

<a id="module-skill-management"></a>

## skill-management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261214_1104_taxonomy-build-budget](jiuwenswarm/server/runtime/skill/B_20261214_1104_taxonomy-build-budget.md) | B | 配置专家目录导致小规模分类索引构建 | lin-xiaoyu | 无独立 D：按 Issue 8177 确认技能与专家合计的构建预算，沿用既有 RPC，无独立设计文档。 |
| [B_20261230_1158_swarm-skill-expert-publish-check](jiuwenswarm/server/runtime/skill/B_20261230_1158_swarm-skill-expert-publish-check.md) | B | SwarmSkill 缺少专家依赖发布检查 | wangcan103 | 无独立 D：用户已在会话中确认只限制 SwarmSkill Python 脚本中的直接专家引用，本次小范围实现没有独立 D 文档。 |
| [B_20261230_1758_skill-graph-polling](jiuwenswarm/server/runtime/skill/B_20261230_1758_skill-graph-polling.md) | B | 技能图谱面板轮询进度时反复扫描技能目录 | lin-xiaoyu | 无独立 D：沿用既有状态查询和构建日志，修复 Issue 7645，无独立设计文档。 |

<a id="module-symphony-integration"></a>

## symphony-integration

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261214_1104_taxonomy-build-budget](jiuwenswarm/server/runtime/skill/B_20261214_1104_taxonomy-build-budget.md) | B | 配置专家目录导致小规模分类索引构建 | lin-xiaoyu | 无独立 D：按 Issue 8177 确认技能与专家合计的构建预算，沿用既有 RPC，无独立设计文档。 |
| [B_20261215_1544_symphony-subagent-todo](jiuwenswarm/agents/harness/common/rails/B_20261215_1544_symphony-subagent-todo.md) | B | Symphony 子智能体提交产物后待办仍显示进行中 | lin-xiaoyu | 无独立 D：复用子智能体已有的待办存储和活动事件，沿用节点产物提交契约。 |
| [B_20261216_1145_skill-retrieval-loop](jiuwenswarm/B_20261216_1145_skill-retrieval-loop.md) | B | 团队恢复期间 Skill 扫描占用业务事件循环 | lin-xiaoyu | 无独立 D：按用户已确认的跨仓修复方案实施，未独立创建 D 文档。 |
| [B_20261222_1038_symphony-missing-graph-snapshot](jiuwenswarm/runtime/B_20261222_1038_symphony-missing-graph-snapshot.md) | B | 无图快照时跳过无效的 Symphony 演化提交 | lin-xiaoyu | D-20261221-1454-compose-experience（非本仓或待定位） |
| [B_20261230_1758_skill-graph-polling](jiuwenswarm/server/runtime/skill/B_20261230_1758_skill-graph-polling.md) | B | 技能图谱面板轮询进度时反复扫描技能目录 | lin-xiaoyu | 无独立 D：沿用既有状态查询和构建日志，修复 Issue 7645，无独立设计文档。 |

<a id="module-team-agent"></a>

## team-agent

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261216_1641_clip-order-video-references](jiuwenswarm/server/runtime/designer/B_20261216_1641_clip-order-video-references.md) | B | 修复重跑背景音乐后镜头被串联为视频参考 | Huang, Zeyu | 无独立 D：修复现有分镜排序与画布素材输入的语义冲突，沿用镜头独立生成的约定，无独立设计。 |
| [B_20261217_1611_design-media-worker-timeouts](jiuwenswarm/server/runtime/designer/B_20261217_1611_design-media-worker-timeouts.md) | B | 修复 Design 长程任务 Agent 遗漏超时覆写 | Huang, Zeyu | 无独立 D：修复已有媒体生成流程的超时配置，沿用各模型的执行时限，无独立设计。 |

<a id="module-tests-fixtures-ttse_plugin"></a>

## tests/fixtures/ttse_plugin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |

<a id="module-tests-unit_tests-agentserver"></a>

## tests/unit_tests/agentserver

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |
| [B_20261031_1048_ttse-core-dependent-ut](tests/unit_tests/agentserver/B_20261031_1048_ttse-core-dependent-ut.md) | B | 暂时移除依赖未合入 core 工厂能力的插件 UT | xinyang_bali | 无独立 D：用户明确要求暂时删除依赖 core 的相关 UT，不调整依赖或运行实现，无独立 D。 |
| [B_20261116_1701_my-plugin-installed-only](jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261117_1050_adapter-ut-fixtures](tests/unit_tests/agentserver/B_20261117_1050_adapter-ut-fixtures.md) | B | 图片降级提示与付费搜索 UT 的测试替身和断言漂移 | TwZhang | 无独立 D：根据用户提供的 UT 报告修正测试替身及副作用断言，无独立设计。 |
| [B_20261124_2055_tui-config-get-contract](jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261203_2358_expert-batch-metadata-off-loop](jiuwenswarm/server/runtime/B_20261203_2358_expert-batch-metadata-off-loop.md) | B | 批量邀请专家团的会话元数据读写移出事件循环 | yuanyujie1993 | 无独立 D：只把 expert_team_batch.py 中已有的同步会话元数据读写移到工作线程（读用 asyncio.to_thread，写在取消时等待完成），不改 team_helpers、锁、协议与读写顺序。 |
| [B_20261224_1111_swarmflow-gate-config-get-empty-identity](jiuwenswarm/server/runtime/gateway_adapter/B_20261224_1111_swarmflow-gate-config-get-empty-identity.md) | B | 管理面 swarmflow 条件策略（user_id in ('test')）下 web 欢迎页工作流开关不显示：config.get 门禁信号以空身份解析策略 | taoliankuan123 | 无独立 D：修复现有门禁信号的身份透传缺口，不新增配置项或解析路径；策略存储、匹配器（e2a.match_expressions）与管理面下发链路均不动。front/TUI 面板路径（config_service）同单修复：get_panel 共享读维持空身份基线（_PANEL_READS 合并缓存要求身份无关），per-user 叠加移至 _handle_config_request 请求级（2026-12-24 检视意见采纳）。 |

<a id="module-tests-unit_tests-common"></a>

## tests/unit_tests/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261118_1127_tui-env-atomic-write](jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |

<a id="module-tests-unit_tests-gateway"></a>

## tests/unit_tests/gateway

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1038_cron-migration-ut](tests/unit_tests/B_20261031_1038_cron-migration-ut.md) | B | cron 会话迁移的实时流测试与类清点兼容修复 | kdgmpw | 无独立 D：对现有测试契约和解释器兼容性的小范围修复，无独立设计。 |
| [B_20261124_2055_tui-config-get-contract](jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |

<a id="module-tests-unit_tests-personal_context"></a>

## tests/unit_tests/personal_context

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1038_cron-migration-ut](tests/unit_tests/B_20261031_1038_cron-migration-ut.md) | B | cron 会话迁移的实时流测试与类清点兼容修复 | kdgmpw | 无独立 D：对现有测试契约和解释器兼容性的小范围修复，无独立设计。 |

<a id="module-tests-unit_tests-server"></a>

## tests/unit_tests/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261110_1849_group-lock-cancellation](jiuwenswarm/server/runtime/B_20261110_1849_group-lock-cancellation.md) | B | 群任务取消期间等待文件锁清理完成 | ShowHsiang | 无独立 D：修复现有群锁的取消清理契约，不新增管理器或调整任务并发策略。 |
| [B_20261224_1111_swarmflow-gate-config-get-empty-identity](jiuwenswarm/server/runtime/gateway_adapter/B_20261224_1111_swarmflow-gate-config-get-empty-identity.md) | B | 管理面 swarmflow 条件策略（user_id in ('test')）下 web 欢迎页工作流开关不显示：config.get 门禁信号以空身份解析策略 | taoliankuan123 | 无独立 D：修复现有门禁信号的身份透传缺口，不新增配置项或解析路径；策略存储、匹配器（e2a.match_expressions）与管理面下发链路均不动。front/TUI 面板路径（config_service）同单修复：get_panel 共享读维持空身份基线（_PANEL_READS 合并缓存要求身份无关），per-user 叠加移至 _handle_config_request 请求级（2026-12-24 检视意见采纳）。 |

<a id="module-tests-unit_tests-server-extensions"></a>

## tests/unit_tests/server/extensions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |

<a id="module-web-ui"></a>

## web-ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261212_1152_xlsx-single-cell-range](jiuwenswarm/channels/web/frontend/B_20261212_1152_xlsx-single-cell-range.md) | B | XLSX 产物预览因单个单元格的条件格式而加载失败 | taozhenyu | 无独立 D：修复既有 XLSX 预览对单格引用的解析，沿用现有工作簿模型和条件格式规则。 |
| [B_20261220_0435_heartbeat-max-runs-input](jiuwenswarm/channels/web/frontend/B_20261220_0435_heartbeat-max-runs-input.md) | B | 清空心跳任务的最大触发次数会意外开启不限次数 | taozhenyu | 无独立 D：沿用心跳任务的次数上限和不限次数开关契约，仅修正表单编辑行为，无独立设计。 |
| [B_20261221_1625_theme-surface-slots](jiuwenswarm/channels/web/frontend/B_20261221_1625_theme-surface-slots.md) | B | 主题壁纸下项目目录条透明度与输入框不一致，侧栏、悬停和对话气泡不跟随主题 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 的配色部件，只扩展其 tokens 白名单并修正样式读取的变量，无独立 D。 |
| [B_20261222_1604_rsi-rea-theme-background](jiuwenswarm/channels/web/frontend/B_20261222_1604_rsi-rea-theme-background.md) | B | 主题壁纸下 RSI 与逆向工程页面不显示背景，抽屉和全屏画布透出下层内容 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 的半透明派生，只把两个页面写死的颜色改为读取已有的表面变量，无独立 D。 |
| [B_20261222_1803_knowledge-memory-theme-background](jiuwenswarm/channels/web/frontend/B_20261222_1803_knowledge-memory-theme-background.md) | B | 主题壁纸下知识页与记忆管理页不显示背景 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 的半透明派生，知识页改读已有的表面变量，记忆页把同一组变量传给内嵌的 Portal 文档，无独立 D。 |
| [B_20261222_1818_capacity-notice-on-session-create](jiuwenswarm/channels/web/frontend/B_20261222_1818_capacity-notice-on-session-create.md) | B | 并发名额已满时新建对话只提示创建失败，不给容量原因 | wangmingqi | 无独立 D：只在 Web 界面给已有的容量类错误补一条可辨认的提示，不改前后端契约，无独立设计。 |
| [B_20261223_1725_popup-surface-slot](jiuwenswarm/channels/web/frontend/B_20261223_1725_popup-surface-slot.md) | B | 主题壁纸下弹出层随面板不透明度变透明，内容重叠看不清 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 已有的弹出层变量，修正各弹出层读取的变量，并把它加入 tokens 白名单，无独立 D。 |
| [B_20261224_2002_symphony-mermaid-labels](jiuwenswarm/channels/web/B_20261224_2002_symphony-mermaid-labels.md) | B | 编排流程图遇到带引号的节点标签时回退为源码 | lin-xiaoyu | 无独立 D：修复既有编排工具结果的前端展示，沿用 planned_graph 数据格式，无独立设计。 |
| [B_20261225_1727_system-plugin-dependency-cycles](jiuwenswarm/extensions_v2/B_20261225_1727_system-plugin-dependency-cycles.md) | B | 系统插件循环依赖重复提示与单独开启时遗漏关联插件 | lizhiyuan | 无独立 D：修复现有系统插件冲突弹窗，处理范围和兼容协议见包管理规约 S_02 及模块冲突检测设计。 |
| [B_20261228_2227_a4p-recursive-directory-scopes](jiuwenswarm/agents/harness/common/a4p/B_20261228_2227_a4p-recursive-directory-scopes.md) | B | A4P 目录汇总重复申请与递归文件范围 | yukuanj | 无独立 D：按问题 GitHub-16341 的截图、现有文件授权逻辑与用户确认的四工具递归范围修复，无独立设计文档。 |
| [B_20261230_1158_swarm-skill-expert-publish-check](jiuwenswarm/server/runtime/skill/B_20261230_1158_swarm-skill-expert-publish-check.md) | B | SwarmSkill 缺少专家依赖发布检查 | wangcan103 | 无独立 D：用户已在会话中确认只限制 SwarmSkill Python 脚本中的直接专家引用，本次小范围实现没有独立 D 文档。 |
| [B_20261230_1450_external-expert-avatar-badge](jiuwenswarm/channels/web/frontend/B_20261230_1450_external-expert-avatar-badge.md) | B | SwarmFlow 第三方 Harness 专家缺少星标 | wangcan103 | 无独立 D：修复已有专家头像标识在外部运行时下的遗漏，不引入独立设计。 |
| [B_20261231_1141_single-file-picker](jiuwenswarm/channels/desktop/B_20261231_1141_single-file-picker.md) | B | 修复单文件选择误开父目录并支持按后缀过滤 | lizhiyuan | 无独立 D：问题单 8759 修复现有单文件选择接口，未单独立项设计。 |
| [B_20261230_1758_skill-graph-polling](jiuwenswarm/server/runtime/skill/B_20261230_1758_skill-graph-polling.md) | B | 技能图谱面板轮询进度时反复扫描技能目录 | lin-xiaoyu | 无独立 D：沿用既有状态查询和构建日志，修复 Issue 7645，无独立设计文档。 |
| [RECHECK_20261209_live-stack-bugs](RECHECK_20261209_live-stack-bugs.md) | B | 真实栈复核 Bug 清单（2026-12-09） | douran | 待核实 |
| [B_20261211_1425_archived-tasks-pagination-retry](jiuwenswarm/channels/web/frontend/B_20261211_1425_archived-tasks-pagination-retry.md) | B | 已归档任务加载更多失败后保留列表并重试当前页 | taozhenyu | 无独立 D：修复归档页的分页失败恢复，沿用现有列表协议与设置页控件。 |
| [B_20261227_0617_quoted-mermaid-fences](jiuwenswarm/channels/web/frontend/B_20261227_0617_quoted-mermaid-fences.md) | B | Markdown 引用块内已闭合的 Mermaid 图只显示源码 | taozhenyu | 无独立 D：修复现有 Markdown 图表渲染器对围栏闭合状态的判断，沿用原有分派规则，无独立设计。 |

<a id="module-unclassified"></a>

## 未分类

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261026_1602_code-multimodal-loading](jiuwenswarm/server/runtime/agent_adapter/B_20261026_1602_code-multimodal-loading.md) | B | 配置多模态模型后，Code 未按 Work 规则加载工具 | 待确认 | 待核实 |
| [B_20261026_1602_code-multimodal-loading](jiuwenswarm/server/runtime/agent_adapter/code-multimodal-loading.md) | B | 配置多模态模型后，Code 未按 Work 规则加载工具 | 待确认 | 待核实 |
| [B_20261026_1606_issue-5753-session-project-binding](jiuwenswarm/server/runtime/session/B_20261026_1606_issue-5753-session-project-binding.md) | B | Issue #5753：普通会话发送消息后混入全局项目目录 | 待确认 | 待核实 |
| [B_20261026_1606_issue-5753-session-project-binding](jiuwenswarm/server/runtime/session/issue-5753-session-project-binding.md) | B | Issue #5753：普通会话发送消息后混入全局项目目录 | 待确认 | 待核实 |
| [B_20261026_2035_gateway-contract-collection](tests/unit_tests/common/B_20261026_2035_gateway-contract-collection.md) | B | Gateway 拆包后协议契约测试无法收集 | 待确认 | 待核实 |
| [B_20261026_2035_gateway-contract-collection](tests/unit_tests/common/gateway-contract-collection.md) | B | Gateway 拆包后协议契约测试无法收集 | 待确认 | 待核实 |
