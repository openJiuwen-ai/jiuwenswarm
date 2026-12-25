# Full 成功回执误报批次阶段

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_35 |
| 日期 | 2026-12-15 |
| 关联规约 | [模型披露与交付关联](../specs/S_12_model-disclosure-and-delivery.md) |

## 现象与原因

PPT 整流程执行 P0 至 P5 后，助手按四个业务阶段解释执行过程。
工具将供 finish_call 记账的契约阶段列表直接作为 results 返回给模型。

## 修复与验证

执行器记录直属子节点的名称与执行状态。工具完成记账后以 steps 返回实际执行摘要。
test_plan_finished_honesty.py 核对契约进度与模型回执，pptx-craft 的
test_full_stage_behavior.py 对照整流程、自动批次和逐段入口。
