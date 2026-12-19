# Flash 主任务事件与只读终态

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-18 |
| 范围 | Flash 主会话、服务端任务帧和历史投影 |
| 契约 | S_03 第 10 节、S_05 N23、S_20 N8、S_30 文件交付 |

同一回执经两套投影后，旧列表曾隐藏取消项和越序进度。主计划现在由 FlashTodoRail 接受回执，FlashTaskPlan 组帧，FlashStreamEventRail 在原槽位按序发布。适配器负责组合实例和只读终态。无需事件总线，公共流式类和 Deep、Code 装配不变。

文件与 Todo 各自判断。文件组件使用原有 `_flash_artifact_post_process_rail` 槽位。回合收尾继续维护产物登记和失败信息，Flash 禁止其读取或补写 Todo，终态通过适配器统一发布。合入 #12813 后由 FlashArtifactDeliveryRail 在原产物槽位处理文件，系统不再代发。适配器只接收同一请求的未交付清单和提示，依次发出 chat.final、可选 chat.system_notice、turn.complete。停用旧补发字段。用户原话和拒答收口的协作边界见 [[B_31]]。

待办和交付同时暂存正文时，由公共协调器提交一次决定。待办先触发时，交付守卫保留下轮判断机会。系统通知通过 notice_type=undelivered_artifacts 标识，消费端保留文件清单分行和完整长度。

回归入口为 tests/unit_tests/agentserver/test_flash_stream_event_rail.py。覆盖真实 Core 流与文件提交、隔离并发回执、失败前缀、停止、恢复、文件收尾替身和主会话装配。没有使用在线模型或用户真实文件。

首轮检视补充了原生交互与普通流调用的差异验证，见 [B_28](../bugfix/B_28_flash-task-callback-ownership.md)。步骤声明保留提醒所占序号，任务事件只给执行项编号。主流执行错误沿用公共终态定义，历史快照发送失败按实际行数记录。

OfficeClaw 灰度先部署配套 Relay 消费端，再开启九问版本化任务事件。核对取消状态、cancelled_tasks、activeForm、版本防回退及空表恢复后放量。
