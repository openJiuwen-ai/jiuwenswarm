# Flash 主任务事件与交付守卫

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-18 |
| 范围 | Flash 主会话、服务端任务帧和历史投影 |
| 契约 | S_03 第 10 节、S_05 N23、S_20 N8、S_30 文件交付 |

同一回执经两套投影后，旧列表曾隐藏取消项和越序进度。主计划现在由 FlashTodoRail 接受回执，FlashTaskPlan 组帧，FlashStreamEventRail 在原槽位按序发布。适配器负责组合实例。实时和历史均使用 task.update，保留取消项与版本信息。任务段归属沿用 task.start 和 task.complete。Deep、Code 继续使用原有装配。

FlashTurnGuardRail 在原产物槽位登记产物，并与 FlashTodoRail 共用正文缓冲。先处理待办续接，再对漏发的最终文件执行一次受权限控制的 send_file_to_user。回执确认后正常回答，未确认的文件在回答中说明。主流沿用 chat.final 和原有传输结束标志，不再追加文件通知或 turn.complete。

回归入口为 tests/unit_tests/agentserver/test_flash_stream_event_rail.py。覆盖真实 Core 流与文件提交、隔离并发回执、失败前缀、停止、恢复、文件收尾替身和主会话装配。没有使用在线模型或用户真实文件。

个人提醒不参与 Flash 工具读写、展示或任务编号。历史文件中的个人记录原样保留。工作区外路径、路由变化、内容改写、明确要求本地保存和已尝试但未获回执的文件不自动重发。

OfficeClaw 灰度先部署配套 Relay 消费端，再开启九问版本化任务事件。核对取消状态、cancelled_tasks、activeForm、版本防回退及空表恢复后放量。
