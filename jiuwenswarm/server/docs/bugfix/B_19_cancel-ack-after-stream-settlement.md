# 中断回执的发送顺序

普通 cancel / supplement 先获取适配器结果，再最多等 5 秒确认选中的流退出。
这段等待仅限流收尾，不包含适配器耗时。未退出时将原本成功的回执改为
CANCEL_CLEANUP_PENDING，明确拒绝则保留原错误。业务失败在分发出口映射为
wire ok=False，内部团队响应不变。pause / resume 不取消流。

断连沿用原顺序，在请求内等待目标流退出，再清理会话运行态并回执。
不登记会话级拦截状态，不自动补发取消。chat.send、chat.resume 继续走原有路由。
停止未确认不代表旧任务已退出，后续请求仍可能与它重叠。
回归见 tests/unit_tests/agentserver/test_chat_cancel_settlement.py。
