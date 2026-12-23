---
id: F_20261203_1441_federation-session-expiry
title: 企业用户登录授权到期与静默续期
type: F
author: u010240195
author_email: whqxbs@163.com
designs: []
design_note: 需求方直接确认了续期默认值、退出条件和登录页提示的交互。
modules:
  - jiuwenswarm/channels/web/frontend
  - agent-runtime/applications/manager/identity_center
files:
  - jiuwenswarm/channels/web/frontend/src/services/runtimeScope.ts
  - tests/system_tests/test_federated_chat_tabs_live.py
  - jiuwenswarm/channels/web/frontend/src/EnterpriseEntry.tsx
  - jiuwenswarm/channels/web/frontend/src/auth/manager/authSession.ts
  - jiuwenswarm/channels/web/frontend/src/auth/manager/federation.ts
  - jiuwenswarm/channels/web/frontend/src/auth/manager/federationExpiry.ts
  - jiuwenswarm/channels/web/frontend/src/auth/manager/userLogin.ts
  - jiuwenswarm/channels/web/frontend/src/auth/manager/UserLoginPage.tsx
  - agent-runtime/applications/manager/identity_center/src/identity_center/core/federation/oidc/config.py
  - agent-runtime/applications/manager/identity_center/src/identity_center/core/federation/login_service.py
path_time: '14:41'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261203_1441_federation-session-expiry.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: federation-session-expiry
path_date: '2026-12-03'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261203_1441_federation-session-expiry.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: f6fce2710b1fc82f8c2703b50b624ae1344ea7a7
  migration_sha256: 9dba928e65de3e82900d42977ed5e20c5c8a3e66b6d4be1476ea496e615e89fe
- migration_source: .agents/agent-docs/features/F_20261203_1441_federation-session-expiry.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: f6fce2710b1fc82f8c2703b50b624ae1344ea7a7
  migration_sha256: 9dba928e65de3e82900d42977ed5e20c5c8a3e66b6d4be1476ea496e615e89fe
migration_source: .agents/agent-docs/features/F_20261203_1441_federation-session-expiry.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: f6fce2710b1fc82f8c2703b50b624ae1344ea7a7
migration_sha256: 9dba928e65de3e82900d42977ed5e20c5c8a3e66b6d4be1476ea496e615e89fe
---

# 企业用户登录授权到期与静默续期

身份中心拒绝刷新已到期的平台会话，或企业用户访问令牌到期且未取得有效新令牌时，企业用户端清理本地登录态，返回登录页。顶部显示“登录授权已过期，请重新登录”，保留到用户第一次点击。该次点击仍能聚焦输入框或执行登录。主动退出走原有退出流程，正常打开登录页时也保持无提示。

浏览器 PKCE 企业连接从身份中心读取每条连接的续期配置。省略 `automatic_silent_renew` 默认启用，显式 `false` 时仅监视到期时间。浏览器在有效期最后四分之一、至多提前 60 秒尝试续期，临时请求失败时保留剩余有效期并重试。服务端授权码流程可以随平台登录响应返回已验证的 `federation_expires_at`，供前端判断到期。本次修改不涉及 Agent 客户端注册配置。

本地与 Kubernetes 测试均使用真实 Keycloak 完成浏览器 PKCE 登录，验证关闭续期后自然到期、一次续期请求断网后恢复并继续对话、主动退出。身份中心用例让访问令牌和刷新令牌自然到期，再打开聊天页触发刷新。两端均核对了提示文案、点击消失和输入框焦点。Runtime 身份中心单元测试通过 110 项，前端生产构建通过。

## 独立标签页与出站聊天请求

同源标签页共享身份中心接受的用户令牌和到期时间。浏览器 PKCE 登录的 OIDC 用户记录保存在各自标签页。原登录页关闭后，独立打开的标签页可通过仍有效的企业 SSO 会话静默认证；身份中心校验新令牌并完成交接后，新标签页使用更新后的用户令牌。浏览器阻止静默认证时，旧令牌在到期前仍可用于聊天，到期后返回登录页。

读取本地会话记录时验证会话 ID、到期和续期时间。损坏记录不会触发无效定时器。聊天构建请求头时检查实际用户令牌的到期时间。平台返回 401 并完成刷新后，重试前再次检查用户令牌，避免后台页恢复或网络延迟导致旧令牌被发出。定向前端回归通过 23 项，包括令牌已过期 88 秒且页面定时器尚未执行，以及平台刷新过程中用户令牌到期。

本地与 Kubernetes 的独立标签页回归均使用真实 Keycloak 和聊天入口。A 登录并完成一次令牌交接，发送单 Agent 聊天。B 从空白标签页打开，确认没有 opener 和 OIDC 用户记录后关闭 A。成功用例在旧令牌到期后发送 Cluster 聊天，核对 B 发出的令牌指纹与其成功交接的令牌一致。失败用例只阻断 B 的静默认证，核对到期前的聊天请求、到期时的登录提示，再次访问聊天页须登录。两条路径均核对实际请求的发送时间早于用户令牌的到期时间。

端到端用例位于 `tests/system_tests/test_federated_chat_tabs_live.py`。准备独立的测试账号、浏览器 PKCE 连接、允许令牌交接的 HTTP 聊天环境和约一分钟有效期的用户令牌。设置 `FEDERATION_TEST_URL`、`FEDERATION_TEST_CONNECTION`、`FEDERATION_TEST_USER` 和 `FEDERATION_TEST_PASSWORD` 后运行该文件的 pytest 用例。可用 `FEDERATION_TEST_ARTIFACTS` 指定截图和脱敏网络记录的输出目录。
