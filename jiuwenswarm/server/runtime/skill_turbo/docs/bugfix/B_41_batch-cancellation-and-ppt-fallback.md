# PPT 批次取消后重入与兜底工具同步

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_41 |
| 日期 | 2026-12-22 |
| 关联规约 | S_07、S_11、S_13 |

用户在 PPT 生成阶段主动停止后再次调用原批次。原实现只清理 HITL 状态，
没有记录被取消阶段。已完成段对所有可选字段要求 verified，导致合法的前序结果也会被阻塞。
节点异常进入通用子代理时，初始化工具快照无法反映请求期间加载的 PPT 工具。

沿用任务台账记录取消位置，校验原任务和阶段输入，复用通过验收的完成段。
Relay 仅续写与实际文稿及写入记录一致的未完成页面。发送中的取消需要核实交付。
PPT 子代理按原请求挂载父代理可见工具并随延迟加载刷新，保留权限检查。

回归覆盖 test_batch_execution、test_request_scoped_office_claw_tools_rail、
test_spawn_fallback_suspend_and_interrupt 和 Relay 的 test_document_lifecycle。
原现场走完整流程，批次恢复行为通过模拟中断验证。
