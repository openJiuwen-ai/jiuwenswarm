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

直接调用批次接口只传 task 时，批次签名使用 task，阶段指纹却使用空串，导致恢复时报 interrupted_stage_changed。
批次在准备执行契约后将缺失的 query 补为 task，签名和阶段共用该值，显式恢复仍沿用原始 query。
交付回归使用模拟发送工具验证取消、重试、相同文件防重发及文件内容变化后重新执行。

回归覆盖 test_batch_execution、test_request_scoped_office_claw_tools_rail、
test_spawn_fallback_suspend_and_interrupt 和 Relay 的 test_document_lifecycle。
原现场走完整流程，批次恢复行为通过模拟中断验证。
