---
id: host-oauth-lifecycle
title: 声明式远程 MCP OAuth 与令牌生命周期
type: S
author: DuHu
author_email: 10329118+duhu2000@users.noreply.github.com
author_note: 上游 openJiuwen-ai/jiuwenswarm 提交 3cbb6b42b5bd242b5271ecf025f5d07a98b3f346 首次新增此文档，原稿与本仓镜像提交 ec34ae6e1 中的 Git blob 一致。
modules: [mcp-management]
files:
  - jiuwenswarm/server/runtime/mcp/oauth_flow.py
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/common/mcp_dynamic_token_patch.py
  - jiuwenswarm/common/mcp_host_oauth_transport.py
  - jiuwenswarm/server/runtime/mcp/credential.py
  - jiuwenswarm/server/runtime/mcp/registry.py
related: [F_20261211_1650_generic-host-oauth]
---

# 声明式远程 MCP OAuth 与令牌生命周期

2026-12-11，依据维护者对 #6713 的反馈，补齐通用能力。resource 参数补丁独立保留。

## 包与发现契约

仅 remote-mcp + credentials.type=oauth 包启用；manifest 顶层 oauth 声明 client_name 和 scopes（字符串数组）。MCP resource 使用 mcp.json 中原始 URL，不删除有意义的尾斜杠。无需厂商名判断，也不迁移 Token 包。内置 provider 的原有发现入口与回调约定继续兼容。

新增包先发送无凭据 initialize（SSE 使用流式 GET），401 的 Bearer resource_metadata 为首选；未指路才按资源路径、根路径回退。元数据 resource 必须与配置一致；OAuth 端点限 HTTPS，不发送用户 token 到发现地址，不跟随重定向。授权和令牌交换均携带 resource。复用现有 PKCE、DCR、回调和加密 CredentialStore；DCR 声明 native。

## 生命周期目标

持久化 issuer 发现的 token/revocation 端点、resource、client_id、到期时间及轮换后的 refresh token。按 workspace + 连接名跨进程加锁；并发刷新只交换一次，重读落盘状态；invalid_grant 仅清理本连接，临时网络错误不删除凭据。解绑先阻止新请求，再尽力撤销远端 token，始终清理本地凭据。不得记录 token 或授权码。

运行时必须在实际 HTTP 请求前重新获取可用 token，不能仅在配置构建时替换一次静态 header。保留现有企业动态 token 认证路径与用户选择边界。请求失败不自动重放 tools/call。

## 验收门禁

发现指路、quoted-string、路径回退、元数据资源不匹配、非 HTTPS/重定向、声明与 Token 包隔离；授权与 token resource、native 注册；并发刷新、旋转与重启、解绑/刷新竞态、单连接失效；真实 SDK HTTP/SSE 请求认证及原有连接器回归。模拟与生产验收分开记录；未完成时保持 Draft，不声称真实企查查验收通过。

## 包示例与迁移

manifest.json 保留原有 package_type、integration 等字段，声明：

```json
{
  "credentials": {"type": "oauth"},
  "oauth": {"client_name": "JiuwenSwarm Example Connector", "scopes": ["mcp:tools"]}
}
```

mcp.json 继续使用单个远程 URL，不填 Authorization。OAuth 端点从元数据发现，不能由包覆盖。回调端口使用已有宿主启动参数；此变更不新增监听器或任意 redirect_port 配置。内置 Canva 未声明 oauth 块时保留其原有 19000 回调。

旧凭据没有到期时间和端点时沿用原路径；重新授权后才进入新生命周期。普通 Token、CLI OAuth、企业动态 token 保留原链路。此变更不修改卡片、全局认证选择或按需工具加载策略。

实际 SDK 集成沿用现有 HeaderQueryAuthStrategy 接缝，在 config.params 携带无凭据的 workspace/name/resource 绑定。Owner task 每次 connect/reconnect 绑定对应连接；HTTP/SSE 请求时从加密存储取 token，故不依赖配置中的旧 header。SDK 的 legacy streamablehttp_client / sse_client 工厂仅对该 auth 对象安装重定向与同源保护；需在升级 SDK/MCP 依赖时重验。其他认证不安装该传输保护。SSE 的同源 messages 路径可用，跨源目标被拒绝。

锁覆盖同机共享 workspace 的进程；不承诺多节点分布式锁或网络文件系统一致性。未验证真实授权、系统自然到期、生产多账号、Windows/Linux 安装包。授权回调流文件仍沿用已有实现，未重构其多进程并发创建流程；刷新和解绑使用独立的连接锁。
