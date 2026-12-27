---
id: F_20261226_2215_agentos-mcp-truststore
title: AgentOS 使用系统信任库校验远程 MCP 服务
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server
files:
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/server/handlers/mcp.py
  - jiuwenswarm/server/agent_ws_server.py
designs: []
design_note: 按用户确认的方案接入 agent-core 的系统信任库能力。
---

# AgentOS 使用系统信任库校验远程 MCP 服务

## 实施

在[按服务配置 TLS](F_20261204_1654_mcp-server-tls.md)的基础上实现[运行时证书策略](../specs/jiuwenswarm/common/S_02_mcp-agentos-tls.md)。
依赖 agent-core 的 `v0.1.22.agent_os` 合入提交 `7512ccf46f44d6b72a9351e82125ba21f76e4522`。
Swarm 按部署环境选择策略，Core 创建证书上下文。复用现有 `server_tls_verify`，无需新增环境变量、持久化字段或 UI。
初版仅在 AgentOS 映射 `http`，个人版仍会把该别名传给 Core。后续修复统一了两种环境的传输映射，详见[当前契约](../specs/jiuwenswarm/common/S_02_mcp-agentos-tls.md)。

## 验证

在 Windows 项目虚拟环境中运行 test_mcp_command_tls.py、test_mcp_preflight_sse.py 和 test_mcp_ssl_verify.py，47 个用例通过。
本地 SSE 和 Streamable HTTP 服务使用临时 CA。默认探活拒绝未受信任的证书，显式关闭校验时通过。
向测试进程的 truststore 上下文加载临时 CA 后，探活、连接、工具列举、调用、重连和再次调用通过。
未修改操作系统信任库。AgentOS 容器内企业根 CA 的安装和自动发现仍需在实际部署环境验证。
