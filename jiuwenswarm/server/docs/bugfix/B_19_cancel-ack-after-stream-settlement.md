# 中断回执早于流任务清理结束

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-14 |
| 范围 | handlers/chat.py、handlers/_default.py |
| 类型 | 缺陷修复 |

原普通取消可以先发送成功回执，再无界 gather 选中的流任务。Relay 收到回执
或等待 15 秒后会放行新 send，Server 不能据此前台等待结束推断旧流已退出。

取消处理保留选中的 Task，延后发送回执，在原 adapter 中断返回后对流收尾有界
观察 5 秒。pending 返回原协议的 interrupt_result，success=False、ok=False，
code=CANCEL_CLEANUP_PENDING，保持 has_active_task=True。不强杀共享 sidecar，
不因本次观察超时再取消正在收尾的 Task。断连流未退出时先报未确认，
后台等待所有目标退出后再清理一次，已有新流接管时跳过过期清理。

新的流派发在初始化前检查同 session 是否还有正在取消的已登记 Task，有则
经既有 send_error 返回失败。正常并发、pause/resume 和定向部分取消语义保留。
业务拒绝取消也将 wire ok 置 False，兼容只检查顶层 ok 的旧 Relay。

5 秒只覆盖 adapter 中断之后的流等待，不是整个取消的硬上限。较慢正常收尾
现在可能返回未确认；旧流真正退出后新请求可继续。本次不修改 Relay、不新增
必填字段或要求 Core 新接口。未知远端/线程执行仍需单独核对。

测试先验证提前 ACK、pending 超时、清理期间误入新流和业务拒绝，再实现修复。
回归同时保留旧目标取消、部分取消、过期取消和 client_disconnect 用例。

断连延迟清理期间和已登记流取消期间，流式及非流式 chat.send、chat.resume 均拒绝复用，放行无状态查询，
记录会话及等待时间。未确认回执保留 original_code、original_message（如有）。
非流式请求本身不登记为流。未退出的任务不会因再次取消被强行打断，也不按时间放行。

团队内部中断响应的 ok 表示请求已处理，停止结果由 payload.success 表达。
仅在 chat.interrupt 分发出口将 cancel / supplement 的业务拒绝映射为 wire ok=False，
包括目标过期的提前返回分支。pause / resume 保留原响应语义。
