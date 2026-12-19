# Flash 混合执行时同时展示外层待办与 Turbo 内部阶段

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_27 / flash-turbo-outer-todo |
| 归档日期 | 2026-12-17 |
| 关联模块 | `flash/rails/flash_todo_rail.py` |
| 关联 spec | [[S_05]] N23 |

## 复现与根因

标准流程制作 PPT，仅大纲调用 Turbo。外层准备任务仍在执行时，Turbo 入口记录
`rebound=None outer_task_id=None`，随后转发了五个内部节点。FlashTodoRail
已维护待办列表，但没有向 StreamEventRail 提供外层活动状态。

## 修复与验证

`FlashTodoRail.before_tool_call` 仅在调用 Turbo 时按原有规则加载待办并导出
`bool(self._unfinished_todos)`。判断之后新建的待办不改变本次调用的转发策略。

本地 Python 3.13 下，`test_flash_todo_task_segments.py` 新增六例修复前均因缺少
状态键失败，修复后通过。使用模拟会话依次执行 FlashTodoRail 和 StreamEventRail
的真实回调，Turbo 在无待办、创建进行中待办、完成待办后依次读取到
`False`、`True`、`False`。未运行 OfficeAce 客户端端到端验收。
