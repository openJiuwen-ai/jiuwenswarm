---
id: B_20261130_2207_agent-pool-aging-limits
title: 企业版 AgentManager 池不会老化：补容量/TTL 可配与默认槽 pin
type: B
author: hjh0606
modules:
  - jiuwenswarm/enterprise/tenant
files:
  - jiuwenswarm/enterprise/tenant/async_lru_cache.py
  - jiuwenswarm/enterprise/tenant/tenant_agent_pool.py
  - tests/unit_tests/enterprise/test_tenant_agent_pool_limits.py
designs: []
design_note: 对齐 issue #5195 / PR !11329；企业版默认开启池老化，默认租户槽 pinned。
---

# 企业版 AgentManager 池不会老化

## 现象与影响

企业版多租户下 `TenantAgentPool` 原先默认不限制容量与 TTL，空闲租户的
`AgentManager` 会常驻内存。需要可配置老化，同时不能误伤进程启动时的默认租户槽
（`get_default_manager` / `session.create` 等路径依赖其存在）。

## 行为与环境变量

仅 `JIUWENSWARM_EDITION=enterprise` 生效；个人版仍默认不限制。

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `AGENT_POOL_MAX_SIZE` | `100` | 非 pinned（非默认槽）条目的 LRU 上限 |
| `AGENT_POOL_TTL` | `600` | 滑动 TTL（秒） |

- 未设置 → 使用默认值（企业版默认开始容量/TTL 淘汰，淘汰后 `cleanup`）。
- 空串或 `<=0` → 该维度不限制。
- 非法非空 → warning 后回落默认。
- 默认 `tenant_key`（`build_tenant_key()`）pinned：不参与 TTL/容量淘汰。

注入方式：AgentServer 容器环境变量（如 Manager 容器模板 env、或
`jiuwenswarm-agentserver-env` ConfigMap）。

## 验证要点

- 启动日志：`[TenantAgentPool] enterprise cache limits: max_size=... ttl_seconds=...`
- 老化：`AgentManager auto-evicted from cache` 后同租户再请求出现 `creating AgentManager`
- 默认槽在短 TTL / 小容量下仍可 `get_default_manager`，`session.create` 不因默认槽缺失失败
