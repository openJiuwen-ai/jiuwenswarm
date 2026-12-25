# 子代理同 scope 审批容量误拒与超时指纹污染

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 日期 | 2026-12-14 |
| 关联 | [[S_13]] N6/N14；agent-core PR !4459（issue #2751）；jiuwenswarm PR !12379（issue #8369） |

> **依赖状态（2026-12-14）**：agent-core !4459 仍为 open；本仓 `uv.lock` 锁定 rev `1be9f866` 与 agent-core `dev-stable` tip 仍是单 pending / `max_pending_per_session=5` / 无 `phase`。因此依赖升级前本仓实际行为仍是旧容量语义；本仓 rail 的 phase 分流为前向兼容（旧 rev 无 phase 时按 response）。!4459 合入并升级 `uv.lock` resolved sha 后，本文件描述的排队与超时相位才在生产生效。

## 现象

2026-12-09 自动化批跑日志中，同一子代理 scope 的并行工具调用（一个 batch 内多个 `read_file` / `bash`）只有第一张权限卡能进入审批，其余在 `SubagentApprovalRegistry.request` 直接抛 `SubagentApprovalCapacityError`，`subagent_permission_rail._resolve_ask` 按 DENY 收口，工具被无声拒绝。单日日志出现 32 次 `scope already has a pending approval`。

## 根因

1. **容量约束过早拒绝**：registry 对同一 `(session_id, agent_scope_id)` 的第二张未决审批直接拒绝。实际发卡已由 per-session `asyncio.Lock` 串行化（同 session 同一时刻只 send 一张卡），pending 本身可以安全排队；该约束把并行工具的正常审批当成了错误。
2. **超时类型混用污染拒绝指纹**：为排队/发卡增加截止时间后，排队超时与 sender 下发超时复用了 `SubagentApprovalTimeout`。该类型原语义是「已展示卡片的应答 TTL 到期」，rail 捕获后会把 `call_fingerprint` 记入 `_rejected_call_fingerprints`；但排队超时的卡片从未展示，用户从未见过，重试却被永久拒绝并触发 `_subagent_force_finish`。

## 修复口径

- **agent-core `SubagentApprovalRegistry`**：
  - 新增 `max_pending_per_scope`（默认 8），同 `(session, scope)` 的审批允许排队登记；`max_pending_per_session` 默认 5 → 16；只有超过 per-scope / per-session 上限才抛 `SubagentApprovalCapacityError`。
  - `request()` 入口计算 `deadline = loop.time() + timeout`，覆盖 session 锁获取与 sender 等待；排队超时抛 `SubagentApprovalQueueTimeout`，下发超时抛 `SubagentApprovalDispatchTimeout`。
  - `SubagentApprovalTimeout` 增加 `phase` 属性（`response` / `queue` / `dispatch`）；后两者继承前者，旧 pin 无 `phase` 时按 `response` 处理。
- **jiuwenswarm `SubagentPermissionRail._resolve_ask`**：捕获 `SubagentApprovalTimeout` 后按 `phase` 分流——`queue` / `dispatch` → reject **不记指纹**（与 `CapacityError` 同路径，重试可重新发起审批）；`response` → 记指纹 + reject（原语义）。
- **规约**：S_13 N6/N14 同步容量值、排队上限、deadline 与超时相位分类；本仓 PR 与 agent-core PR 互链。

## 验证

- agent-core `test_skill_authorization_subagent_approval.py`：13 passed（同 scope 排队、排队等锁超时、sender 卡死超时、排队取消、默认 per-scope=8 边界）。
- jiuwenswarm `test_subagent_permission_rail_queue_timeout.py`：3 passed（queue/dispatch 不记指纹，response 仍记指纹）。
- 手工：同 scope 8 张并行审批，逐张应答；第 7/8 张排队超时后重试同一调用仍会重新弹卡。
