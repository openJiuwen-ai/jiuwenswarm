---
id: F_20261201_1515_enterprise-link-mtls
title: 企业 full 部署的内部链路 mTLS
type: F
author: Haoqiang Wang
author_email: whqxbs@163.com
modules:
  - jiuwenswarm/channels/web
  - jiuwenswarm/server
  - docker/jiuwenswarm-ee
files:
  - jiuwenswarm/channels/web/enterprise_backend.py
  - jiuwenswarm/server/startup_switches.py
  - jiuwenswarm/server/agent_http_server.py
  - jiuwenswarm/server/agent_http_routes.py
  - jiuwenswarm/server/worker/lifecycle.py
  - docker/jiuwenswarm-ee/Dockerfile.web-server
designs: []
design_note: 根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。
---

# 企业 full 部署的内部链路 mTLS

- 用户面 Web Server 使用独立的 `web-server` 证书。企业 `enforce` 下，发往 Gateway 的 HTTP/SSE 请求经地址校验后走 TLS，传入的绑定头由本地绑定值覆盖。绑定或上游连接失败返回 `502`。用户面和管理面共用 Gateway `19000`。
- 企业 `enforce` 下，AgentServer 启动带证书校验的 HTTP 监听，应用服务或 HTTP 启动异常向上抛出。显式设置 `enforce` 时，缺失或非法 edition 会终止启动。显式个人版及企业 `off` 沿用现有传输开关。企业 `enforce` 下，用户面 Web Server 在拨号前拒绝 WebSocket 升级。
- Runtime 部署工具生成 `web-server` 等组件的证书。企业 Web Server 镜像按 `AGENT_RUNTIME_BRANCH` 安装 Foundation，需要包含 Runtime !878 的角色契约，并配套部署包含 Gateway !520 的镜像。本次 rebase 沿用 Swarm `develop` 的 Runtime Foundation Git 提交 `70548ece`，其中包含 `web-server` 角色。

## 验证

2026-12-01 本地执行企业 Web 代理、AgentServer HTTP、启动和 Worker 生命周期四组定向测试。锁定版 Foundation 与 Runtime !878 的候选源码分别通过 99 项。用例对照了绑定头覆盖、WS 拒绝、错误传播及 SSE 订阅清理。另使用候选 Foundation 签发并加载真实 `web-server` 证书，确认应用能创建并进入启动生命周期。真实 AgentServer 监听器在 `AGENT_HTTP_ENABLED=false` 和企业 `enforce` 下仍启动 HTTPS，接受 Gateway 证书并拒绝无证书连接。正式镜像需使用上述配套版本。
