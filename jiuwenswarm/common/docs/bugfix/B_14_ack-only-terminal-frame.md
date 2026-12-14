# B_14 — ACK-only 受理帧走通用完成兜底，E2A 层把「已受理」编码成 invocation 终态

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-14 |
| 严重程度 | 高（消费端据此清理在途队列，长流内产物丢失） |
| 范围 | `jiuwenswarm/common/e2a/gateway_normalize.py`（`e2a_response_from_agent_chunk` / `e2a_response_to_agent_chunk`） |
| 关联 spec | `S_02_e2a-protocol.md`（新增 N13；N10 反向关流口径扩展） |
| 测试基线 | `tests/unit_tests/e2a/test_gateway_normalize.py` 16 passed |
| 关联单 | BUG20261202429516 / issue #8337；服务端侧归档 `server/docs/bugfix/B_17_ack-only-dispatch-terminal-claim.md` |

## 现象与影响

AgentServer 在「输入已受理、输出租约在另一条流」时返回的 ACK-only 收尾帧（`is_complete=True`）被通用兜底映射为 `e2a.complete` + `is_final=True`。relay/云侧 `e2aToLegacyFrame` 据此生成 `is_complete=true` 的 `chat.final`，把仍在运行的主段判为终态并清理帧队列；主段随后推送的 `chat.file` 失去接收方。

## 关联契约

`[[S_02]]` 出站分派规则。HITL 暂停帧已是同构先例：E2A 层 `is_final=False`、反向解析时仍以 `is_complete=True` 关闭传输流。ACK-only 复用同一形状，新增 `chat.invocation_ack` 事件。

## 根因与修复决策

### 根因

`e2a_response_from_agent_chunk` 只认识 `is_complete`，不认识「这次完成只结束当前请求」。ACK-only 收尾帧没有可供区分的 payload，落入通用完成兜底，语义从「已受理」升级为「invocation 成功结束」。说谎点不在本函数，但它把上游的含糊声明放大成了线协议终态。

### 决策

1. 识别 `ack_only` 完成 chunk（`is_ack_only_body` 单一谓词），恒定映射为
   `e2a.chunk`、`is_final=False`、`status=in_progress`，`body` 带
   `event_type=chat.invocation_ack`、`ack_only`、`accepted_request_id`，并保留
   `delta=pl` 供消费端读取字段。
2. 反向 `e2a_response_to_agent_chunk`：`_is_hitl_stream_terminal_body` 改名为
   `_is_stream_transport_terminal_body`，把 `ack_only` / `chat.invocation_ack` 与
   HITL 暂停并列——E2A 非终态帧也要关传输流，否则 Gateway 消费循环会一直等下一帧。
3. `chat.invocation_paused` 与普通完成帧路径保持原样。
4. 不保留功能开关：这是缺陷修复，默认关等于默认保留丢产物；灰度由发布批次承担。
5. **跨仓发布依赖（必须满足）**：relay-claw（OfficeAce）直连 AgentServer，以 WS
   `is_final` / payload `is_complete` 作为请求队列唯一关流信号。`is_final=false` 的
   `chat.invocation_ack` 对它不是“可忽略事件”，而是“永远等不到关流”。因此
   relay-claw **必须先于或与 AgentServer 同车发布**：①连接层把 ack 事件当作本次
   请求的关流信号（不得据此判 invocation 完成）；②从
   `isPermissionContinuationBusinessPayload` 排除；③`drainControlFrames` 收到即
   返回；④事件转换层列入 GAP skip。旧 relay + 新 server 的混跑窗口会让 ACK-only
   请求悬挂，不能按“未知事件忽略”处理。
6. 仓内消费端成对收口：facade 主循环在 ack 哨兵命中处**先置位
   `facade_emitted_terminal_chunk` 再透出 ack 帧**——ack 帧按「传输终态、业务
   非终态」出站，流末兜底不再合成 `{"is_complete": True}` 假终态；gateway
   `_is_terminal_stream_chunk` 把 ack 帧当哨兵吞掉（不写历史、不作为业务事件
   下发），web/移动通道的请求流由网关流尾补发的 `chat.processing_status(false)`
   收口；`channels/acp/app_acp.py` 收到 ack chunk 即输出 JSON-RPC 结果；
   `gateway/channel_manager/protocol/acp/acp_connect.py` 的 e2a/jsonrpc 两处 ack
   分支是直喂 Message 路径的防御收口（网关主路径 ack 被 MessageHandler 哨兵先吞，
   prompt 由 processing_status 兜底收口）。判定统一用 `is_ack_only_body`。

### 拒绝的方案

- **在 adapter 直接改 payload 并按开关分支**：灰度决策散落两处；线协议语义应集中在 normalize 边缘。
- **把是否修复做成环境变量开关**：env 是进程级全有全无，不是灰度工具；默认关还会让缺陷继续存在。灰度应靠发布批次，回退靠提交/部署回滚。
- **复用 `chat.invocation_paused`**：语义错误（等待用户输入 vs 输出租约在别处），且会触发前端等待卡。
- **只改正向、不改反向关流**：Gateway 收到非终态 chunk 后 `queue.get()` 悬挂，长连接超时。
- **静默丢弃收尾帧**：上游无法确认「已受理」，簿记悬挂。

## 回归证据与适用范围

候选：本工作区（基线 `3ee5c98a26` + 本次改动），Python 3.13.12。

```
pytest tests/unit_tests/e2a/test_gateway_normalize.py                 16 passed
pytest tests/unit_tests/a2ui/test_integration_bridge.py               49 passed
pytest tests/unit_tests/gateway/test_message_handler_ack_sentinel.py   4 passed
pytest tests/unit_tests/agentserver/test_facade_ack_only_outbound.py   1 passed
pytest tests/unit_tests/agentserver/test_deepresearch_rewrite_fast_path_adapter.py   65 passed
pytest tests/unit_tests/channel/test_acp_channel.py                   33 passed
pytest tests/unit_tests/test_app_cli.py                                3 passed
```

定向 7 文件合计 171 passed；e2a/ 全域与中断/续跑/steering 18 文件 310 passed。

新增用例覆盖：

- ACK-only：`e2a.chunk` + `is_final=False`，事件/字段完整，反向解析 `is_complete=True` 且字段保留；
- 普通完成（空/带内容）：仍为 `e2a.complete` + `is_final=True`；
- HITL 暂停：仍为非终态 chunk，反向仍关流；
- 消费端：ACP e2a 路径清上下文并回 prompt result、ACP jsonrpc 路径无需 processing idle 即收尾、CLI 收到 ack 不挂起、gateway 把 ack 帧当哨兵吞掉；facade 主路径透出 ack 帧且流末不再合成假终态（facade `process_message_stream` + `encode_agent_chunk_for_wire` 组合用例）。

未验证：真实 relay/云侧消费端对新事件的渲染与忽略策略。relay-claw 的关流适配是
**发布前置条件**（见决策 5），未完成前不能把本改动发到 OfficeAce 链路；云侧需在
灰度链路登记 `chat.invocation_ack` 后联调。

## 防错模式与资料同步

- 模式：**novel 完成语义先过白名单**。新增「完成但非终态」的类型时，正向映射和反向关流必须成对修改，并确认旧消费端把未知非终态事件当可忽略事件处理。
- 已同步：`S_02_e2a-protocol.md` N10/N13；服务端归档 B_17；仓内 ACP/CLI/facade 消费端。
- 待同步（跨仓）：relay-claw `docs/architecture/relay-agent-implementation.md` 的 E2A 事件映射表。

## 遗留与后续

1. 观察 `chat.invocation_ack` 发射量与云侧任务终态，确认没有提前关单。
2. 云侧需把该事件按非终态处理；旧端收到未知 event_type 时应忽略而不是关单。
3. 触发层（平台超时定时器不取消、同卡片二次作答幂等）由云侧与服务端另行跟进。
