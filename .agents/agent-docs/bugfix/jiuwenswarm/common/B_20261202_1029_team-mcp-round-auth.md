---
id: B_20261202_1029_team-mcp-round-auth
title: 企业专家团调用 MCP 时传递本轮用户和 Agent 身份
type: B
author: Haoqiang Wang
author_email: whqxbs@163.com
designs: []
design_note: 沿用单 Agent 的 MCP 双令牌协议。
modules:
  - jiuwenswarm/channels/web
  - jiuwenswarm/common
  - jiuwenswarm/agents/swarm
  - jiuwenswarm/agents/harness/team
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/channels/web/enterprise_catalog.py
  - jiuwenswarm/common/team_mcp_auth.py
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/common/mcp_dynamic_token_patch.py
  - jiuwenswarm/agents/swarm/assembly.py
  - jiuwenswarm/agents/swarm/context.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - tests/unit_tests/agents/swarm/test_team_mcp_round_auth.py
  - tests/unit_tests/channels/web/test_web_server_catalog.py
  - tests/integration/test_mcp_dynamic_token_enterprise_e2e.py
---

# 企业专家团调用 MCP 时传递本轮用户和 Agent 身份

## 现象与根因

同一组已授权凭据访问要求双令牌的 MCP 服务时，单 Agent 能通过探活，专家团可能在创建工具列表前就移除该服务。Swarm #11467 已将企业 MCP 配置带入 Team 装配。单 Agent 的注册路径还会登记动态令牌端点，并在探活时使用它。Team 原有的探活调用只传入 SDK 的服务配置，成员的长生命周期连接也缺少当前轮次的用户和 Agent 凭据。

独立用户面后端还存在一个两种模式共用的入口问题。Runtime Manager 会为已配置且已授权的模板组合返回 Agent ID。Swarm 用户面组装相同接口的响应时漏了这个字段，因此前端无法转发它，AgentServer 无法按该 ID 选择注册凭据。

## 修复

- 独立用户面将已授权模板组合对应的 Agent ID 加入上下文，采用 Manager 相同的固定长度编码。
- Team 为已接纳的轮次绑定登录用户、Agent 注册凭据和管理面下发的动态令牌端点。Leader 和成员调用工具时按当前轮次取值。复用的 MCP 连接按租户、会话及服务配置隔离。
- 团队装配和对话入口从服务端请求上下文读取租户键，显式传给公共 MCP 模块，用于生成连接 ID 和校验轮次归属。
- 对于管理面指定的 MCP 服务，专家团按 SDK 使用的规则解析服务地址路径和查询参数中的 `${VAR}`，再精确匹配服务名称和完整地址。接收凭据的主机和端口由管理面配置指定。
- MCP 工具请求的 `Authorization` 携带用户令牌，`X-Actor-Token` 携带 Agent 令牌。新一轮可以切换调用身份。结束轮次后，后续业务请求不再取用该轮凭据。可持久化的 Team 构建参数中移除用户令牌。

## 验证

- 在未修改的 develop 上，以同一个本地 MCP、同一用户和同一组已登记 Agent 凭据对照两种探活路径。单 Agent 通过，Team 未换取 Agent Token，探活被拒后移除了该 MCP。
- 定向用例覆盖用户上下文、模板匹配、企业配置装配、Streamable HTTP、SSE、换轮、重连和令牌隔离。
- 仓库分层回归验证公共模块的运行时依赖。团队装配用例覆盖两个租户使用相同会话和服务配置时的连接隔离，对话用例验证另一个租户无法读取本轮凭据。
- 本地 Streamable HTTP 和 SSE 回归使用包含路径占位符的管理面配置。修复前两种探活均返回 401 并移除工具；修复后探活通过，Leader 和成员都能调用工具，切换轮次及重连后服务端仍收到本轮对应的两枚令牌。查询参数占位符和同名服务地址不符的情况由单测覆盖。
- 从 Kubernetes 用户网页登录测试 Keycloak，分别使用单 Agent 和预设专家团对话。专家团由 Leader 派单给预设成员。MCP 对两枚令牌验证签名、签发方、有效期、受众和身份。Leader 的网页回复与 MCP 生成的随机回执一致。该验证覆盖同一 AgentServer 内执行的 Leader 和成员。分布式成员跨 Pod 的逐轮授权不在本次验证范围内。
