---
id: B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim
title: 企业版 swarmflow 人工审批挂起期 run 因租约缺失失联：Pod 回收（形态 1）/ route 漂移回复投错 Pod（形态 2），回复投递 not_active
type: B
author: taoliankuan123
author_email: 467460833@qq.com
modules:
  - jiuwenswarm/extensions/runtime_management_extension
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents/harness/team
files:
  - jiuwenswarm/extensions/runtime_management_extension/runtime_routed_client.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
designs: []
design_note: 根因来自 2026-12-19 tlk 集群日志实锤（审批回复 not_active）+ 代码全链路静态分析；2026-12-21 补充形态 2（route 漂移投错 Pod）实证——同一会话完整时间线取证（gateway route/reply/target-gone + agent-runtime reconcile stale→idle + agent-core 600s 超时）。2026-12-21 按方案 1（worker 侧 run 存活期主动续租）+ 方案 2（adapter 淘汰豁免接通 team_manager 注册表）实施修复：jiuwenswarm 分支 fix/agentserver-run-keepalive-release（run_keepalive 扫描循环 + team_manager.active_runtime_session_ids 聚合查询 + cleanup_session_adapter 豁免 + team_helpers 接入），agent-runtime 分支 fix/session-touch-agentserver-release（mTLS enforce 放行 agentserver 角色调 /api/session/touch）；未实施 pod_id 自钉与 route 亲和钉回（最小化取舍，若 touch 循环回归断链则形态 2 可能重现，依赖回归测试守住）。
---

# 企业版 swarmflow 人工审批挂起期 run 被 180s 空闲回收杀死，审批回复投递 not_active

## 现象与影响

企业版集群（tlk namespace）web 用户面：swarmflow 工作流执行到人工审批节点后，审批人未及时回复（人工审批的自然等待时长为分钟到小时级），保活链断裂引发两类表现——**形态 1（Pod 回收）**：agentserver Pod 被判空闲回收重建，run 进程随 Pod 死亡，审批回复投递失败（「回复投递给了不存在的 run」）；**形态 2（route 漂移，2026-12-21 新实锤）**：Pod 空闲 TTL 调大后 Pod 本体保留，但 **session→Pod 的 route 租约仍过期漂移**，审批回复被 agent-runtime 重新调度到另一个无 run 的 Pod，HTTP 200 静默失败，600s 人工超时后弹窗失效。两种形态同根因（审批挂起期无 touch），对用户的最终表现一致：该轮次永久悬死，无法通过重试恢复，只能重新发起 swarmflow。

影响面：企业版 `GATEWAY_AGENT_CLIENT_MODE=runtime`（Pod 池化）部署形态下，所有包含人工审批（human 轮）且等待时长超过租约有效窗口的 swarmflow 运行。个人版（WebSocket 直连、无 Pod 池）不受影响。形态 2 因触发条件是竞态（审批人回复时刻 vs 租约过期时刻），表现为**偶现**，比形态 1 更难定位。

## 复现条件

同时满足以下条件即可复现（形态 1 稳定复现；形态 2 为竞态偶现）：

1. 企业版部署，agentserver 由 agent-runtime 池化（`GATEWAY_AGENT_CLIENT_MODE=runtime`），空闲回收 TTL 生效（本环境 `JIUWENSWARM_SESSION_ADAPTER_IDLE_TTL_SEC=180`）；
2. 发起 swarmflow 会话，工作流推进到人工审批节点（human 轮挂起，等待外部回复）；
3. 审批等待时长超过租约有效窗口——期间**没有任何 touch**（见根因第 2 条的断链条件）；
4. 形态 1：Pod 空闲 TTL 短于审批等待时长 → Pod 被回收，回复投递 `not_active`；形态 2：Pod TTL 已调大（Pod 保留）但 **session route 租约已过期** → 审批人提交回复时 gateway 重新 route 被派到另一个无 run 的 Pod；
5. agent-core 侧人工回复等待有 600s 超时（`avatar_session_backend._await_human_reply`，超时日志 `[swarmflow] human session ... timed out after 600.0s`）——超时后弹窗失效，两种形态殊途同归。

日志签名：
- 形态 1：agentserver `[WF_DBG] chat.swarmflow_reply res ok=False ... error=not_active`；回收前 gateway `[RuntimeRouted] deferred keepalive stopped: ... reason=round_ended`（或 `touch_miss`）；
- 形态 2：gateway 同一次 reply 的 `POST /api/session/route` 与 `POST .../swarmflow-reply` **目标 Pod 不一致**（route 返回新 Pod IP）；agent-runtime 每 30s `reconcile stale pod → idle`；run 所在 Pod 日志仅有 600s 超时、无任何 reply 处理记录；gateway outbound `outcome=disconnected detail=request-target-gone`。

## 根因

**核心矛盾：保活与淘汰的「活跃」判定全部以「chat 轮次流量」为依据，而人工审批挂起是「无流量的活跃」——worker 内的 run 存活信号跨越四层边界后没有任何一层把它翻译成「Pod 活跃」。**

### 判定方视角：agent-runtime 只看租约，看不见工作流

agent-runtime（:8091）管理裸 Pod 池，与 agentserver 之间唯一的活跃信号是会话租约接口（`runtime_management_extension/session_route_client.py`）：`POST /api/session/route`（建租约）、`POST /api/session/touch`（续租）、`POST /api/session/rebind`。它**不解析 worker 的任何执行状态**——swarmflow workflow 是 worker 进程里的 asyncio task，挂在 team_manager 的 waiter/future 上等审批，纯内存状态，不出进程。判定依据只有一条：Pod 上的会话租约有没有人在 touch；没人 touch 超过 TTL（180s）→ stale → idle → 回收重建。

### 杀伤链 1：Pod 层保活断链（gateway deferred keepalive）

gateway 侧（`GATEWAY_AGENT_CLIENT_MODE=runtime` 时注册的 `runtime_routed_client.py`）承担续租：

1. chat.send → worker 以 `chat.processing_status_deferred` 后台化轮次 → gateway `_ensure_deferred_keepalive`（:811）启动 **20s 间隔 touch 循环**（`_deferred_keepalive_loop`，:846），为「轮次后台化但团队仍在 Pod 上」续租——这正是为 swarmflow 设计的保活。
2. 停止条件（`_stop_deferred_keepalive_if_round_ended`，:873）：收到 `chat.processing_status` 且 `is_processing=False` **且不带 `idle` 字段** → 判定「后台流真正退出」→ 停 touch（reason=round_ended）。另有 `touch_miss`（:857）自停：租约已不在时循环退出。
3. 设计意图（:880 注释原文）：「`idle` 为真的灯帧表示团队还在这台 Pod 上，只是本轮灯灭了，**继续 touch**。被按住的 team.idle 不会变成这帧。没有 `idle` 的 `is_processing` 为假才是后台流真正退出。」——正常企业版收口灯帧由 `_quiet_round_status_payload`（`team_helpers.py:3975`）生成，企业版**带 `idle: True`**（:4001-4002），保活保持。
4. **断链点**：审批等待期间，任何一条路径发出无 `idle` 的 `is_processing=False` 帧（`_team_processing_done_chunk`，`team_helpers.py:4006`——无活跃 runtime 报错、群聊 accepted、异常收口等多个分支在用），或前端重连/会话切换使 deferred 循环被取消（`_cancel_deferred_keepalives`，:920），touch 即断；且**没有任何机制会在审批等待期间重启它**——重启条件是「下一次 deferred 帧」，而审批挂起期不会再有新的 deferred 帧。touch 停止 → agent-runtime 180s 无租约 → Pod 回收 → worker 死 → run 死。

### 杀伤链 2：进程内 adapter 空闲淘汰（独立于 Pod 的并行杀手，更隐蔽）

`interface_deep.py` 的 `_evict_idle_session_adapters`（:4467）按 TTL 扫描淘汰空闲 session adapter（TTL 同为 180s，env 覆盖默认 2h）：

- 豁免判定（:4594-4599）`live_permission_owner or adapter.is_session_active(sid) or adapter.is_deep_agent_executing_for_session(sid)` 全部基于 **adapter 自己的注册表**（`_active_session_ids`、`_session_agent_tasks`、`_instance._invoke_active`）；
- chat 轮次 deferred 后台化后这些计数/任务全部归零，三个豁免条件全为 False；
- 而 swarmflow run 的真实 task 注册在 **team_manager 的 `register_stream_task`**（`team_manager.py:3822`）——另一张注册表，淘汰豁免**看不到它**；
- → 180s 后 session adapter 被 `cleanup_session_adapter`（:4518）→ session runtime 释放 → run 的执行上下文死亡（审批 future 悬空）。**即使 Pod 未被回收，这个进程内淘汰也会独立杀死 run。**

### 形态 2：TTL 调大后的残留形态——session route 漂移（2026-12-21 tlk 实锤）

Pod 空闲 TTL 调大后 Pod 不再被删除（「pod 一直在」），但问题并未消失，而是退化成更隐蔽的形态：**审批回复被路由到错误的 Pod**。样本会话 `web_1a29739e9bb`（2026-12-21 14:11-14:26）完整时间线：

| 时间 | 事件 | 证据 |
| --- | --- | --- |
| 14:11:25 | 会话创建，route → Pod 36.171（vyqo0i4kqv） | gateway 全部 southbound 打 36.171 |
| 14:11:29 | chat.send → swarmflow run 在 36.171 启动 → 遇 human 节点**挂起**；**touch 从此彻底停止**（该轮次未触发 deferred keepalive，日志零启停记录） | gateway touch 日志止于 14:11:25 |
| 14:16:06 | 审批人第 1 次回复 → gateway 先调 `POST /api/session/route`（对每个请求先 route 再发）→ agent-runtime **返回另一 Pod 37.13** → reply 打到 37.13 | route POST 与 reply 同秒；`outcome=disconnected detail=request-target-gone` |
| 14:18 / 14:25 | 重试 reply 仍打 37.13 → 全部丢失 | gateway southbound 日志 |
| 14:26:00 | run 侧 600s 人工超时 | `[swarmflow] human session wf-...-human-3 timed out after 600.0s waiting for a reply`（打在 36.171 上，全程**零 reply 处理记录**） |

机制：agent-runtime 的 route 决策完全依赖会话租约；审批挂起期无 touch → 租约过期 → `/api/session/route` 被再次调用时 agent-runtime 按调度逻辑把会话派给另一个「空闲」Pod。佐证：agent-runtime 每 30s 对两个在服务 Pod 输出 `reconcile stale pod → idle`（租约信号缺失的现行证据）；run 所在 Pod 全程存活。**「偶现」的解释**：竞态——审批人在租约有效窗口内回复则 route 不漂移、正常送达（同期会话 `web_1a29747de23` 即成功样本）；超过窗口即丢失，丢失概率取决于「touch 停止时刻」与「审批人回复时刻」的间隔。

### 投递侧：为什么报「不存在的 run」

审批回复到达时的代码路径：`handle_swarmflow_reply`（`interface_deep.py:17907`）→ 构建 `HumanAgentMessage(target="swarmflow:<run_id>:<corr>")` → `team_manager.interact`（`team_manager.py:3330`）→ `get_active_team_name(session_id)` 查不到（run 已死）→ **`return False, "not_active"`**（:3356）。恢复尝试 `wait_for_resumable_runtime`（:3340）只针对 paused 状态的会话，run 已死的会话无法恢复。

### 时间轴（与现象逐点对齐）

```
T+0       chat.send → run 启动 → 遇 human 节点 → 弹审批，run task 挂起
T+1.5s    轮次 deferred 收口 → gateway 启动 20s touch 循环
T+X       无 idle 收口帧 / 前端重连 / touch_miss → touch 断，且不再重启
T+X+180s  agent-runtime：无租约 → stale → idle → 删 Pod（杀伤链 1）
          同期 worker 内 adapter 180s 淘汰扫描命中（杀伤链 2，先于或独立于 Pod 回收）
T+Y       审批人提交回复 → swarmflow_reply → interact → not_active
```

## 解决方案

按优先级分三档；**根治方案 1 是唯一同时消除两种形态（Pod 回收 + route 漂移）、且不依赖状态帧序列、对帧路径回归免疫的方案**。

### 方案 1（根治，推荐）：run 存活期主动续租，与流量解耦

worker（agentserver）侧在 swarmflow run 存活期间向 agent-runtime 周期性 `touch`（复用 `RuntimeSessionRouteClient` 的 touch 接口，间隔取 touch TTL 的 1/3 左右，如 20s）。run 进入 human 等待态时启动、run 终态（completed/failed/stopped）时停止。保活由「run 存活」直接驱动，不再依赖 gateway 对状态帧序列的推断，同时对帧路径回归免疫。

**touch 在本问题中承担双重职责，两种形态一并根治**：

- 维持 **Pod 级租约**：agent-runtime 不再把在服务 Pod 判 stale→idle → 形态 1（Pod 回收杀 run）消除；
- 维持 **session→Pod 的 route 记录稳定**：审批回复经 gateway `POST /api/session/route` 时返回的仍是 run 所在 Pod → 形态 2（route 漂移投错 Pod）消除。

需要 agent-runtime 侧支持 Pod 内进程发起的 touch（现有接口按 session 维度即可）；同时建议 agent-runtime 的 route 决策把「该 Pod 上存在活跃 run」纳入亲和权重，作为租约之外的第二道保险。

### 方案 2（补丁，可与方案 1 并行）：接通两张注册表

adapter 空闲淘汰豁免接入 team_manager 的 run 活跃查询：`_evict_idle_session_adapters` 的豁免条件增加 `team_manager.is_runtime_active(session_id)` / `_has_team_stream_task(...)`（`team_manager.py` 已有对应查询）。改动一处（`interface_deep.py:4594` 豁免条件），消除杀伤链 2。

### 方案 3（补丁，路由与可观测性）：reply 的粘性路由与失败自愈

针对形态 2 的投递侧加固，可与方案 1/2 叠加：

1. **粘性路由**：`chat.swarmflow_reply` 属于「必须命中原 Pod」的请求——gateway 维护 run→Pod 映射（run_id 随 deferred/弹窗事件下发），route 时对 reply 强制 sticky 到原 Pod；或 agent-runtime 的 route 接口支持按 session 粘住原 Pod、不重新调度；
2. **失败显式化**：打到错误 Pod 的 reply 目前 HTTP 200 静默失败（`not_active` 被吞）。worker 侧显式回传可区分错误码（如 `RUN_ROUTE_MISMATCH`），gateway 收到后按 run_id 反查真实 Pod 重投一次——把「偶现静默丢」变成「可观测、可自愈」；
3. **人工超时对齐**：agent-core 人工回复等待为 600s 超时，需确保任何环境下 touch 有效窗口 ≥ 600s，否则超时先于漂移成为瓶颈。

### 方案 4（帧级补丁，不推荐单独使用）：审批等待期维持保活帧

审计所有发出 `chat.processing_status(is_processing=False)` 的路径（`_team_processing_done_chunk` 的 6 处调用点），审批挂起场景改发带 `idle: True` 的 `_quiet_round_status_payload` 形态帧；或 gateway 侧对 human 等待类事件帧（human_prompt / waiting_input）不执行 `round_ended` 停止、收到后重启 deferred keepalive。缺点：依赖逐帧枚举，新增路径仍可能回归；且无法覆盖「deferred keepalive 从未启动」的分支（本形态 2 样本即属此类）。

### 部署侧临时规避（不改代码，止血用）

1. 调大 `JIUWENSWARM_SESSION_ADAPTER_IDLE_TTL_SEC`（如 7200），缓解杀伤链 2；agent-runtime 池的 Pod 空闲 TTL 与 **session route 租约 TTL** 同步调大（≥ 人工审批最长等待，如 1h），同时缓解形态 1 与形态 2。代价：空闲 Pod 滞留时间变长，池容量占用上升；
2. 运维口径：人工审批尽量在发起后尽快处理（缩小与租约窗口的竞态暴露面）；
3. 已悬死的 run 无法恢复，只能重新发起 swarmflow（两种形态下审批回复均无 waiter 可达，重放无效）。

### 关联既有问题

2026-12-17 web 冻结排查中已观察到「agent-runtime 把正在服务的 Pod 标记 stale→idle（租约未接通）」（见 memory jiuwenswarm-enterprise-cluster / jiuwenswarm-web-freeze-investigation）；2026-12-21 agent-runtime 30s 周期日志 `reconcile stale pod → idle`（两个在服务 Pod 连续命中）为该缺陷的现行证据。与本问题同源：服务中的 Pod 因租约信号缺失被池侧回收或重调度。方案 1 落地后该类现象一并消除。
