# 运行日志变化导致批次在导出前中止

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_46 |
| 日期 | 2026-12-30 |
| 关联规约 | S_13 |

## 复现与根因

两个共享技能目录的 PPT 批次在 generate 完成后均于 export 入口返回
`batch_execution_definition_changed`。同期 `turbo/logs/session.log` 和
`turbo/logs/run/jiuwen.log` 有新增内容。原始快照未留存，无法排除同期其他文件变化。
在临时技能的 generate 阶段仅追加运行日志，单批次和两个独立工作区的并发批次均可复现相同错误。

`execution_snapshot()` 把日志文件的路径和内容计入执行定义。阶段切换时比较快照，
追加日志就会触发定义变化保护。中断恢复使用同一份快照计算阶段指纹，也会受影响。

## 修复与验证

保留目录符号链接检查，遍历技能根目录下的 `turbo/` 时跳过 `logs/` 子树。
不放宽阶段和断点的一致性校验。旧断点若包含日志文件，升级后仍可能因指纹不匹配被拒绝。

本地运行 `test_batch_execution.py` 和 `test_segment_execution_boundaries.py`，共 131 项通过。
日志变化后能执行 export 和恢复中断批次，修改阶段源码仍阻断执行或恢复。
测试使用临时技能和模拟工具，未执行真实 PPT 交付。

## 目录名大小写回归

Windows 上使用 Path 比较会忽略大小写，导致快照漏掉 `turbo/Logs`、`turbo/LOGS` 和 `Turbo/logs` 中的文件变化。
改为逐级精确比较目录名，仅跳过技能根目录下的 `turbo/logs/`。
在 Windows 上，三个新增用例在 c42851e972 上均失败，修复后上述两个测试文件共 134 项通过。
