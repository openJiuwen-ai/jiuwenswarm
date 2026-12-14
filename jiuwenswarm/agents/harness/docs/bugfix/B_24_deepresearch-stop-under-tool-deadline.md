# B_24 工具期限内的 DeepResearch 用户停止

Flash 研究把用户停止转为可续跑的 `stopped`。任务取消计数未消退时，外层调用会再次抛出取消，跳过停止提示和上下文释放，后续测试可能在其他 Context 重置 token 时出错。

保存状态后只确认守卫内新增的单次取消。已有取消、重复取消和工具期限语义保持，见 [[S_06]]。
回归覆盖 `test_research_stop_under_am_deadline` 及 `test_stop_cancels_active_research_without_restart`，再连跑 `test_flash_edit_tool.py` 检查跨用例泄漏。
