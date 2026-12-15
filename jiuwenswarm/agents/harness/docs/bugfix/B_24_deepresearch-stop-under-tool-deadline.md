# B_24 工具期限内的 DeepResearch 用户停止

Flash 研究把用户停止转为可续跑的 `stopped`。任务取消计数未消退时，外层调用会再次抛出取消，跳过停止提示和上下文释放，后续测试可能在其他 Context 重置 token 时出错。

初版在守卫内对单次取消调用 `task.uncancel()`。检视复验：`Task.cancelling()` 是 `turn_finalizer_rail._turn_cancelled()` 与 `acp_output_tools` 的唯一取消信号，守卫也无法区分用户停止与会话级取消/断连，归零会让回合收尾误判「未取消」并吞掉断连取消。改为任务级转译标记：守卫转译单次新到取消时经 `mark_cancel_translated_to_result` 记录取消级别，AM 期限入口对恰好该级别的取消豁免重抛，停止指引仍送达模型；取消计数原样保留，重复取消（更高级别）与工具期限语义不变。已有取消、重复取消和工具期限语义保持，见 [[S_06]]。

回归覆盖 `test_research_stop_under_am_deadline` 与
`test_flash_deepresearch_adaptation.py::test_stop_cancels_active_research_without_restart`，
再连跑 `test_flash_edit_tool.py` 检查跨用例泄漏。
