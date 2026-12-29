# 恢复中断批次时漏传原入口

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_44 |
| 日期 | 2026-12-28 |
| 关联规约 | [S_13](../specs/S_13_batch-execution-and-resume.md) |

12 月 25 日的 PPT 会话中，原自动组批入口为 prep，在 generate 中断。
14:59:59 的调用仅传 skill、query 和 resume_interrupted=true，在读取检查点前返回 invalid_interrupted_resume。
同一会话中普通调用的 execution_contract_parse_failed 属于另一条路径。

原指引允许省略“起始参数”，没有明确区分顶层 params 和必需的批次入口。
原错误码也无法区分入口缺失与恢复模式冲突。中英文指引现分别展示两种恢复调用，
工具参数说明明确条件必填项。缺少入口时保留错误码，用 continue_hint 和 display 提示如何补齐。
不推断入口，不改变检查点匹配规则。

回归覆盖普通与 Flash 模型工具卡、中英文示例、禁用批次时的披露边界，以及漏传入口后补齐原入口继续执行。
工具结果经 normalize_tool_result 和 render_tool_result_for_llm 验证。2026-12-28 本地 Python 3.13.14
运行 tests/unit_tests/server/runtime/skill_turbo/，1246 项通过。模型实际漏传率需另做对照测试。
