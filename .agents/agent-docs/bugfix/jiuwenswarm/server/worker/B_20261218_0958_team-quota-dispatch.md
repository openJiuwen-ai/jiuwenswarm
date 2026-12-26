---
id: B_20261218_0958_team-quota-dispatch
title: 企业版团队配额查询未到达配额处理器
type: B
modules:
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/server/worker/execution_requests.py
  - tests/unit_tests/agentserver/test_team_control_handlers.py
  - tests/unit_tests/agentserver/test_front_method_validation.py
designs: []
design_note: 恢复已有团队配额查询的请求分发，沿用现有协议和配额规则。
author: xiaoxd16
author_email: xiaoxundong@huawei.com
---

# 企业版团队配额查询未到达配额处理器

## 现象与根因

[GitCode openJiuwen/jiuwenswarm Issue #8274](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8274) 反馈企业版无法查询团队配额。企业版已注册 `team.quota.get` 处理器。Worker 收到该请求后走了通用请求路径，导致调用方拿不到自己的团队用量。

## 修复与验证

在 Worker 的请求分发处将 `team.quota.get` 交给已有处理器。个人版仍在入口拒绝该请求。

回归测试在临时 SQLite 数据库中为请求人创建一个团队，再从 Worker 分发入口查询。修复前请求进入通用处理器。修复后只收到一条成功响应，请求 ID 与原请求一致，已用名额为 1，占用名额的团队 ID 与预置团队一致。个人版入口测试确认返回 `FORBIDDEN`。
