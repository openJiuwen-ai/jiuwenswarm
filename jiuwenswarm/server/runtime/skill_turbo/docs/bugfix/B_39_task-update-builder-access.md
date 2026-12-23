# 任务进展快照构建方法的访问边界

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_39 |
| 日期 | 2026-12-18 |
| 关联规约 | [事件流协议](../specs/S_08_event-stream-protocol.md) |

## 现象与根因

PR !12837 的 CodeCheck 在 `skill_turbo_tools.py:1602` 报告 G.CLS.11。
分段工具发布加速器进展时，直接调用了执行器的受保护静态方法。

## 修复与验证

将快照构建方法公开为 `SkillTurboExecutor.build_task_update_event`，执行器和工具层共用同一实现。
任务排序、状态统计和事件转发逻辑保持不变。

在 Windows、Python 3.13.14 下运行 `test_segment_tool_boundary.py`、
`test_skill_turbo_tools.py` 和 `test_resume_task_states_snapshot.py`，140 个用例通过。
扩大到 SkillTurbo 模块和 AgentServer 的 `test_skill_turbo*.py` 后，共 1305 个用例通过。
测试期间本地日志轮转出现文件重名错误。远端告警状态以 CodeCheck 复扫为准。
