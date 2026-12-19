---
id: B_20261216_0816_fast-pong-serve-drain
title: WebSocket pong 等待出站 drain 扣住读循环的修复
type: B
author: yt2026
author_email: yintong3@huawei.com
modules:
  - jiuwenswarm/server
files:
  - jiuwenswarm/server/ws_fast_pong.py
  - jiuwenswarm/server/agent_ws_server.py
  - jiuwenswarm/server/front/server.py
  - tests/unit_tests/agentserver/test_agent_ws_fast_pong.py
designs: []
design_note: 协议层缺陷修复，无独立设计文档；移植自 dev-stable 线 !9192（原始事故 OA.05000010）。
---

# WebSocket pong 等待出站 drain 扣住读循环的修复记录

## 现象与根因

2026-10-26 企业 dev-stable 线生产事故 OA.05000010：AgentServer 向网关发送大流量流式输出时，
出站缓冲持续积压，网关侧 keepalive 的 pong 迟到并被判死，连接被主动关闭，长会话/团队流式
输出场景反复断链。原始修复在 dev-stable 线以 !9192 合入（含协议类、注入与回归测试）。

根因在 `websockets` legacy 协议的 pong 路径：`pong()` 走 `write_frame()` =
`write_frame_sync()` + `await drain()`。出站积压超过高水位后 `drain()` 挂起等缓冲排空，
而库读循环收到 ping 时内联 `await self.pong(...)`——pong 字节其实已同步进缓冲，但读循环
停在 pong 的 drain 行上，后续 ping 无人读取。即"读循环被 pong 的 drain 扣为人质"：不是
pong 发不出去，而是读循环悬停导致后续 ping 根本没被消费。

develop 线与 17g 企业发布线同用 `websockets` legacy serve 且未注入快速 pong 协议
（企业部署的 pong 容忍窗口更宽，但机制性风险相同），故按原始修复移植：仅取协议类与
serve 注入部分，dev-stable 修复中同步 IO 卸载的另一半不随迁（develop 已有自己的
离环体系与 Front/Worker 进程隔离）。

## 修复与取舍

- 新增共享模块 `jiuwenswarm/server/ws_fast_pong.py`：`_FastPongServerProtocol(WebSocketServerProtocol)`
  覆写 `pong()` 为纯同步路径（`State.OPEN` 检查 + `prepare_ctrl` 校验 + `write_frame_sync`
  直写 transport，永无 await）；`fast_pong_serve_kwargs()` 统一产出注入参数。两处 legacy
  serve 站点共用同一实现，避免路径漂移：
  - `AgentWebSocketServer._bind_transport`（AgentServer 兼容适配器）；
  - `AgentServerFront.start` 的 `legacy_serve` 分支（Front↔Gateway 监听，与 AgentServer
    同样面临网关周期 ping + 出站积压场景，检视意见确认后补齐注入）。
- 依据：RFC 6455 §5.5.2 对 pong 只要求 "as soon as is practical"；控制帧是协议独立
  类别（≤125 字节、可穿插分片消息中间）；`websockets` 新版 asyncio API 的
  `broadcast()` 路径亦用同步写不等 drain——"重要小帧不等数据面反压"与库内既有
  惯例方向一致（legacy 15.0.1 的 `write_close_frame` 实际仍走 drain，不在此列，
  勿以 close 帧为例）。
- legacy 导入失败时回退默认协议并打 warning（可观测，静默退化不可接受）。
- 备选与否决：不扩大出站帧礼让名单（治标且覆盖不了全部帧型）；不向新版 asyncio
  serve 注入（legacy 协议类与新 API 不兼容，留待 legacy 被移除的版本再评估）。

## 验证

- `tests/unit_tests/agentserver/test_agent_ws_fast_pong.py` 四例：
  1. `drain()` 永不返回时 `pong()` 须在 1s 内完成且 pong 帧（`0x8A`）已同步写入
     transport（修复前该用例超时失败，正是故障形态）；
  2. 连接非 OPEN 时静默跳过、不写帧；
  3. `_bind_transport` 向 legacy serve 注入 `create_protocol=_FastPongServerProtocol`；
  4. `AgentServerFront.start` 同样注入（两站点不漂移）。
- 本地 `uv run pytest tests/unit_tests/agentserver/test_agent_ws_fast_pong.py` 全过；
  113 环境（17g.beta01，websockets 15.0.1）热替换模块后行为用例复验通过。
