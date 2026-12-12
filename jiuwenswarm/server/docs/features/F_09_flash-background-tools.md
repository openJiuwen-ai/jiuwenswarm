# Flash 后台工具与 OfficeAce 会话通知

| 项 | 值 |
| --- | --- |
| 实施日期 | 2026-12-08 |
| 渠道与执行后端 | OfficeClaw 的 Flash 长会话，LOCAL Bash |
| 关联规约 | [请求流水线与分发](../specs/S_02_request-pipeline-dispatch.md) |

Core 管理 Shell 进程、启动回执、取消和模型上下文。工具在用户轮 A 中成功交接后，Flash 可以结束 A。若后续用户轮 B 完成一批前台工具，Core 可在这批工具结果之后投递通知，并保留来源 A。其余已就绪通知由独立系统轮 C 消费。

Flash 在实际会话子适配器上保存宿主。SDK 支持按请求限定后台执行资格时，OfficeClaw 的 WebSocket 握手声明 `flash_background_tools: 1`，Relay 在普通 Flash 请求中提供会话绑定标识。Core 就绪时，Flash 分配 C，沿绑定的连接发 `background_turn.ready`。Relay 先检查真人输入及待答卡、预留 C 的线程槽位和接收队列，再要求 Flash 接流。Flash 复查本地读端与交互状态，使用 `attach_output(background_request_id=C)` 接读端。审批或提问沿正常应答路径续跑，历史保留逻辑 C 和实际应答请求的身份。

运行列表只含当前会话所在宿主的运行项。单项取消、前台 Stop、会话终止各有独立作用范围。待发通知和等待确认的系统轮会阻止会话及外层租户池的空闲回收。会话删除或服务退出清理本代句柄。输出引用在会话专属目录下解析，随后交给普通 `read_file` 执行。

C 已接流后由 Flash 收到轮末，即使接收连接断开也继续记录。再次接流时按原 C 核对历史。如本进程仍持有已提交的通知和结束记录，可按稳定标识补写并复核。Relay 按同一任务批次或 C 幂等落库，再向 Flash 确认。A/B 已提交且还未收到产品确认的通知摘要随下一次会话快照补取。进程重启后的后台执行恢复不在本期支持范围。


同一 Flash 存活时，新 Relay 进程以服务端保存的原绑定查询快照。Flash 在快照中区分已提供、执行中、待答及已完成的系统轮。重新接流会恢复原卡或重放已提交的终态和文件。Core 会话调度器沿用开发前的桌面入口，Flash 的 `enable_task_loop=False` 配置继续生效。[修复与复验](../bugfix/B_14_flash-background-turn-recovery.md)
