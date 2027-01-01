---
id: B_20261227_1723_enterprise-catalog-bot-id-rule
title: 企业版 Agent 访问规则含 bot_id 时永不匹配
type: B
author: xiaozouwyx
author_email: 552408653@qq.com
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/enterprise_web_server/enterprise_catalog.py
  - tests/unit_tests/channels/web/test_enterprise_catalog_matching.py
designs: []
design_note: 补齐既有 e2a 访问规则求值的身份字段透传，不改变规则语法与准入口径，无独立设计。
---

# 企业版 Agent 访问规则 bot_id 求值修复记录

## 现象与影响

企业版用户面读取 Manager 库的 Agent 访问规则时，`Catalog._matches` 求值只传 `user_id` / `group_id`，没有把数据行的 `resource_id` 作为 `bot_id` 传给 e2a 的 `matches()`。e2a 对缺失字段按 fail-closed 判 False，因此 `match_expr` 里出现 `bot_id in (...)` 的实例 Agent 在 `contexts()` 投影里直接消失，`resolve()` 也拒绝进入该 bot。

## 关联设计与当前契约

无独立设计。既有契约是访问规则按 e2a 表达式求值，身份字段来自数据行与请求参数；`bot_id` 即 `user_access_agent_resource.resource_id`。

## 根因与修复决策

`_matches_agent_rule` 已支持 `bot_id` 参数，但 `Catalog._matches` 与两处调用点均未透传：`contexts()` 用数据行的 `resource_id`，`resolve()` 用请求指定的 `bot`。修复只在两处调用点补齐 `bot_id`，`_matches` 增加默认空值参数保持既有调用兼容；规则未提及 `bot_id` 时求值结果与之前一致。

## 回归证据与适用范围

- 新增 `tests/unit_tests/channels/web/test_enterprise_catalog_matching.py`，5 个用例覆盖规则助手、`Catalog._matches`、`contexts()` 投影与 `resolve()` 准入/拒绝。
- 红绿证据：去掉 `enterprise_catalog.py` 改动后 4 个用例失败（投影缺失、`resolve` 误拒/误放），补齐后 5/5 通过。
- 未验证范围：依赖真实 Manager 数据库行格式的端到端链路未单测；改动规则字段口径时需重跑该回归。

## 防错模式与资料同步

身份字段由调用点逐项透传，新增规则字段时需同时检查 `contexts()` 与 `resolve()` 两条路径。本次未新增 spec 变更。

## 遗留与后续

无。
