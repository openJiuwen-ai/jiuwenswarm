# Harness 错误出口缺少稳定分型且异常标记破坏生产者 code

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-21 |
| 严重程度 | 中：错误事件契约与框架异常兼容 |
| 范围 | common/auto_harness/service.py、context_overflow_recovery_rail、llm_retry_notify_rail、multimodal_image_rail |
| 关联 spec | [S_20](../specs/S_20_stream-event-emission-channel.md)、[S_22](../specs/S_22_native-multimodal-image-input.md) |
| 关联问题 | GitCode #8716 / PR !12954 |
| 测试基线 | 相关 PR 回归 572 passed / 1 failed（依赖缺失，详见 server B_21）；重试 rail 34 passed |

## 现象与根因

auto-harness 的拒绝出口、上下文恢复终止和模型重试耗尽缺少稳定 code。
模型重试诊断不一定存在 stage，直接索引可能抛 KeyError。图片 rail 为异常写入字符串
code 会覆盖 agent-core 的整数状态码或已有上游码，并影响异常字符串与序列化行为。

## 决策

业务拒绝与 guard 在事件载荷补码；模型重试优先超时 stage，再区分重复输出与通用耗尽。
图片 rail 不改写生产者异常 code，413 由异常链和词法识别，图片审核由既有词法识别。
wire 结构、码表和消费状态统一维护在 [server S_03](../../../../server/docs/specs/S_03_runtime-agent-management.md#chaterror-结构化错误)。

## 拒绝的方案

不引入第二套专用异常标记：现有异常链与词法已覆盖目标场景，增加标记会扩张跨模块契约。
不把 MaaS 403 直接归为 image_url_unsafe，保持既有分类范围。

## 验证

`test_multimodal_image_rail_image_unsafe.py`、`test_multimodal_image_rail_request_too_large.py`
覆盖图片退化及框架 code 保留；`test_context_overflow_recovery_rail.py` 检查 guard 事件。
相关 PR 回归为 572 passed / 1 failed（会话清理依赖缺失），重试 rail 34 passed；
环境与基线对照范围详见 [server B_21](../../../../server/docs/bugfix/B_21_chat-error-structured-codes.md#验证)。

## 已知遗留

新增业务码的 RelayClaw 逐码映射待消费方核对；不以生产者补码作为下游已经适配的证据。
