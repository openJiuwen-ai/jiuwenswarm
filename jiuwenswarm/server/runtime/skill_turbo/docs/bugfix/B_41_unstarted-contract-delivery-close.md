# 静态拒绝留下的空契约阻断待办收口

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_41 |
| 日期 | 2026-12-23 |
| 关联规约 | [任务执行契约](../specs/S_14_task-execution-contract.md) |

## 现象与根因

Flash 会话中的 PPT 生成任务，加速调用因参数校验失败返回 invalid_args/schema_invalid，
外层随后改走标准流程并成功发送全部文件。此后每次把待办标记为完成都被 TASK_INCOMPLETE 拒绝，
收口提醒触发的重试同样被拒绝，最终答复带着“仍未完成的待办”后缀，待办停在 in_progress。

prepare_contract 在批次参数校验之前把契约写入隔离台账。校验失败直接返回，契约没有回滚，
阶段记录为空。完成判定只认 Turbo 阶段成功记录，标准流程的成功不写入记录，
这份契约因此永久不完成，并持续否决待办收口。

## 修复口径

task_progress 对需要交付、含 Turbo 阶段且没有任何 Turbo 阶段成功记录的契约，
在已有覆盖全部扩展名的真实发送回执后判定为完成。发送回执仍按原有规则校验会话、任务归属和文件版本。

有过 Turbo 阶段成功记录的契约判定不变，仍须满足 Turbo 阶段记录。
仅本地保存的契约没有发送回执，继续按阶段记录判定，不在本次修复范围。

未采用回滚失败契约的方案：它需要逐个接入全部静态拒绝出口，且不会处理台账中已存在的空契约。

## 残留场景与跟踪计划

delivery_required=false 的契约（纯文本结果或仅中间产物）在加速调用被静态拒绝后，同样留下没有任何阶段记录的空契约。
这类契约没有发送回执，不满足上述放行条件，对应根任务的待办收口会持续被 TASK_INCOMPLETE 拒绝，
实际结果不受影响，但待办停在 in_progress，最终答复带“仍未完成的待办”后缀。影响限于当前会话的该项待办。

本次不修复：宿主没有任何可验证的凭据能区分“标准流程已按原目标完成”和“只完成了一部分”，
放宽后会放行尚未完成的任务。按 issue #8698 跟踪，处理方向二选一：
在静态拒绝出口作废刚写入的契约（需覆盖 prepare_contract 之后的全部拒绝出口），
或由标准流程结束时写入可验证的结束记录后再放宽判定。

## 修复与验证

新增回归 test_static_rejection_does_not_block_todo_after_real_delivery：加速调用被静态拒绝后，
真实发送前待办收口仍被拒绝且待办文件不变；经 send_file 完成真实发送后，待办收口放行并保存。

完成判定被多个入口共用，按 S_14 修改检查单补充以下用例：

- test_empty_contract_delivery_releases_every_completion_entry：普通 todo_modify、Flash todo、skill_complete
  三个入口对空契约的口径一致，真实发送前均被拒绝，发送后均放行。
- test_partial_turbo_success_still_blocks_root_after_real_delivery：仅部分 Turbo 阶段成功时，
  真实发送后根任务收口仍被拒绝，不按空契约放行；阶段 todo 只检查该阶段自己的成功记录。
- test_empty_local_only_contract_still_blocks_completion：delivery_required=false 的空契约保持阻断，对应上述残留场景。

恢复修复前的 execution_contract.py 对照：真实发送后收口仍被 182503 TASK_INCOMPLETE 拒绝，1 failed、1 passed；
恢复修复后 2 passed。补充用例后，新增的 4 个测试共 7 例通过；
test_execution_contract_requests.py 与 test_execution_contract.py 两个文件合计 72 passed。
skill_turbo 模块全量 1212 passed、8 failed。8 项失败位于 test_description_refresh.py 与 test_accelerator_catalog.py，
断言的是技能目录扫描结果，在未包含本修复的基线上复跑为相同的 8 项失败。
未做真实模型与真实客户端的端到端验证。
