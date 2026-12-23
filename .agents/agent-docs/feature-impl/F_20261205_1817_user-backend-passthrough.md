---
id: F_20261205_1817_user-backend-passthrough
title: 企业版 user-backend 的数据路径改为原样转发
type: F
author: yechenzhen
author_email: yechenzhen1@huawei.com
designs: []
design_note: 依据跨仓设计实施，设计在 agent-gateway 仓库 D-20261205-1646-enterprise-user-plane-auth（.agents/agent-docs/designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md）及其二期实现计划 G2 到 G6、W1，本仓不另建设计。
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/enterprise_backend.py
  - jiuwenswarm/channels/web/enterprise_catalog.py
  - tests/unit_tests/channels/web/test_web_enterprise_passthrough.py
path_time: '18:17'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261205_1817_user-backend-passthrough.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: user-backend-passthrough
path_date: '2026-12-05'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261205_1817_user-backend-passthrough.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 22325e4166f44a314872b925f95e0bbb2759dde4
  migration_sha256: 19e7aacf9b1e6c9ddb2868faff9cb32ebf42161da098a8252b357f5e43aaad2a
- migration_source: .agents/agent-docs/features/F_20261205_1817_user-backend-passthrough.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 22325e4166f44a314872b925f95e0bbb2759dde4
  migration_sha256: 19e7aacf9b1e6c9ddb2868faff9cb32ebf42161da098a8252b357f5e43aaad2a
migration_source: .agents/agent-docs/features/F_20261205_1817_user-backend-passthrough.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 22325e4166f44a314872b925f95e0bbb2759dde4
migration_sha256: 19e7aacf9b1e6c9ddb2868faff9cb32ebf42161da098a8252b357f5e43aaad2a
---

# 企业版 user-backend 的数据路径改为原样转发

## 依据与范围

鉴权归一二期把企业版用户面的平台会话认证、声明身份对账和实例准入从 user-backend 移到 Gateway。Gateway 侧由 agent-gateway 的 MR !580、!581、!582、!583、!584 实现。本记录是其中配套的一步（计划中的 W1）：user-backend 不再校验发往 Gateway 的请求，改为原样转发。

实际范围：

- 数据路径（HTTP 的 `api`、`gateway-api`、`file-api`、`share-api` 四类路径，以及 `/ws`、`/ws/{path}` 两类 WebSocket 握手）不再做会话校验、声明身份对账、实例准入、Agent 准入，也不再替换 `X-User-Id`；WS 连接上不再逐条复核上行消息。
- 保留：按 cookie 选择实例并查出该实例的 Gateway 地址；转发 `Authorization` 请求头和 cookie；`/idp/` 身份代理；`agent-contexts`、`active-cluster` 这两个控制接口，它们继续调身份中心，`active-cluster` 仍然做实例准入。
- 没有改动的部分：`Catalog.resolve` 及其判定规则（`active-cluster` 仍在用）；个人版的 Web 代理。

**合并与上线顺序的约束**：本改动必须在包含 agent-gateway !582（入口接入）、!583（上行复核）、!584（Agent 准入）的 Gateway 上线之后才能合并和上线。如果 user-backend 先停止校验，而它前面的 Gateway 仍在信任请求头里的身份，客户端就可以伪造 `X-User-Id` 冒充其他用户。这个 Gateway 还必须处于 runtime 模式，即企业版部署模式为 `routing` 或 `full`。部署模式为 `off` 时 Gateway 不在 runtime 模式，不会启用用户面认证，这类环境不能部署本改动。

## 实际实现与开发决策

**实例选择不再依赖用户**。此前数据路径用 `Catalog.resolve` 同时完成“找到实例的 Gateway”和“判断用户能否使用这个实例”。现在新增 `Catalog.instance`，只按 cookie 里的实例标识查出实例的地址行。没有 cookie，或 cookie 指向的实例不存在时，仍然返回 403 `Agent or instance not admitted`，与之前没有选择实例时的结果相同；读库出错或超时返回 503。

**请求原样转发**。`proxy` 去掉了替换 `X-User-Id` 的参数，转发时只去掉逐跳的头和 `Host`。客户端在请求里声明的 `user_id`、`group_id`、`bot_id` 会原样到达 Gateway，由 Gateway 与认证结果对账。

**请求体不再读入内存**。此前为了对账需要先读完 JSON 正文；现在直接流式转发。

**WS 拒绝的表现**。握手被拒绝时服务端在接受之前关闭连接，浏览器看到的是 HTTP 403，而不是关闭码。这是服务器的既有行为，本次没有改变，这里记下测试中观察到的结果。

## 与设计的偏差

无。设计写明撤除数据路径上的校验、保留控制接口和实例选择、保留转发凭据，实现与此一致。

## 验证

| 日期 / 范围 | 版本与环境 | 命令 | 结果 | 未覆盖 |
| --- | --- | --- | --- | --- |
| 2026-12-05；数据路径的原样转发和控制接口 | 基线 develop `6b196fd4d`，本地环境，Python 3.11 | `.venv/bin/python -m pytest tests/unit_tests/channels/web/test_web_enterprise_passthrough.py -q` | 8 passed | — |
| 2026-12-05；Web 渠道的全部单元测试 | 同上 | `.venv/bin/python -m pytest tests/unit_tests/channels/web -q` | 374 passed，2 skipped | — |

新增用例覆盖：

- HTTP 请求的路径、`Authorization`、cookie、`X-User-Id`、`X-Bot-Id` 和请求体原样到达 Gateway，身份中心没有被调用。
- 没有选择实例或实例不存在时返回 403，请求不到达 Gateway。
- `active-cluster` 没有凭据时返回 401；有凭据且用户有授权时写入 cookie；用户没有授权的实例仍然被拒绝。
- `agent-contexts` 继续认证用户。
- WebSocket 的地址和请求头原样到达 Gateway，多条上行消息全部转发；没有选择实例时握手被拒绝。

测试中 Gateway 和身份中心用 httpx 的替身传输代替，实例表建在临时 SQLite 库上，WebSocket 用例通过本机端口上的真实服务验证。

没有验证的部分：与新版 Gateway 串联后的端到端行为；身份中心、Manager 库的真实服务；前端对拒绝结果的处理。

## 遗留

| 遗留项 | 性质 | 影响与处置 |
| --- | --- | --- |
| 必须等 Gateway 先上线 | 有意的上线顺序 | 合并本 MR 之前确认目标环境的 Gateway 已包含 !582、!583、!584，配置了身份中心地址和 Manager 库只读账号，并处于 runtime 模式（部署模式为 `routing` 或 `full`） |
| 回退 | 运维 | 如果需要回退 Gateway，先回退本改动（恢复 user-backend 的校验），再回退 Gateway |
