# Flash 主任务事件与只读终态

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-16 |
| 范围 | Flash 主会话、服务端任务帧和历史投影 |
| 契约 | S_03 第 10 节、S_05 N23、S_20 N8、S_30 文件过渡路径 |

同一回执经两套投影后，旧列表曾隐藏取消项和越序进度。主计划现在由 FlashTodoRail 接受回执，FlashTaskPlan 组帧，FlashStreamEventRail 在原槽位按序发布。适配器负责组合实例和只读终态。无需事件总线，公共流式类和 Deep、Code 装配不变。

收尾过渡保留现有文件核对和补发。文件同事接入专用交付 Rail 后，撤下旧实例，保持一次提醒、一次通知和只读终态。查询返回的数据形状由 flash_close_gate.py 的 DeliveryReview 约定。实际交付实现和云端字段兼容仍需联调。

回归入口为 tests/unit_tests/agentserver/test_flash_stream_event_rail.py。覆盖真实 Core 流与文件提交、隔离并发回执、失败前缀、停止、恢复、文件收尾替身和主会话装配。没有使用在线模型或用户真实文件。

首轮检视补充了原生交互与普通流调用的差异验证，见 [B_27](../bugfix/B_27_flash-task-callback-ownership.md)。步骤声明保留提醒所占序号，任务事件只给执行项编号。主流执行错误沿用公共终态定义，历史快照发送失败按实际行数记录。

OfficeClaw 灰度先部署配套 Relay 消费端，再开启九问版本化任务事件。核对取消状态、cancelled_tasks、activeForm、版本防回退及空表恢复后放量。
