---
id: B_20261201_2140_agent-id-quota-policy-match
title: "企业版 agent_id 配额策略匹配失效（issue #7427 / PR #11164）"
type: B
author: DaiYuxin511
author_email: 455472400@qq.com
modules:
- jiuwenswarm/enterprise/team
- jiuwenswarm/enterprise/capabilities/workspace
- jiuwenswarm/enterprise/tenant
- jiuwenswarm/server/handlers
- jiuwenswarm/channels/web
- jiuwenswarm/channels/web/frontend
files:
- jiuwenswarm/enterprise/capabilities/workspace/quota.py
- jiuwenswarm/enterprise/capabilities/workspace/fs_quota_guard.py
- jiuwenswarm/enterprise/team/handlers.py
- jiuwenswarm/enterprise/tenant/tenant_context.py
- jiuwenswarm/enterprise/tenant/tenant_identity.py
- jiuwenswarm/enterprise/tenant/bind_request.py
- jiuwenswarm/enterprise/tenant/multi_tenant_strategy.py
- jiuwenswarm/enterprise/tenant/tenant_agent_pool.py
- jiuwenswarm/server/handlers/bootstrap.py
- jiuwenswarm/server/http_invoke.py
- jiuwenswarm/channels/web/enterprise_catalog.py
- jiuwenswarm/channels/web/frontend/src/EnterpriseEntry.tsx
designs: []
design_note: "本次修复企业版 agent_id 维度的配额策略匹配（issue #7427），针对 PR #11164。根因包含 e2a 锁定版本缺 agent_id 允许名、DB match_expr JSON 字符串形式被 e2a 拒绝、agent_id 传递链路缺失与 agent_identity 优先选择；属于既有行为小范围修复，未另建设计文档。"
---

# 企业版 agent_id 配额策略匹配失效（issue #7427 / PR #11164）

关联：[openJiuwen/jiuwenswarm PR #11164](https://gitcode.com/openJiuwen/jiuwenswarm/pull/11164)、
[issue #7427](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7427)。

## 根因与修复

PR #11164 围绕 issue #7427「agent_id 维度的 workspace/team 配额策略不生效」做了三处修复：

1. **传参贯穿**：`TenantContext` 新增 `agent_id` ContextVar，workspace/team 配额匹配、workspace 写盘门禁（`fs_quota_guard` / `check_path_write`）、bootstrap session.create 校验全部接受并透传 `agent_id`；`bind_request` / `multi_tenant_strategy` / `tenant_agent_pool` / `tenant_identity` 同步透传。
2. **DB JSON match_expr 解码**：Manager 把单子句 `match_expr` 存为 JSON 字符串字面量（`"\"bot_id in ('x')\""`），多子句存为 JSON 数组字符串；e2a `_parse_match_expr` 只处理数组形式，字符串字面量形式让 `ast.parse` 见到字符串常量被 `_validate_match_ast` 拒绝，所有 JSON 编码的单子句策略静默回退。`quota._decode_match_expr` 在 `_pick_policy` 调 `matches()` 前把两种 JSON 形式归一为原始表达式 / list。
3. **agent_id 取值优先 display identity**（含 CR-11164-01/02 修复）：gateway 经 `X-Agent-Identity-Id` → `metadata.agent_identity.agent_id` 转发用户面 agent_id；`request_identity`、`extract_agent_id`（TenantContext 绑定链）与 bootstrap `_reject_session_create_if_quota_blocked` 三处统一以此优先、routing 兜底（routing.agent_id 是网关 invoke 层 MD5 哈希，非用户面 agent 标识）。`EnterpriseEntry.tsx` 的 `agentId` 回退到 `agent_name`；`enterprise_catalog._decode_match_expr` 在 catalog 读取侧同样补 DB JSON 字符串解码（防御性）。CR-11164-01/02 修复前 `extract_agent_id` 与 bootstrap 只读 routing（恒空），CR 后三通道一致取 display identity 优先。

## 验证

PR 新增/补全回归：`test_bootstrap_quota_agent_id`（5）、`test_team_control_handlers`（22）、`test_workspace_quota_agent_id_match`（18）、`test_tenant_identity_extract_agent_id`（7）—— 52/52 issue #7427 相关用例通过（CR-11164-01/02 修复后新增 `extract_agent_id` display-identity-first 覆盖与 bootstrap display-identity 优先用例）。

## 遗留风险（本轮复盘新增）

agent_id 相关变量之间存在**多层、互不等值**的取值，导致配额策略可能与管理面配置的 agentID 冲突：

- `metadata.routing.agent_id`：为网关 invoke 层 MD5 哈希，非用户面 agent 标识，仅作 fallback。
- `metadata.agent_identity.agent_id`：用户面 agent_id，来源自 gateway 连接级展示身份。
- `contexts().agent_id`：管理器按运行时/Agent 模板实时计算出 43 位 base62 agent_id；`agent_name` 为管理员配置的展示名（默认 `agent_<id>`）。

本轮实测（user1 / group `__none__`）发现：`contexts().agent_id = o13XB2sMPThltrLciN4FZKRYcer1g3D81haGYRJ8uKm`，而管理面 `agent_definition.agent_id = EhB0zSVAlrcTSiJzENrOASrB8n4ctS2l2CNwVcHIXzk`，两者不一致；管理面 `agent_name = agent1` 亦与之不同。

结论：PR #11164 的配额 `agent_id` 匹配实际落在 `contexts().agent_id`（43 位 id），而管理面配置/展示的 agentID 与展示名两条链路均可能因此不命中。后续需将配额 agent_id 语义与管理面/运行时取值收敛，或在策略配置侧统一使用同一标识。
