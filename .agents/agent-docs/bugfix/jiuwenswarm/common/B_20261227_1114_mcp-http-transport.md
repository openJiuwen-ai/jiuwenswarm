---
id: B_20261227_1114_mcp-http-transport
title: 统一 MCP 的 HTTP 传输别名并记录探活证书策略
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/enterprise/config/effective
files:
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/enterprise/config/effective/apply_mcp.py
  - jiuwenswarm/channels/web/frontend/package.json
  - tests/unit_tests/agentserver/test_agentserver_cli_commands.py
  - tests/unit_tests/common/test_mcp_ssl_verify.py
designs: []
design_note: 根据合入后的检视结果修复远程 MCP 传输别名，沿用既有证书策略。
---

# 统一 MCP 的 HTTP 传输别名并记录探活证书策略

## 现象与根因

在 a6a48e484b 上，个人版直接配置 `transport: http` 时，HTTP 探活可通过，但 Core 7512ccf46 创建客户端时报 `Unsupported MCP client type: http`。
Swarm 只在 AgentOS 下转换别名，Core 只注册了 Streamable HTTP 的规范名称和下划线变体。
此前市场入口会提前转换别名，未覆盖直接读取配置的路径。

## 修复与兼容性

按[远程 MCP 证书策略](../../../specs/jiuwenswarm/common/S_02_mcp-agentos-tls.md)在共用构建入口转换传输名，原始条目与 URL 保持原样。
个人版旧别名的自动服务 ID 现与规范名一致。证书来源仍由运行环境决定，显式关闭校验仍仅影响该服务。
HTTPS 探活记录策略以便排查环境标识缺失，日志不附带请求地址或凭据。Token 和 OAuth 逻辑保持不变。

## 回归证据

两种环境均能从别名创建 Core 客户端。两套命令入口的 add/update 测试运行真实 HTTP 探活逻辑，使用模拟传输返回 401，核对校验参数、策略日志和命令失败响应。
Windows 项目虚拟环境的定向测试通过 43 例，前端 `npm run test:connector-server-tls` 通过 1 例。未在 AgentOS 容器中验证环境标识和系统 CA 的部署。
