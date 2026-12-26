---
id: B_20261214_2132_connector-connect-failure-visibility
title: 连接器连接失败可见化三连修复（失败红提示/探测期卡片可见/失败态不被刷新冲掉）
type: B
author: joker320
author_email: 1289657568@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts
  - jiuwenswarm/server/runtime/mcp/state_store.py
  - jiuwenswarm/channels/web/frontend/tests/connectorStoreFriendlyErrors.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/connectorStoreSilentRefresh.test.mjs
  - tests/unit_tests/agentserver/mcp/test_mcp_state_store.py
designs: []
design_note: 对齐 install() 既有失败态约定与后端 connect_failed 响应契约的局部修复。
---

# 连接器连接失败可见化三连修复记录

## 现象与影响

自定义连接器连接失败路径三个缺陷（社区 issue #8356/#8368/#8380），Windows 桌面客户端 0.2.10 实测复现：

1. #8356：后端探活失败不抛异常而是返回 `connect_failed` 响应，前端 connect() 把所有非 connected 一律当"等授权"静默翻回 disconnected——无红色提示、卡片无重试入口，用户分不清"没连过"还是"连失败"。
2. #8368：后端 list_registered_mcps 只返回 registered/connected 两态；点连接后的探测窗口（stdio 最长 60s）内任何一次 mine 列表刷新（快速刷新/切 tab/会话选择器拉取）都把正在连接的卡片刷没，用户以为记录被删。
3. #8380：失败态红点+「重试」在 1-4s 内被列表刷新冲回"连接"。后端 rollback_failed_connect 把失败记录回滚成 registered，任何后端快照里都不存在失败信息，失败态只活在本地内存；而 scheduleQuickRefresh（1.5s）、目录缓存轮询（1.5-4s）、切 tab、webClient 重连、扩展面板打开、注册/导入回拉等刷新源都正当且频繁。

## 关联设计与当前契约

无独立 D。依赖既有契约：后端 run_mcp_connect_flow 探活失败返回 `{type:'connect_failed', code, ...}`（classify_probe_failure 产出结构化 code/command/status），前端 friendlyMcpFailure 按 code 映射友好文案；install() 内联 connect 早已有"connect_failed 可见化 + 失败态保持到用户再操作（失败后跳过自身回拉）"的约定，本次把该约定扩展到 connect() 主入口与全部外部刷新源。

## 根因与修复决策

1. connect() 补 connect_failed 分支：卡片置 error（patchConnectionAll）+ friendlyMcpFailure 写 store.error 走红 Toast 通道 + 失败时跳过 scheduleQuickRefresh。拒绝备选：后端持久化失败态——涉及 rollback 语义与 state.json 生命周期，改动面大，issue 内定方向为前端处理。
2. list_registered_mcps 去掉状态过滤返回全部记录：下游 registry.list_marketplace_mcps 的 connection_state 映射本就覆盖全部状态（connecting 分支与 else 兜底此前是死代码），卡片在连接全程保持可见。
3. loadList 写回口加 preserveFailureState 单向保留：本地 error + 新快照 disconnected → 保留 error；快照 connecting/connected（真实状态推进）→ 跟随；action 直接写状态自然清除。在写回口统一收口而非逐个堵刷新源（逐个堵是打地鼠）。两个配套细节：静默轮询的签名比较必须用保留后的结果，否则 error 卡片在场时每轮都误判"内容有变"而整表重写；map 替换时必须带上 CatalogItems 的 .cache 元数据，否则缓存刷新通知拿不到最新状态。
4. 评审追加（SF-12410-002）：Token 凭证提交的姊妹入口 saveCredentialsAndConnect 同样把 connect_failed 静默当等授权处理，补齐同款三件套——ConnectTokenModal.submitTokens 注释依赖的"失败原因已写进 store.error"契约在该路径首次闭环。未采用复用 get().connect() 的备选：该入口 busyMap 语义是 saveCredentials（覆盖存凭证+探活两段），复用会中途翻成 connect。

English: connect_failed responses are now surfaced (error card + mapped red toast + no quick-refresh override) across connect() and saveCredentialsAndConnect(); the mine list keeps cards during the whole probe window; local failure state survives every legitimate list refresh until real state progression.

## 回归证据与适用范围

基线 upstream/develop dc4e91751。用户 Windows 桌面端实测：失败弹红提示、60s 探测窗口卡片不消失、error 态放置 10s+/切 tab 不丢、重试再失败如实保持、编辑改成可达地址后失败态清除（真实推进路径）。
自动化回归（评审 SF-12410-001 后补）：`npm run test:connector-store-friendly-errors` 与 `npm run test:connector-store-silent-refresh` 合计 15/15 通过（含 preserveFailureState 单向规则、静默轮询 identity 保持、两入口 connect_failed 分支、credentials_required 守护）；后端 `tests/unit_tests/agentserver/mcp/test_mcp_state_store.py` 23 passed（含 list_registered_mcps 全状态返回）。
未验证范围：浏览器端 e2e 与市场预置连接器的真实授权流。loadList/刷新链路、connect 响应契约或 saveCredentialsAndConnect 变更时重跑上述回归。

## 防错模式与资料同步

失败类 UI 状态若只存在于前端内存，必须在列表写回口统一保护，规则用单向表述（"快照未推进才保留"），不为个别刷新源开洞。该规则由 preserveFailureState 注释与上述回归测试共同维护；本文档为 #8356 响应消费契约（后端 classify_probe_failure code ↔ 前端 friendlyMcpFailure 映射）与 #8380 失败态生命周期约定的留档锚点。

## 遗留与后续

- connect()/saveCredentialsAndConnect()/install() 的 connect_failed 分支同构（评审 N-12410-001），收敛 helper 留待后续小型重构 MR；两入口行为已有回归测试锁定，分叉会被 CI 拦截。
- list_registered_mcps 函数名与"返回全部状态"的新语义存在命名漂移（评审 N-12410-002），后续重构可改名 list_custom_mcps 并保留旧名别名。
- 后端不持久化失败态：刷新客户端后失败记录回到 registered 形态，属 issue #8380 范围内的既定取舍。
