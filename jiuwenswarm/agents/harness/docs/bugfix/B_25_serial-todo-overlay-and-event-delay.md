# B_25 legacy 串行遮罩与任务事件延迟导致已完成 todo 不即时显示

## 元信息
| 项 | 值 |
|---|---|
| 日期 | 2026-12-16 |
| 严重程度 | 中高：用户可见任务步骤完成不显示或延迟显示 |
| 范围 | `agents/harness/common/rails/task_execution_rail.py`、`agents/harness/common/rails/stream_event_rail.py`、`common/todo_snapshot.py`、相关单测与 spec |
| 测试基线 | 2026-12-16：定向 5 个测试文件 `69 passed in 8.38s` |
| 关联 spec | S_02_task-execution-rail.md、S_20_stream-event-emission-channel.md；common S_14 |

## 现象
步骤乱序完成（后项已 `completed`，前项仍 `in_progress`）时，前端任务列表不立即显示后项完成：
legacy 输出把后项状态改写为 `pending`，任务事件也延迟到前项完成才补发。消费方若隐藏
`pending` 行，用户看到的是后项一直未出现或状态回跳。

## 根因
1. `common/todo_snapshot.py` 的 `overlay_serial_todo_statuses` 将首个未完成行之后的
   `completed` / `in_progress` 统一改写为 `pending`；legacy 模式是默认模式，
   `project_todo_snapshot`、`todo.updated` 无快照回退和 `task.update` 均调用它。
2. `TaskExecutionRail._sync_todo_and_emit_transitions` 对后项使用
   `_has_earlier_incomplete` 判断，命中时把 start/complete 放入
   `_todo_start_deferred` / `_todo_complete_deferred`，只在后续同步尾部 flush。
   于是磁盘真实完成已发生，事件却延迟，且 `task.update` 还被遮罩成 `pending`。
3. flash 的 `task.update` 走真实状态，而 `todo.updated` 受遮罩，两个通道对同一次完成
   给出相反状态，表现为完成后闪回 `pending`，前缀完成后再变回 `completed`。

## 决策
- 删除 legacy 串行状态遮罩：所有快照与事件直接输出真实 status。
- 删除任务事件串行 defer / rebuild / flush：乱序完成立即补发 `task.start` +
  `task.complete`，随后 `task.update` 输出真实全量清单。
- 保留 `todo_create` 的 `defer_start_on_create`（提示流不误开任务段）与
  `auto_advance` 的 `_has_earlier_incomplete` 自动推进保护（不影响显式 todo 工具事件）。
- 同步修订 S_02 N3/N4 与检查单、S_20 P5、common S_14 N2 与 F_01 说明。

## 拒绝的方案
- 仅让消费方不再隐藏 `pending`：只掩盖表现，事件仍延迟、两通道仍可能矛盾，且无法覆盖
  其它按状态展示的接入方。
- 仅把所有接入方切到 versioned 模式：legacy 是默认兼容协议，仍有消费者；且不解决
  任务事件 deferred 的延迟和跨请求重建复杂度。
- 保留遮罩、仅缩短补发延迟：仍未让已完成步骤即时可见，乱序结束前依旧显示成 `pending`。

## 验证
- `tests/unit_tests/agentserver/rails/test_task_execution_parallel_todo_start.py`：
  `test_later_complete_emits_immediately_without_deferral` 断言后项立即发出
  `task.start` + `task.complete`，`task.update` 保留 `in_progress` / `completed`；
  前项后续完成只补发前项 `task.complete` + `task.update`。
- `tests/unit_tests/agentserver/rails/test_todo_updated_stale_filter.py`：
  `test_emit_todo_updated_preserves_later_completed` 与参数化 legacy 用例断言
  `todo.updated` 保留真实状态。
- `tests/unit_tests/server/test_todo_snapshot.py`：
  历史恢复与 `project_todo_snapshot` 在 legacy/versioned 均输出真实状态。
- `tests/unit_tests/agentserver/rails/test_task_execution_snapshot_output.py`：
  `task.update` 与外部完成事件在 legacy/versioned 均输出真实状态。
- 定向 5 个测试文件运行结果：`69 passed in 8.38s`（2026-12-16，隔离 venv，`pytest -o addopts=""`）。

## 已知遗留
- 本次为静态契约与单测验证，未做现场流量抓包复现。
- `auto_advance` 与 `TurnFinalizerRail` 的跨通道同步仍沿用既有事件面，不在本次变更范围。
