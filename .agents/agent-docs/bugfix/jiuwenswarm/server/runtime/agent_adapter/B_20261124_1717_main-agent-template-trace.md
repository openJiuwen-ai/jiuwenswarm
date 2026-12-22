---
id: B_20261124_1717_main-agent-template-trace
title: 企业版 Work、Code 的主 Agent Trace 显示默认名
type: B
author: 垚垚
author_email: jane@JaneMacBook.local
modules:
- jiuwenswarm/agents/harness
- jiuwenswarm/server/runtime/agent_adapter
files:
- jiuwenswarm/agents/harness/agent_observability.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- tests/unit_tests/agentserver/test_main_agent_template_trace.py
designs: []
design_note: 本次修复企业版 Work、Code 主 Agent 的 Trace 展示名，沿用现有会话配置与观测接口，无独立设计文档。
---

# 企业版 Work、Code 的主 Agent Trace 显示默认名

关联缺陷为 [jiuwenclaw #228](https://gitcode.com/ZYQ5333/jiuwenclaw/issues/228)。

## 根因与修复

预热会话在获得请求的 `bot_id` 之前就可能创建主 Agent。运行时用配置名初始化 `AgentCard.name`，观测 rail 在执行时读取该字段。授权资源的显示名与客户配置的模板名可以不同。

企业版 Work、Code 在采集当前轮次的 Trace 时，复用该会话已加载的企业配置。请求 `bot_id` 与配置的 `resource_id` 匹配时，主 Agent 从这份配置的 `agent_template.template_name` 取展示名，绑定到该轮次的观测 rail。缺少匹配的配置或模板名时，观测 rail 沿用运行时名称。命名无需额外读取数据库，运行时使用原有 `AgentCard.name`、`_agent_name` 和 `card.id`。显式 Agent 定义、自定义 Spec、显式指定 `agent_name` 的实例、Team 和委派的子 Agent 以各自的名称上报。

## 验证

本仓定向回归通过 186 项，其中 18 项覆盖 Trace 命名。离线验证使用模拟的模板记录和模型响应，经真实 SDK 导出 8 条 Trace、48 个 span，再用本机 Insight 的 `aggregateJiuwenOtlp` 解析。验证了主 Agent 的模板名、子 Agent 自身的名称与父子归属，以及快照缺失、资源不匹配时的回退。同时核对了运行时的 `AgentCard.name`，确认命名没有新增 I/O。

## 评审回归

SDK 每个会话只登记最近打开的根 span。同一会话的两轮执行重叠时，缺少本轮上下文的回调曾读到另一轮的模板名。适配器现在在实际打开根 span 前登记本轮，执行和清理结束后退出。有本轮根 span 的回调仍可使用该轮模板名。只有会话 ID 的回调在重叠期间沿用运行时名称，直到这些轮次全部退出。开 span 前已返回的请求不会影响在途轮次。

模板取名遇到异常输入时跳过。企业专用观测 Rail 无法构造时，适配器改用 SDK 基础 Rail。评审后的 28 项专项用例覆盖首次执行、无路由元数据、跨轮次和跨会话隔离、提前返回及基础 Rail 降级。连同相关回归，本仓通过 107 项。离线 OTLP 再次验证了 8 条 Trace、48 个 span 的模板名、子 Agent 归属和零额外配置查询。

## 2026-12-14 按企业用户目录中的资源名称上报

此修订替代上文按配置模板取名及跳过 Team Leader 的规则。用户侧授权目录改用资源名称后，同一份配置可供多个不同名称的资源使用。沿用模板名会把它们记在同一名称下，Team 还会显示默认的 `team_leader`。

AgentServer 在本轮请求的 `bot_id` 同时匹配会话配置与资源行的 `resource_id` 时，读取 `instance_agent_resource.resource_name`。与目录一致，空白资源名采用该资源 ID。没有匹配的资源行时保留 SDK 运行时名称。该逻辑不查询 Manager，不新增缓存，资源改名的可见时间取决于现有配置刷新。

Work 和 Code 沿用原有的轮次隔离。Team 在本次调用的 `run_context.extra` 传递名称，只有企业版 Leader 的观测 Rail 补充 `gen_ai.agent.name`。运行时卡片、成员标识、其他成员和子 Agent 的名称保持原值。

在 Python 3.12 和仓库锁定依赖下，主 Agent 与 Team Leader 的 47 项命名测试通过。覆盖同模板不同资源、首轮、并发、缺失和不匹配的配置、个人版、成员标识和嵌套子 Agent 的父子关系。另以本地模拟的 Team 管理器验证后续对话能收到资源名。未在客户集群执行端到端验证。
