---
id: F_20261204_1654_mcp-server-tls
title: AgentServer 的 MCP 服务端证书配置
type: F
author: hemxzp
author_email: asxMgz8pPVaRV2gu.hemxzp@noreply.gitcode.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/mcp_config.py
designs: []
design_note: 按公仓 issue 7795 确认的范围直接实施。
---

# AgentServer 的 MCP 服务端证书配置

企业内网部分 MCP 服务使用私有 CA。管理员需要按服务配置 TLS 校验，默认开启。需求及验收范围见 [JiuwenSwarm #7795](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7795)。

企业模板、企业自定义连接器和 `mcp.servers[]` 共用 `server_tls_verify`。配置构建时仅将显式布尔 `false` 传给 SDK，注册前探活也从同一份配置取值。条目持久化保留该字段，清除字段恢复安全默认值。旧有 `ssl_verify` 继续控制动态 token 端点；使用旧配置的部署升级后仍会校验 MCP 服务端。

在 OpenShift AgentServer 容器的独立进程中，使用临时私有 CA 签发有效和过期证书，以真实 SSE、Streamable HTTP 验证探活、注册、列举、工具调用、重连以及恢复校验。将 CA 加入测试进程信任库后，有效证书可在默认设置下连接，过期证书仍会被拒绝。
