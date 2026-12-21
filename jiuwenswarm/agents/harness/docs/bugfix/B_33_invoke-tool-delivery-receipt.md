# invoke_tool 包装发送后交付守卫未记账回执

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_33 / invoke-tool-delivery-receipt |
| 归档日期 | 2026-12-21 |
| 关联 | [[S_30]]、[[S_04]]、`jiuwenswarm/agents/harness/common/tool_management/docs/bugfix/B_01_resident-invoke-tool-rewrite.md` |
| 影响范围 | Flash 与 Deep 共用的交付守卫；工具展示名；code 模式确认与 plan 闸门 |

## 复现

模型通过 `invoke_tool` 调用 `send_file_to_user`。即便内层发送已经执行，守卫 `after_tool_call` 只在外层工具名等于 `send_file_to_user` 时记账。回执缺失时，已送达文件仍可能被当成未交付。界面失败行若只显示 `invoke_tool`，用户也看不出真正失败的是发送。

生产当次内层发送根本没有执行，根因在 tool_management `B_01_resident-invoke-tool-rewrite.md`。本记录覆盖发送一旦经包装执行后，守卫与展示仍按外层工具名处理的缺口。

## 修复

`unwrap_delivery_send` 在外层为 `invoke_tool` 且内层为 `send_file_to_user` 时还原发送入参，守卫据此记录尝试与回执。系统仍不代发。

`build_tool_display_name` 与前端 `describeToolCall` 在缺少后端展示名时，用内层工具名和参数组可读名。

常驻工具改为可经 `invoke_tool` 执行后，`CodeAgentModeRail`、`CodeConfirmInterruptRail`、`PlanApprovalInterruptRail` 在判定前解包内层工具，避免 `switch_mode` / `exit_plan_mode` 绕过确认与 plan 审批。

## 回归

`test_invoke_tool_wrapped_send_records_receipt` 用模拟会话台账证明包装发送会写入 attempted 与 receipts。

`test_tool_display_invoke_unwrap.py` 证明展示名落到“发送文件 report.csv”。

code 模式包装 `switch_mode` 的拦截见 `test_code_agent_mode_rail.py` 与 `test_code_confirm_interrupt_rail.py`。

本地 2026-12-21：相关 progressive、交付守卫、展示名与 code 模式用例通过。未做浏览器实机点击；前端仅改了无 `display_name` 时的兜底展示。未在生产复跑发送通道。

## 遗留

生产事故当时进程未挂载交付守卫，即使回执解包生效，也要先保证发送调用真正执行（tool_management B_01）。
