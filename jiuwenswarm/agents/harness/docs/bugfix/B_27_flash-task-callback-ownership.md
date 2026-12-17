# B_27 Flash 原生交互中已提交的任务未进入回合汇总

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_27 / flash-task-callback-ownership |
| 关联模块 | FlashTodoRail、FlashTaskPlan、JiuwenSwarmFlashAdapter |
| 归档日期 | 2026-12-16 |
| 关联 spec | [[S_05]] N22、N23 与 [[S_20]] N8 |

## 复现场景

用真实 Flash 规划和流事件 Rail 运行 Core 的 attach_output 和 send_input。模型创建两个任务后直接回复。文件已写入版本 1，工具返回 committed，原实现仍把两个任务都遗漏在回合汇总之外。单独调用 core.stream 未复现。

## 根因与修复

外层 before_invoke 设置的 ContextVar 在原生交互的控制器任务中为空。旧校验把内层合法回执当作过期回执。现在优先检查已继承的调用上下文，缺失时只允许前置回调核对会话与请求后绑定本轮标记。后置回调检查原标记，不能在下一轮认领旧回执。步骤自动切换与拒答取消在等待修改结果前保存计划引用。

## 回归

`test_turn_finalizer_stub_matrix.py` 通过原生交互和 Flash 终态出口对照文件、任务事件与只读结果。`test_flash_stream_event_rail.py` 还覆盖同一会话换轮后的迟到回调、无继承上下文的合法回调、持久提醒和失败终态。使用脚本模型及本地临时文件，不依赖在线推理。
