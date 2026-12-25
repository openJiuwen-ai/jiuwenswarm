# 非流式执行复用执行器时残留上一轮节点记录

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_37 |
| 日期 | 2026-12-15 |
| 关联规约 | [模型披露与交付关联](../specs/S_12_model-disclosure-and-delivery.md) |

## 现象与原因

同一执行器连续调用两次 `execute_plan`，分别执行 `draft` 和 `publish`。
两轮的直属子节点回调都向 `full_steps` 追加记录，但只有流式入口在执行前清空列表，
导致第二轮结束后仍能读到 `draft`。

## 修复与验证

`execute_plan` 在每轮开始时清空 `full_steps`。
`test_non_streaming_full_steps_only_include_current_execution` 复用同一执行器，
逐轮检查列表只包含本轮的节点名称和状态。
