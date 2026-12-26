---
id: B_20261209_0945_web-request-id-collision
title: Web 多页面并发请求 ID 撞号导致 session.get_metadata 被拒、模式误显示为单 Agent
type: B
author: zhuxiangju

modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/services/requestId.ts
  - jiuwenswarm/channels/web/frontend/src/services/webClient.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/tests/requestId.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 常规前端缺陷修复，不改变请求 ID 的使用契约（仍以 req_ 开头的不透明字符串），无独立 D 文档。
---

# Web 多页面并发请求 ID 撞号导致 session.get_metadata 被拒、模式误显示为单 Agent 修复记录

## 现象与影响

对应问题：[GitHub #14084](https://github.com/openJiuwen-ai/jiuwenswarm/issues/14084) / [GitCode #7646](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7646)。

- 同一个已建立的 Code Team 会话在两个独立浏览器页面并发重开或刷新时，其中一个页面有时显示「单 Agent 模式」；服务端保存的模式始终是 `team.code.normal`。
- 误显示页面的 Gateway 报错为 `[session.get_metadata] duplicate in-flight request_id='<redacted>'`：页面没有读到已保存的模式，保留了初始的单 Agent 状态。

## 关联设计与当前契约

- 请求 ID 由前端客户端生成，随每个 WebSocket/HTTP 请求下发；Gateway 拒绝与在途请求相同的 ID。
- 本仓内没有任何代码按 `req_...` 的内部结构解析请求 ID，它只是不透明字符串（已检索前端、`server`、`agents`）。
- Gateway 的重复判定实现不在本仓，其作用范围和其他约束未在本次核对。

## 根因与修复决策

### 根因
`WebClient` 与 `WebHttpClient` 各自用「毫秒时间戳 + 实例内计数器」生成 ID（`req_<ms 的 base36>_<seq>`），没有任何实例间区分。两个页面在同一毫秒发出各自的第 N 个请求（例如同时刷新后的同一启动序列），会得到完全相同的 ID。同一页面内的两个客户端实例也存在同样风险。

### 修复决策与备选取舍
- **采用方案**：新增 `services/requestId.ts` 的 `createRequestIdGenerator()`，每个生成器在创建时取一个 8 位随机 base36 随机数（优先 `crypto.getRandomValues`，否则 `Math.random`），ID 形如 `req_<ms>_<nonce>_<seq>`。`WebClient` 与 `WebHttpClient` 都改用它。保留 `req_` 前缀与字符集（`[A-Za-z0-9_]`），对使用方透明。
- **拒绝备选**：
  - 在后端按连接区分请求 ID：重复判定逻辑在 Gateway，不在本仓，且需要跨仓协调。
  - 仅在 `WebClient` 里修：`WebHttpClient` 使用同样的生成方式，会留下同类隐患。

## 回归证据与适用范围

- 候选分支：`fix/web-request-id-collision`（基于 `upstream/develop`）
- 环境：Windows 11，Node.js
- 前端定向测试 `npm run test:request-id`（5/5 通过）：
  - 固定同一毫秒时钟下，500 组独立生成器各取 5 个 ID，互不相同；
  - 同一生成器时钟不动时 1000 个 ID 互不重复；
  - 随机数为定长小写 base36 且逐次不同；
  - ID 只含 `[A-Za-z0-9_]`；
  - 同时用固定随机数演示了旧行为（仅时间戳加计数器）确实会撞号，证明用例对该根因敏感。
- `npx tsc --noEmit`：通过。
- 未验证范围：未在真实双浏览器并发刷新场景中复现与验证（该问题与时序有关）；未核对 Gateway 对请求 ID 长度等其他约束。

## 防错模式与资料同步

- 由多个页面或多个客户端实例各自生成、且要求全局不重复的标识，不得只依赖时间戳加实例内计数器，应带随机成分。

## 遗留与后续

无。
