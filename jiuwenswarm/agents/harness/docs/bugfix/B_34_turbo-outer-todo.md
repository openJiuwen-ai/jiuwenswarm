# Turbo 混合执行时保留主会话的待办进度

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_34 / turbo-outer-todo |
| 归档日期 | 2026-12-22 |
| 关联模块 | `common/rails/stream_event_rail.py` |
| 关联 spec | [[S_05]] N23、[[S_20]] |

## 复现与根因

主会话已有制作 PPT 和发送邮件两项待办，仅制作大纲时调用 Turbo。若调用上下文中的外层活动标记和任务 ID 都为空，Turbo 会将内部阶段显示到外层计划的位置。仅检查文件中是否有未完成项也会误用上一轮遗留的任务。

Flash 在补充请求中恢复待办后，若直接调用 Turbo，公共 Rail 原先未识别 `is_supplement`，因本轮没有新的写入回执而跳过快照读取。

## 修复

沿用已有的显式活动标记。缺少标记时，公共 StreamEventRail 根据本轮提交回执或明确的恢复信号确认计划归属，再读取主会话权威快照。按当前代际过滤并排除持久提醒，保留 Turbo 原有的未知状态处理。补充请求与 Flash 共用 `get_turn_request(ctx)` 的标志，仅允许读取计划，不直接判定待办活跃。

旧写入回执不能降低计划版本。续跑读取期间如果新请求清除了归属，旧结果不能把计划重新绑定到新请求。

## 验证

在 d714be325a 上仅加入测试时，test_stream_event_rail_tool_result.py 的 9 个 Turbo 用例均失败。使用 UnifiedTodoTool 与临时目录验证创建、另起请求、续跑和完成后的状态依次为 True、None、True、False。另覆盖旧回执晚到、异步读取期间切换请求、计划替换、读取失败和会话隔离。未进行 OfficeAce 桌面端验收。

修复后新增 9 项通过，连同 StreamEventRail、Flash Todo、Turbo 工具和 Skill Turbo 模块回归共 1,408 项通过。

补充请求回归用例在 65979dbf6a 上复现。修复后验证 Flash 恢复计划并直接调用 Turbo 时活动标记为 True，另起无关请求为 None。StreamEventRail、Flash 任务段和 Turbo 工具三个测试文件共 75 项通过。
