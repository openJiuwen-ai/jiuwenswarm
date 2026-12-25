# B_17 — ACK-only 派发把「已受理」声明成「已完成」，长流水线收到假终态

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-14 |
| 严重程度 | 高（任务状态错报 + 流内产物在终态清理后到达而丢失） |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（`_yield_runtime_accepted`）、`interface.py`（facade 哨兵）；契约侧 `jiuwenswarm/common/e2a/gateway_normalize.py`；消费端 `gateway/.../acp/acp_connect.py`、`channels/acp/app_acp.py` |
| 关联 spec | common `S_02_e2a-protocol.md`（新增 N13；N10 反向关流口径扩展） |
| 测试基线 | e2a 定向、ACP/CLI/facade 用例及中断/续跑/流边界回归全部通过（命令与结果见「回归证据」） |
| 关联单 | BUG20261202429516 / issue #8337 |

## 现象与影响

26.11.4 移动端/小程序创建 PPT：前端横幅在任务仍在执行时显示「任务执行完成」（耗时约 5 分钟、已调用 100+ 工具），PPT 文件未送达；用户追问后才补发。

同一轮同时具备四个条件才会出现：skill 加速多段长流水线（主段 >4 分钟）、流内 HITL 卡片、卡片被答后平台超时兜底又补发一次回答、产物在主段流内以 `chat.file` 推送。此前的短平快场景里谎报窗口只有数秒，未暴露。

## 关联契约

E2A 出站分派规则（common `[[S_02]]`）：`AgentResponseChunk.is_complete=True` 默认映射为 `e2a.complete` + `is_final=True`。HITL 暂停帧已有同构先例：E2A 层 `is_final=False`，反向解析时仍让传输层关流。

本次新增 N13：`payload.ack_only is True` 的完成帧不得声明 invocation 终态。

## 根因与修复决策

### 因果链

```
第一次卡片回答（合法）→ 主段开跑并持有输出租约
平台超时定时器对同一卡片补发第二次回答
  → send_input 注入成功，但 attach_output 拿不到租约
  → _reattach_interrupt_output 有界重试全部失败
  → 走 _yield_runtime_accepted() 收尾
  → 收尾帧 payload=None + is_complete=True
  → gateway_normalize 通用完成兜底 → e2a.complete + is_final=True
  → relay/云侧 e2aToLegacyFrame 得到 is_complete=true 的 chat.final
  → 云侧判 invocation 终态、persistAndCleanup 清帧队列
  → 主段稍后推送的 chat.file 因 request_id 已不在队列而被丢弃
```

机制层的说谎点是 `_yield_runtime_accepted` 的第二个 yield：它表达的是「输入已受理、输出租约在另一条流上」，却沿用了「本请求完成」的通用编码。只修触发层（幂等拒收/平台定时器）不能消除后果：被拒的重复回答仍是一条要关闭的请求；用户在主任务运行中合法插一句话也会走同一条 ACK-only 路径。

### 决策

1. 收尾帧 payload 打标：`{"event_type": "chat.invocation_ack", "ack_only": True, "accepted_request_id": rid}`，`is_complete=True` 仅表示本次请求的传输流结束。
2. `gateway_normalize.e2a_response_from_agent_chunk` 在通用完成兜底前识别 `ack_only`，恒定输出 `e2a.chunk` + `is_final=False`；不保留功能开关——这是缺陷修复，默认关等于默认保留丢产物，灰度由发布批次承担。跨仓前置条件见 B_14 决策 5：relay-claw 必须先于/同车适配 ack 关流，否则 OfficeAce 侧 ACK-only 请求会悬挂。
3. 反向 `e2a_response_to_agent_chunk` 的关流判定从 HITL 专用扩为「E2A 非终态、传输层需关流」，覆盖 `chat.invocation_paused` 与 `chat.invocation_ack`，避免 Gateway 消费循环因等不到终帧而悬挂。
4. 五个 `_yield_runtime_accepted` 调用点（goal 控制 / attach 失败 / 租约重试失败 / 普通 attach 失败）语义一致，单点修改即全覆盖；code/flash 子类无此路径。
5. 消费端成对收口：facade 主循环在 ack 哨兵命中处**先置位
   `facade_emitted_terminal_chunk` 再透出 ack 帧**（与 HITL paused 的置位+透出同款），
   wire 上由 `e2a_response_from_agent_chunk` 映射为非终态 `e2a.chunk`，流末兜底
   不再合成假终态；suppress 路径 `_normalize_nested_stream_chunk` 仍把 ack 帧当
   哨兵返回 `None`（不写历史、不进 A2UI 镜像）；gateway `_is_terminal_stream_chunk`
   吞掉 ack 帧不作为业务事件下发，web/移动通道由网关流尾补发的
   `chat.processing_status(false)` 收口；ACP 的 e2a/jsonrpc 两处 ack 分支对直喂
   Message 的路径收口（网关主路径 ack 被 MessageHandler 哨兵吞掉，prompt 由
   processing_status 兜底）；CLI `app_acp` 收到 ack chunk 即输出 JSON-RPC 结果。
   判定统一用 `is_ack_only_body`，避免再出现"只认 is_final → 请求挂起"。

### 拒绝的方案

- **复用 `chat.invocation_paused`**：语义错误（paused = 等待用户输入），前端会渲染等待卡，还可能误触 resume handoff。
- **静默结束流、不发收尾帧**：上游簿记悬挂，「已受理」信息丢失，各层对无帧结束的容忍度未证实。
- **保留 `e2a.complete` 只加 payload 标记**：云侧不看 payload 仍按 `is_final` 关单，等于没修。
- **在 adapter 里按开关直接发不同 payload**：把线协议决策散到适配层；统一放在 normalize 边缘。
- **把是否修复做成环境变量开关**：env 进程级全有全无，不是灰度工具；默认关还会让缺陷继续存在。

## 回归证据与适用范围

候选：本工作区（基线 `3ee5c98a26` + 本次改动），Python 3.13.12，`-p redirect_editable`。

```
pytest tests/unit_tests/e2a/ 全域 + 中断/续跑/steering 18 个文件        310 passed
pytest 定向 7 文件（gateway_normalize / integration_bridge /
  message_handler_ack_sentinel / facade_ack_only_outbound /
  deepresearch_rewrite_fast_path_adapter / acp_channel / app_cli）      171 passed
```

新增/加强用例：

- adapter：`test_ack_only_dispatch_tags_terminal_frame_as_accepted` — 租约被占 + 续跑注入时出站恰为 `runtime.accepted` + `chat.invocation_ack`，无 `is_complete` 业务标记。
- normalize：ACK-only、普通完成、HITL 暂停三组（含反向解析关流）。
- facade：`test_nested_ack_only_frame_stays_sentinel`（suppress 路径哨兵返回 None）、`test_ack_only_stream_sentinel_detection_without_a2ui_suppression`（默认路径认出哨兵）、`test_facade_emits_ack_only_frame_and_wire_stays_non_terminal`（主路径置位并透出 ack 帧，facade + 线编码组合断言出站不是 `e2a.complete / is_final=True`）。
- gateway：`test_message_handler_ack_sentinel.py` — ack 帧按终流哨兵吞掉，不写 robot_messages；普通 final 不受影响。
- ACP：`test_ack_only_e2a_frame_finalizes_request_and_clears_context`、`test_ack_only_jsonrpc_prompt_finishes_without_processing_idle`。
- CLI：`test_run_acp_ack_only_chunk_prints_result_instead_of_hanging`。

未覆盖：真实云侧/relay 链路的端到端回放。relay-claw 的 ack 关流适配是发布前置
条件（见 B_14 决策 5），完成后再在灰度链路观察 `chat.invocation_ack` 帧计数与任务终态。

## 防错模式与资料同步

- 模式：**段结束 ≠ invocation 结束**。任何「本请求结束」帧都必须区分传输关闭与业务终态；默认兜底不得把未知语义的完成帧一律升级成终态。
- 已同步：common `S_02_e2a-protocol.md`（N10 反向关流口径、N13）及 `B_14_ack-only-terminal-frame.md`。
- 待同步（跨仓，发布前置）：relay-claw 把 `chat.invocation_ack` 当本次请求的关流信号、排除出业务帧判定、`drainControlFrames` 收到即返回、事件转换层 GAP skip；云侧按非终态处理。

## 遗留与后续

1. 第 0 层：平台 HITL 超时定时器未随卡片消费取消（未验证，需云侧排查）。
2. 第 1 层：同一卡片二次作答的幂等拒收（建议复用中断域活卡/`{id}#n` 代际机制）。
3. 发布顺序：relay-claw 先行/同车适配 ack 关流（B_14 决策 5），再灰度、全量；不保留旧兜底路径。
4. HTTP unary 的 `runtime.accepted` 走 `AgentResponse` 单次应答，不产生流式终态语义，不在本次范围。
