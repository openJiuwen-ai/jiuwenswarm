# Flash todo 任务段事件 实施与决策归档

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-05 |
| 范围 | `flash/rails/flash_todo_rail.py`、`tests/unit_tests/agentserver/test_flash_todo_task_segments.py`（新）、`tests/unit_tests/agentserver/test_flash_todo_close_nudge.py`（事件序列断言） |
| 关联 spec | S_05_profile-todo-variants.md（N23） |
| 关联设计叙事 | 无 |
| 测试基线 | flash todo / 技能域回归集 348 passed（见「实际执行与证据」） |

## 关联依据

- spec：S_05 N23（状态→事件映射、先关后开顺序、start 的懒启动时机、按请求重置、失败分支）。
- 实际实施范围：`FlashTodoRail` 发 `task.start` / `task.complete` / `task.update`。未落地：TaskPlan 同步与推进提醒（保持有意不启用）、rail 自动改 todo 状态、前端改动。

## 决策归属与关系

续写 S_05 N8 的边界：N8 原文「不做 TaskPlan 同步、不实现 after_task_iteration」继续有效；本特性补上的是任务段事件，属于新增决定 [F_04](F_04_flash-todo-step-declaration-guard.md)（步骤声明守卫）的配套——守卫保证亮着的任务正确，本特性让正文归进亮着的任务。

## 上下文与跨边界影响

- 已证实（relay-claw 代码）：正文归进任务卡需 `task.start` 打开任务栈，且 `task.update` 快照里有进行中项；快照里没有进行中项时前端会剥掉正文上的任务上下文（`RelayClawAgentService.ts` 的 `shouldStripResidualTaskContext`）。`todo.updated` 只作为任务列表快照的兜底，不参与正文归属。
- 已证实（jiuwenswarm 代码与提交记录）：flash 此前只在拒答路径发过 `task.complete`，正常转换不发任务段事件；引入统一工具的提交说明写的是「进度事件链保留」，S_05 记录的有意丢弃项是 TaskPlan 同步与推进提醒，不含任务段事件——正文落主气泡是副作用，不是对归属做过的取舍。
- 产生方：`FlashTodoRail.after_tool_call`（todo 工具成功后、首个非 todo 工作工具后）。载体：`session.write_stream(OutputSchema(type="task.*"))`，与拒答路径同一通道。消费者：relay-claw api 层（任务栈 + 快照判定）与 web 前端。todo.json 不被本特性修改。

## 实际实现与开发决策

1. **同时发 `task.update`，而不只是 start / complete**：只发 start / complete 时前端快照里没有进行中项，正文上下文会被剥掉，归属不成立。代价是每次 todo 调用多一份全量快照事件，与 `todo.updated` 内容重叠但用途不同。
2. **start 的懒启动与 deep 对齐**：create 轮自动置进行中的首项、续跑会话首份快照里已在进行中的项，都等到首个非 todo 工作工具调用后再发 start，避免「只建待办 + 回复用户」的正文被吞进任务段。
3. **首份快照不重放**：本 invoke 第一份快照没有“前一状态”，不对早已结束的项补发 complete，也不对已在进行中的项立即发 start（交给懒启动）。
4. **先关后开**：同一轮里先发已结束项的 complete，再发新进行中项的 start，最后发快照，前端任务栈才能正确换段。
5. **只发事件不改状态**：不触碰架构铁律 6（自动推进唯一写点在 `TaskExecutionRail`）；守卫 N22 只改提示词，两者互不影响。

## 与设计的偏差

无。按讨论确认的方案实施；实现中比原方案多加了 `task.update`（见决策 1），原因是核对前端代码后发现仅靠 start / complete 归属不成立。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-05 单元测试（create 懒启动 / modify 先关后开 / 待办直接完成 / 取消与删除收口 / 首份快照不重放 / 按请求重置 / 失败调用不发） | 本地工作区，Windows，`.venv` | `python -m pytest tests/unit_tests/agentserver/test_flash_todo_task_segments.py -o addopts="--asyncio-mode=auto" -q` | 8 passed | — |
| 2026-12-05 回归（flash todo close nudge / 步骤声明守卫 / 禁用工具 / 技能 rail / 离线快照 / 段顺序 / 适配器 rail / 技能协议抽取 / 权限动作与生命周期 / deep close nudge / 流式 todo 事件） | 同上 | 追加对应 13 个测试文件 | 348 passed | 既有用例的事件序列断言按新增的 `task.update` / `task.complete` 更新，语义断言不变 |
| 真机行为（步骤文本进任务卡、最终回复留在主气泡） | — | 重启服务后重跑 PPT 任务 | 未执行 | prompt 与 rail 均需重启生效 |

### 可见行为、副作用与证据有效范围

- 模型可见：无变化（本特性不涉及提示词）。
- 用户可见（预期，待真机确认）：进行中任务打开后，模型的步骤声明与过程文本显示在对应任务卡内；任务全部完成后最终回复回到主气泡。
- 副作用：每次成功的 todo create / modify 多发 1 份 `task.update`，每次转换多发 1 个 start 或 complete；日志新增 `[FlashTodoRail] task.start` / `task.complete` 两类 info。
- 以上为单测证据，覆盖事件映射与顺序；前端归属效果尚无运行证据。

## 验证结论

- 已证明范围：状态→事件映射、顺序、懒启动时机、按请求重置、失败与删除分支；既有收尾催办与拒答收口流程不受影响。
- 未覆盖或未通过的承诺：relay-claw 上正文是否按预期归进任务卡、最终回复是否留在主气泡。
- 可支持的交付判断：后端契约与 deep 一致、单测满足约定范围；归属效果待真机验证。

### 覆盖与资料同步

已盘点 `FlashTodoRail` 的全部钩子与拒答收口路径，已理解并检视本次改动，已验证范围见上表。已更新：S_05（N8 补充、N23 新增、边界 case 清单、修改检查单、修订日期）、模块 AGENTS.md（术语表与公开入口表）。

## 实施演进与修订（发生时填写）

### 2026-12-05 已收口的项不重复发 complete；真机首轮记录

- 原结论与适用范围：首版只对「被删除的进行中项」做收口去重，快照里仍存在的已结束项每次都会再发一次 complete。
- 新证据与原因：真机 session `officeclaw_9e8e08d06e458e04491eb34f` 中，`env` 在 14:50:47、14:51:07、14:59:13 三次收到 complete，后两次时长按首次 start 计算（621761ms）。前端对不在任务栈里的 complete 是空操作，不影响显示，但事件冗余且时长失真。
- 最终变化：`_close_task` 对已收口的项直接返回；已完成项被改回进行中时重新发 start 并重新计时。
- 旧结论的效力：其余映射与顺序不变。
- 影响与同步：S_05 N23「计数与失败」一句已更新。
- 验证：`test_flash_todo_task_segments.py` 新增 2 例（不重复 complete、重开任务段）；flash todo / 技能域回归集 359 passed。

真机首轮（同一 session）：任务段按状态转换正常打开与关闭，模型自己做的两次切换（14:50:47 env→content、14:51:07 content→style）事件顺序正确；但本次模型每轮回复正文为空、没有输出步骤声明，步骤声明守卫（含自动纠正）没有输入，`style` 从 14:51:07 到 14:59:13 一直保持进行中，仅触发一次陈旧提醒（14:52:41）且未被模型处理。归属与自动纠正效果仍待有步骤声明的运行验证。

### 2026-12-05 检视修订：两趟遍历、序号基数、持久提醒项、todo.updated

- 原结论与适用范围：首版单趟按列表顺序映射转换；`task_index` 从 1 起；续跑懒加载的行不带 `meta_data`；守卫自动切换后不发 `todo.updated`。
- 新证据与原因：PR 检视指出四点。① 单趟遍历时，新进行中项排在已结束项前面会先发 start 后发 complete，与「先关后开」的注释不符（relay-claw 按任务 id 出栈，实际不会关错段，但实现应与约定一致）；② `task_index` 与 deep 的 0 起算不一致，`task.update` 的任务 id 带前缀而 deep 为裸 id（已核实 relay-claw 归一后等价，序号只用于排序）；③ 续跑懒加载的行缺 `meta_data`，持久提醒项会被当成普通任务打开任务段或被自动改写；④ 自动切换直接调用修改引擎，不触发流式 rail 的 `todo.updated`，只认该事件的前端渠道任务列表会滞后到下一次 todo 调用。
- 最终变化：转换改为两趟遍历（先关后开）；`task_index` 改为从 0 起并与 deep 对齐，任务 id 保持前缀写法并在 S_05 N23 记录两种写法等价；懒加载的行补 `meta_data`，一致性判定与自动改写都排除持久提醒项；自动切换成功后用同一份已提交快照补发 `todo.updated`；拒答收口同步登记已关闭的任务。
- 旧结论的效力：其余映射、懒启动时机与按请求重置不变。
- 影响与同步：S_05 N22 / N23 已更新。
- 验证：`test_flash_todo_task_segments.py` 新增「新进行中项在前仍先关后开」1 例，`test_flash_todo_step_guard.py` 新增「续跑忽略持久提醒项」1 例并补充 `todo.updated` 断言；flash todo / 技能域回归集 361 passed。修订后的行为尚未重跑真机。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 模型带着未完成任务直接收尾 | 沿用 deep 行为 | 收尾催办一次后仍不更新时，最终文本归进仍打开的任务卡，主气泡可能没有正文 | 真机观察；若影响体验，评估放行文本前发 `task.complete` 关闭任务段（不改 todo.json） |
| 任务列表创建前的步骤文本 | 范围外 | 没有任务段可归属，仍落主气泡 | 需要时以 `skill_tool` 加载成功为信号提醒先建计划 |
| 真机验证 | 未执行 | 归属效果无运行证据 | 重启服务后重跑 PPT 任务，核对界面与日志 |
