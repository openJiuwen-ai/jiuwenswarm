---
id: D_gateway-tenant-scoped-push-routing
title: Gateway 服务端推送租户限定路由契约（跨仓交付物）
type: S
author: douran
author_email: douran1@huawei.com
author_note: 本仓首次新增此文档的提交为 47c558fdc，作者为 douran。
modules: [protocol-contracts, session-management]
files: []
related: [F_20261207_1601_session_state_demolition, S_01_session-execution-state-contract]
---

# Gateway 服务端推送租户限定路由契约（跨仓交付物）

> 交付对象：agent_gateway 仓。本文由 jiuwenswarm session-state 重构（codex/session-state-design）产出，
> 依据：[会话状态实施记录](../../feature-impl/F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md) 与
> [会话执行状态权威契约](../jiuwenswarm/server/runtime/session/S_01_session-execution-state-contract.md)。

## 背景

企业版不同租户可能存在同名 session_id。现有 Gateway 普通 server push
（Worker/Front 直发的 `chat.processing_status`、`runtime.snapshot`、
故障中断帧等）在会话路由记录缺失或未命中时按**裸 session_id 回退路由**，
可能把 A 租户的状态帧投递到 B 租户的同名会话连接上。

Session-state 重构后，状态帧是客户端会话状态机的唯一权威输入
（版本化 `runtime_state_revision` 单调门），跨租户误投 = 客户端状态机
被外租户执行事实污染，且 revision 单调门无法识别这种污染（revision
是按会话分配的，同名会话各自的 revision 空间独立）。

## 契约要求

1. **租户作用域必达**：服务端推送帧必须携带租户限定路由键
   （`tenant_id`，或 Gateway 可解析的租户绑定 token）。Gateway 对
   状态类推送（`chat.processing_status`、`runtime.snapshot`、
   `goal.updated`、`chat.final`/`chat.error` 等 lifecycle 帧）：
   - 路由记录存在 → 按记录投递（现有行为）；
   - 路由记录缺失 → **不得回退裸 session_id**；丢弃并计数上报
     （`push_route_missing_tenant_scope`）。
2. **Gateway 不判业务状态**：Gateway 只按帧头路由，不读 payload、
   不推断 is_processing、不聚合兄弟流终态。兄弟流（同会话多流）的
   终态暂缓逻辑属于旧会话状态推断（TC-16 补偿时代），在投影契约下
   应整体移除：终态帧由 Worker/Front 按投影事实直发，Gateway 透传。
3. **team.stop 相关**：Gateway 侧不得为 team.stop 打补丁/包装会话
   处理器来抑制兄弟流终态帧。stop 的终态由执行事实
   （`cancelled`/`interrupted`）经正常出站链路发布。
4. **故障中断帧**：Supervisor 对已证实死亡 owner 的会话推送
   `runtime.snapshot`（同会话仍有忙碌执行）或版本化
   `chat.processing_status(false)`（个人版空闲）；企业版暂不直接广播
   （见 M0 spec），待本契约落地后可切换为租户限定直推。

## 投递语义与边界澄清（补丁 2，2026-12-09）

以下代码事实核对自 agent_gateway 安装包（commit `33f27d7`，非 editable wheel）。

### 投递语义：会话状态帧 = 该会话全部活跃连接必达

现状承载：Web 帧 `_send_message` 常规路径先按发起连接 `metadata.ws_id` 精确投递；
发起连接不在（断开/刷新换新 ws_id）时落到 **session 桶**
`_peers_for_session(session_id)`（`channel_manager/web/web_connect.py:659`），
投给所有绑定该 session 的连接（WS `_clients_by_key` + HTTP outbound 桶，
1768-1789 行）。session 桶就是"第二连接 / 刷新后新连接收帧"的现成机制。

契约要求（续前节编号）：

5. **投递语义（广播）**：会话状态帧（`chat.processing_status`、
   `runtime.snapshot` 等 lifecycle 帧）必须到达**该会话的全部活跃订阅连接**
   （session 桶语义），而不仅是发起 chat.send 的那条连接。多标签页 / 刷新重连后
   第二连接零帧视为路由缺陷，不允许以"只投发起连接"为正确行为。
6. **连接进桶契约已存在，状态帧投递必须复用，不得新建平行映射**：握手时连接按
   占位 session_id 注册（web_connect.py:2283 附近，注释明示"首条 chat.send 携带
   真实 session_id 时会 re-register 覆盖"）；此后每条带显式 session_id 的请求
   re-register 到真实 session（2725-2741）。

### 边界澄清：路由表 ≠ 会话状态

Gateway 侧两类现存机制均为**传输寻址表**，不违反"Gateway 不处理会话状态"原则：

| 机制 | 位置 | 性质 | 消费方 |
|---|---|---|---|
| WebChannel session 桶 `_peers_for_session` | web_connect.py:659 | 哪些物理连接绑定该 session（WS routing key + HTTP outbound） | 状态帧 / res 兜底 / session_live 直播投递 |
| SessionSharingRegistry | routing/session_sharing.py | 共享会话订阅表 `{session_id: {member_name: [Subscription]}}`（GodView / member 两角色） | 仅 team/robot 响应 fan-out（`SessionDispatcher.dispatch`），**不服务状态帧** |

允许 Gateway：按寻址键投递；维护连接→session 绑定与断连清表
（`unregister_by_ws_id`）。禁止：读业务字段判 is_processing / 终态；按业务状态
决定是否投递；对状态帧做暂缓或合并。

> 勘误：此前以日志 `[Registry] register: session=... member=GodView ...`
> 作为状态帧广播证据不准确——GodView 注册只证明 SessionSharingRegistry 在运行；
> 状态帧广播的承载是 WebChannel session 桶。本节以上述核对结论为准。

## 验收

- 同名 session_id、不同租户：A 租户的 busy/idle 帧绝不投递到 B 租户连接。
- 缺租户作用域的状态帧在 Gateway 侧被拒绝且有计数。
- 兄弟流终态帧不再被 Gateway 暂缓或合并。
- 同一 session 的多标签页 / 刷新重连：第二连接与发起连接收到同一版本化帧
  （同一 `runtime_state_revision`）；第二连接零帧即失败。


## 修复交付（2026-12-09 第二轮；已合入 agent_gateway 仓）

两个补丁已按下列内容合入 agent_gateway 仓（本地克隆 `E:/Projects/agent-gateway`，
基于 HEAD `05adde12c` 适配后提交：`7c2081184` 补丁 A、`4e1099027` 补丁 B；
仓内 web 通道测试 83 passed）。此前为即时验证曾直接打在本仓
`.venv/Lib/site-packages/agent_gateway/`（commit `33f27d7` 的 wheel）——
venv 重装会覆盖，**以仓内提交为准**。注意 wheel 基线（33f27d7）落后仓 HEAD，
两者路由代码有重构差异，合入以仓内适配版为准。

### 补丁 A：`chat.interrupt` 空壳 handler 加 intent 白名单（BUG-5 / R-126/R-127）

文件 `channel_manager/web/app_web_handlers.py`，`_chat_interrupt`（~4300 行）。
现状无条件回 `{"accepted": true}`；未知 intent 还会在 message_handler 的
CHAT_CANCEL 分支落空静默丢弃（四个 intent 子分支之外无任何处理），AS 侧
白名单从未生效。补丁：

```python
async def _chat_interrupt(ws, req_id, params, session_id):
    intent = params.get("intent") if isinstance(params, dict) else None
    # R-126/R-127：入口不得比下游更松——未知 intent 直接拒绝，禁止空壳 ack。
    normalized = str(intent or "cancel").strip().lower()
    normalized = {"stop": "cancel"}.get(normalized, normalized)
    if normalized not in {"cancel", "supplement", "pause", "resume"}:
        shown_intent = intent if isinstance(intent, str) else str(intent)
        await channel.send_response(
            ws, req_id, ok=False,
            payload={
                "event_type": "chat.interrupt_result",
                "intent": shown_intent,
                "success": False,
                "message": ("unknown interrupt intent: {!r} (expected one of: "
                            "cancel, supplement, pause, resume, stop)".format(intent)),
                "error": "unknown interrupt intent",
            },
        )
        return
    payload = {"accepted": True, "session_id": session_id}
    if isinstance(intent, str) and intent:
        payload["intent"] = intent
    await channel.send_response(ws, req_id, ok=True, payload=payload)
```

验证：S5 场景 REPRO → FIXED（ok=False 拒绝，payload 与 AS
`reject_interrupt_result_payload` 同形）。

### 补丁 B：会话状态帧 session 桶广播（BUG-4 / R-181，即上文契约要求 5 的实现）

文件 `channel_manager/web/web_connect.py`，`_send_message`，紧随
`delivery_scope == "session_live"` 分支之后插入：

```python
# ── 会话状态帧广播（R-181，D_gateway 契约补丁 2 投递语义）──
# metadata 带 runtime_state_revision 的帧是会话状态帧：必须到达该会话的
# 全部活跃订阅连接（含发起连接）。原先按发起 ws_id 精确寻址，session 桶
# 兜底只在发起连接消失时触发——双开必现第二连接零帧。
if live_metadata.get("runtime_state_revision") is not None:
    peers = self._peers_for_session(str(getattr(msg, "session_id", "") or ""))
    if peers:
        frame = self._serialize_frame(msg, None)
        for peer in peers:
            self._enqueue_send(peer, frame)
    else:
        logger.debug(
            "[WebChannel] status frame has no subscriber session_id=%s id=%s",
            getattr(msg, "session_id", ""), getattr(msg, "id", ""),
        )
    return
```

验证：双连接脚本（c1 发送、c2 metadata 绑定后收帧）REPRO → PASS——
c1 与 c2 均收到同一 `runtime_state_revision` 的 busy/idle 帧。
