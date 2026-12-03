---
id: B_20261202_1644_team-leader-trace-name
title: 企业 Team Leader Trace 的 Agent 名称
type: B
author: 垚垚
author_email: 932255951@qq.com
modules:
- jiuwenswarm/server/runtime/agent_adapter
- jiuwenswarm/agents/swarm
- jiuwenswarm/agents/harness/team/rails
- agent-gateway/agent_gateway/channel_manager/web
files:
- jiuwenswarm/common/request_ext.py
- jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
- jiuwenswarm/agents/harness/team/rails/team_leader_trace_name.py
- jiuwenswarm/agents/swarm/config_specs.py
- jiuwenswarm/agents/swarm/providers/member_rails.py
- jiuwenswarm/agents/swarm/registry.py
- tests/unit_tests/agentserver/test_team_leader_trace_name.py
- agent-gateway/agent_gateway/channel_manager/web/trace_agent_name.py
- agent-gateway/tests/unit_tests/gateway/test_web_trace_agent_name.py
designs: []
design_note: 复用企业网关已有的 Agent 名称验证与 SDK 的按轮 span 属性扩展机制。
---

# 企业 Team Leader Trace 的 Agent 名称

不同入口 Agent 可使用相同的 Leader 成员标识。此前 SDK 以这个标识填写 `gen_ai.agent.name`，多个模板会出现相同的观测名称。

Gateway 对 Team Web 请求使用普通会话已有的授权查询。AgentServer 用本轮路由的 `bot_id` 核对随请求传入的身份，在 Leader 的运行上下文中传递展示名。Leader rail 在 SDK 的团队身份属性就绪后追加 `gen_ai.agent.name`，保留 `agentteam.member.name`、输入输出及角色属性。没有可信名称的输入沿用 SDK 的名称解析。Team 业务路由继续使用运行时的成员标识。

定向测试通过真实 SDK 导出 Leader、队友和委派子 Agent 的 span，覆盖模板切换、缺失可信名称、按角色装配，以及 Gateway 的 HTTP 和 WebSocket 传递。生产环境需同时使用支持 Team 名称传递的 Gateway 和支持该属性的 AgentServer。
