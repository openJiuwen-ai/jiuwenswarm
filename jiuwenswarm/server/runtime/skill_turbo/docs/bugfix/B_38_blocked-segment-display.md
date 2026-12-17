# 单段阻塞时向模型展示修正建议

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_38 |
| 日期 | 2026-12-17 |
| 关联规约 | [模型披露与交付关联](../specs/S_12_model-disclosure-and-delivery.md) |

## 复现与根因

标准准备后仅加速大纲。准备文件带有未声明字段时，单段返回 blocked，
具体原因位于 next_steps。此前仅失败批次生成错误展示，单段经工具归一化后
只显示 tool failed without details，模型无法获知如何修改文件。

## 修复与验证

在未完成任务提前返回前，单段 blocked 且 success=false 时将已有 error 或
next_steps 与阶段和接续信息写入 display。保留已有专属展示，不展开 facts，
不改台账、批次逻辑或重试策略。
test_segment_tool_boundary.py 通过归一化和模型渲染检查修正提示及专属展示。
