# 混合流程执行范围与任务完成边界缺失

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | bugfix / B_18 |
| 日期 | 2026-11-30 |
| 关联 | [[S_14]]、../features/F_13_task-execution-contract.md |

## 现象与根因

2026-11-29 的“仅大纲和制作部分加速”案例，显式 outline/generate 批次先因
outline 强依赖 Turbo prep 的 ledger producer 被阻断，随后额外跑了 Turbo prep。
成功批次只覆盖 outline/generate，原始“制作 PPT”目标却被工具 query 改写为“不做导出”。
结果 delivery_confirmed=false 时根 todo 仍完成，剩余标准导出/发送没有接续。

“仅导出加速”案例中，标准制作交接的页面计划缺少实际正文，导出把差异当成错误内容删除。
提示词只能建议遵守范围，不能作为独立授权、执行范围或完成证明。

## 修复归属与防复发

宿主负责原始需求契约、实际批次/full/恢复权限、任务级进度及真实交付证据；
普通与 Flash 共用的 CompatibleTodoModifyTool 在保存前阻止整项任务提前完成，阶段 todo 按阶段结果判定；
原 TaskExecutionRail / FlashTodoRail 保留展示、提醒和待办管理，不承担新增业务完成拦截；
Relay Turbo 负责标准业务文件交接和导出不越权改正文。
详细实际实现、测试证据和仍需真实模型验收的边界维护在 F_13，不复制历史验证事实。

## 请求队列接线修正（2026-11-30）

前轮在 before_invoke 初始化的 ContextVar 不能作为已存在 SDK supervisor/round 任务的状态传递通道。
执行上下文改为请求先存会话、工具前从会话与台账恢复并绑定，结束统一 reset；发送回执同时持久化。
修正后用相同队列回归加载修正前的 StreamEventRail，原本只允许 outline 的请求实际执行了 outline、generate，
断言失败；当前入口只执行 outline，full 越界也被既有规则拒绝。没有改范围函数或新增无契约阻断。

## 仅大纲加速被错误降级为全标准（2026-11-30 12:41 请求）

请求 684d81d5-13d0-4f54-9b6f-6d3b5cf8eb25 要求制作 6 页时间管理培训 PPT，仅大纲加速。
会话 history.json 第 15/20/25 行分别请求 [prep, outline]、[prep, outline]、prep；第 17/22/27 行均返回
execution_scope_violation，契约正确保存 prep=standard、outline=turbo、generate/export=standard。
第 51 行宣布整任务转标准、第 61 行使用 write_file 写出普通大纲，未执行 outline Turbo。

模型实际工具消息只剩错误码；task_progress/next_action 虽在 raw_output，原错误归一默认不展示它们。
旧“只生成大纲”示例未明确区分交付范围与加速阶段范围，标准准备文件交接缺少完整可执行示例。
修复保持范围拒绝不变，在 finish_call 的范围拒绝结果使用现有 display 传递允许段与 task_progress、
保留执行模式的接续说明；outer_work_remaining 同时考虑未完成契约，避免 Flash todo ContextVar 缺失导致 false。
中英文三载体示例及 Relay SEGMENTS.md 同步明确标准准备 → 真实 prep_state_path → outline 单段 → 标准制作/交付。

不增加重试/调度器，不让错误调用静默执行 prep，不改大纲算法或标准制作算法；不能履行指定模式时报告受阻。
真实模型遵循指导仍需服务验收，回归中的模型替身和指定调用序列不能替代该结论。
验证证据续写 F_13，保留前轮结果的适用版本。
