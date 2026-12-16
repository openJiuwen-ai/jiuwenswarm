# OfficeAce 在同一 AgentServer 内续接聊天输出

| 项 | 值 |
|---|---|
| 日期 | 2026-12-16 |
| 状态 | 服务端已实现，待 Relay 接入 |
| 关联规约 | [S_02 请求流水线](../specs/S_02_request-pipeline-dispatch.md#officeace-可恢复流) |

## 背景

TwoSign 反馈 E-1215-0102-32e9 中，WS 心跳超时后原请求在连接清理时被取消。
即使跳过连接取消，默认流处理器在写入关闭的 WS 时也会提前退出。业务层 chat.resume 不能代替输出订阅。

## 决策

OfficeAce 直连 WS 的 officeclaw 流式 chat.send 默认由 StreamRegistry 单独启动原有 pipeline，
保留默认 handler 的会话任务登记与主动中断。RecoverableStream 复用 WSSink 的 E2A 编码，
仅为带凭据的任务缓存预算处理后的输出。
同一把流锁串行处理订阅、重放和实时写入。连接关闭按当前订阅者核对，旧连接迟到的清理不影响新连接。
原 sequence 包含心跳等特殊值，因此增加独立 recovery_seq。Relay 在 E2A 转换前取出它，连续入队后推进游标。

断连保留 300 秒可覆盖现场约 159 秒的两端断开到重连间隔。缓存按字节淘汰，缺口明确报错。
不重发用户输入，不提供进程重启恢复。原方案以凭据决定任务是否保留，旧 Relay 仍会在断连时丢失任务。
调整后无凭据的任务在异常断连后继续消费输出，跳过网络写入，结束即回收。正常关闭仍取消。
无凭据时不开放查询或接管。即使后台已写入文件，客户端仍可能报错，重试前需核对副作用。
显式 client_disconnect 中断仍可清理会话，Relay 不能在暂时断链时发送它。

## 行为验证

见 `tests/unit_tests/agentserver/test_stream_reattach.py`。本地 WS 断开后，模拟 Agent 在没有订阅者时继续输出，
新连接收到控制响应、遗漏帧、实时终帧，原 Agent 只启动一次。另覆盖鉴权、重复接管、错误、主动取消、
超时和内存淘汰。实际 OfficeAce 与模型、MCP 工具联调仍待 Relay 配合。

2026-12-16 默认保留调整后，专项 19 项通过。无凭据直连首帧后中止 TCP 或用 1011 关闭，
模拟 Agent 继续写入临时工作目录的 architecture.md，任务回收后仍能读取。发送重置、正常关闭、
超时取消、鉴权拒绝和其他渠道分发均有覆盖。未真实触发心跳超时或调用外部模型。
扩展回归（tests/transport 及四组 AgentServer 测试）1,153 通过、29 跳过、3 失败。
分发表预期、_handle_mcp_app 登记和 HTTP 分页参数类型与已有基线记录一致。
