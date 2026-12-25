# B_17 legacy todo 快照把乱序已完成项改写为 pending

## 元信息
| 项 | 值 |
|---|---|
| 日期 | 2026-12-16 |
| 严重程度 | 中高：默认兼容输出与磁盘真实状态不一致 |
| 范围 | `jiuwenswarm/common/todo_snapshot.py`、`jiuwenswarm/common/docs/specs/S_14_session-lifecycle-and-upgrade.md`、`jiuwenswarm/common/docs/features/F_01_flash-todo-output.md` |
| 测试基线 | 2026-12-16：定向 5 个测试文件 `69 passed in 8.38s` |
| 关联 spec | common S_14 N2 |

## 现象
默认 legacy 模式下，todo 列表中前项仍 `in_progress`、后项已 `completed` 时，
前端恢复快照、`project_todo_snapshot` 与相关实时输出把后项状态变为 `pending`。

## 根因
`overlay_serial_todo_statuses` 在首个未完成项之后，把 `completed` 或 `in_progress`
行改写为 `pending`，由 `project_todo_snapshot` 与 harness 事件出口共同调用。
这是以牺牲真实状态换取列表视觉顺序的设计，导致按状态展示的接入方隐藏或误展示已完成项。

## 决策
删除 `overlay_serial_todo_statuses` 及其调用，`todo_snapshot.py` 只做代际过滤、
取消项剔除和字段格式化，直接保留 `pending` / `in_progress` / `completed` 真实状态。
同步修订 S_14 N2 与 F_01 说明，并交由 harness B_25 记录跨模块缺陷与任务事件即时发射修复。

## 拒绝的方案
- 保留函数并加开关：默认路径仍可能输出假状态，消费方和排查成本继续存在。
- 仅在 versioned 模式保留真实状态：默认 legacy 接入方仍会看到错误状态。

## 验证
- `tests/unit_tests/server/test_todo_snapshot.py`：恢复快照与投影在 legacy 下保留
  `completed` / `in_progress`，不再变为 `pending`。
- `tests/unit_tests/agentserver/rails/test_task_execution_snapshot_output.py` 与
  `test_todo_updated_stale_filter.py`：跨模块输出同步保持真实状态。

## 已知遗留
无。
