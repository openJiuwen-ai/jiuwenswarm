# Flash 后台汇报的绑定、续答与终态恢复

2026-12-09 · [请求分派规约](../specs/S_02_request-pipeline-dispatch.md) · [功能设计](../features/F_09_flash-background-tools.md)

一个已协商的 Flash 会话接到新请求时，旧 SDK 回调可能仍指向前一连接。用户已回答系统轮的提问后关闭回答流，原实现还可能重放已答卡。子流错误及单纯 EOF 也曾被当作父轮已经结束。

宿主按请求授予后台资格，继续托管先前已交接的任务。作答使用原卡及稳定轮 ID，已接受的回答由宿主独立收流，已作答状态和待答状态各自恢复。子流事件只影响本子流。受到中断的根流保留每轮证据，收到明确根终态并完成持久核对后才接受 ACK。[历史确认细节](../../runtime/session/docs/bugfix/B_02_background-history-confirmation.md)

专项覆盖旧 SDK 降级、子流错误后根轮成功以及通知后缺少根终态。在 Linux 跨进程联调中，保留同一 Flash 替换 Relay，能使用重启前的原卡 ID 作答，并只产生一条产品回复。
