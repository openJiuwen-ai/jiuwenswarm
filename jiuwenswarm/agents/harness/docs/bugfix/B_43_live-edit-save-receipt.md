# 标准编辑保存回执未进入执行契约

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_43 |
| 日期 | 2026-12-30 |
| 关联规约 | [S_21](../specs/S_21_pause-checkpoints-and-context-repair.md) |

标准编辑接管文稿后，保存工具已返回交付副本信息，但 after_tool_call 在消费回执前就复位
执行上下文，后续工具只能看到尚未完成的加速阶段。现在由普通和 Flash 共用的工具回调在
复位前传递未跳过的成功保存结果，并在 finally 复位。原任务和版本判定由
[执行契约](../../../server/runtime/skill_turbo/docs/specs/S_14_task-execution-contract.md) 负责。
test_live_edit_handoff_closes_only_after_matching_save_and_send 覆盖跨工具恢复和上下文复位。

## 归一与记账失败回归（2026-12-31）

原始 ToolOutput 和 JSON 文本不能直接通过流式帧的结构化提取函数，且归一后业务 status
可能改为 biz_status。保存回执单独读取原始 JSON 或 ToolOutput 的 data，避免影响其它工具的
raw_output。台账忙、结构异常时记录告警，保留工具结果和在途调用清理；取消、审批中断继续传播。
test_stream_event_rail_tool_result.py 的 standard_save 用例覆盖归一开关、失败结果和上述异常路径。
