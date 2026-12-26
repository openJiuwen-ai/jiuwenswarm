---
id: S_02_mcp-agentos-tls
title: AgentOS 远程 MCP 证书策略
type: S
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server
files:
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/server/handlers/mcp.py
  - jiuwenswarm/server/agent_ws_server.py
---

# AgentOS 远程 MCP 证书策略

常规配置构建和两条命令预检查路径通过 `build_remote_mcp_transport` 选择远程传输与 TLS 参数。
运行环境由 `is_agentos_runtime()` 确定。用户条目中的 `use_system_truststore` 不参与决策，运行时参数不回写用户配置。

| 条件 | 行为 |
|---|---|
| `server_tls_verify` 为布尔 `false` | 仅该 MCP 服务跳过证书校验 |
| 其他值或缺省，AgentOS 环境 | 启用系统信任库，并将 `http` 传输别名映射到 Core 支持的 `streamable-http` |
| 其他值或缺省，个人版 | 沿用原传输名与 SDK 默认策略，不追加 TLS 参数 |

探活调用 Core 的 `resolve_mcp_tls_verify`，与实际客户端共享策略。信任库初始化失败时探活返回失败，不重试为免校验连接。
自动生成的服务 ID 包含运行时策略。stdio 与动态 token 端点的 `ssl_verify` 不受影响。
