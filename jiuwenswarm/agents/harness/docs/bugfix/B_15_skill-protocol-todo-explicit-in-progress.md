# 技能执行规范 todo 打卡纪律收紧

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 日期 | 2026-12-02 |
| 关联 | 提示词域未归档；锚点同步见 [B_09](B_09_flash-prompt-conflict-disambiguation.md) |

## 现象

OfficeAce flash 模式长流程 PPT 任务（pptx-craft）前端两类症状：

1. **任务卡假死**：todo 列表首项 in_progress 长时间不动，最后瞬间全绿。实证两形态：
   - `officeclaw_8c81ae0aef7d5bfbb08823d1`：全程仅 create + 终点一次批量全 completed，456s 零中间状态事件；
   - `officeclaw_e9e3c7b173e284d1c54d74bb`：中途 modify 批量标 completed 但不带下一项 in_progress，5m40s 无任何 in_progress 项的空窗。
2. **步骤声明逐轮刷屏**：44 轮任务产出 19 条 `[当前步骤: …]` 文本全部落入会话主气泡（前端按 todo 状态窗口归属文本，空窗内无归属锚点）。

## 根因

底座 `skill_execution_rules` 规则 2 的两条软约束互相留洞：

- 「更新时搭便车」句称系统会在工作工具被调用时自动推进 pending→in_progress，模型据此从不显式置 in_progress——阶段切换批量 completed 后，下一项长期停留 pending；
- 「批量更新」句允许连续推进多任务后一次 `todo_modify` 统一更新，极端形态即 8c81 的两次调用。

## 修复口径

- 规则 2·搭便车句改写（中英双语同步）：开始执行某项任务的当轮，必须随该轮工作工具在 `todo_modify` 中把该项**显式置为 in_progress**——不得依赖系统自动推进，也不得让它停留在 pending。
- 规则 2·批量句收紧（中英双语同步）：批量更新仅限补标已完成项 completed；若同轮已开始执行下一项任务，必须在同一次 `todo_modify` 里把该项置为 in_progress——禁止出现没有任何 in_progress 项的空窗。
- flash 消歧锚点同步：`_BATCH_UPDATE_LINE` 更新为收紧后句子，`_fix_todo_status_discipline` 仍**整体删除**该句（flash 侧无批量句、最严形态，沿 B_09 决策）；显式 in_progress 纪律句不经消歧、原样保留。

## 验证

- 单测：`test_flash_skill_protocol_rail.py` 新增底座纪律断言与 flash 删除收紧批量句断言（`test_base_protocol_requires_explicit_in_progress` / `test_fix_discipline_removes_restricted_batch_line`）。
- 端到端（2026-12-02 本机同 query 对照）：改前 19 条步骤声明 + 5m40s 空窗；改后 5 条声明（恰为阶段级）+ todo modify 均带下一项 in_progress + 空窗消除，任务卡随阶段实时推进。
