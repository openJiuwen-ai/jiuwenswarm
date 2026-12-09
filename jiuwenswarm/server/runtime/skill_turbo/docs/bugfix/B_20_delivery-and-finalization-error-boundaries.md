# 交付记账与执行收尾的错误边界修复

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | bugfix / B_20 |
| 日期 | 2026-12-02 |
| 关联 | PR #11453 原检视意见 1、5、6；[[S_11]]、[[S_14]]、[[F_13]] |

## 根因与修复

- 三条发送路径在传输成功后直接记录交付，记账异常会把已送达结果改成失败或抛出。分别保护 record_delivery，异常只记 warning，保留成功文件范围和去重标记；取消继续透传。
- finish_call 的 policy 可能来自恢复输入，而当前 ContextVar 视图缺失。检查 turn 和对应 source_id，缺失时告警并原样返回；不补造上下文或完成记录。
- 单段把任意 reason 复制成 error，正常说明及修复交接被误判失败。只有已有 failed 状态才允许 reason 补充失败原因，明确 context.error/root_output.error 保持原语义。

## 提交范围与验证依据

原开发工作区基于 903e1976a 和既有未提交修改完成三项修复及先红后绿验证。
原定向负向对照为 13 failed、6 passed，修复后 58 passed；这些结果只属于原开发工作区。
本次提交移植到 PR 独立工作区 69fe73bdd9df，保留已提交的接口重构、CodeCheck 整理和 repair_request 写入修复，未复制整个旧文件。

提交候选使用现有 Python 3.13 和 uv.lock 指定的 core 228bd7da239d3919a0598d1ac5fc49ae9c0fb7cb 源码重新验证。
测试使用临时文件、内存 checkpointer 和模拟传输，不使用生产持久化数据或真实发送。
回归覆盖三发送路径的记账异常及部分成功、去重和零送达；空视图/缺失契约下的成功与失败结果；普通 reason、修复交接及明确失败的工具结果归一化。

本轮不修改原意见 2、7 的待办收口及标准阶段完成机制，不运行格式化或静态检查。

PR 提交候选四个相关测试文件 **79 passed in 6.88s**，无跳过。
命令使用原 .venv 的 python -B -m pytest，PYTHONPATH 为当前 PR 工作区及锁定 core 源码，
覆盖 test_send_file_session_dedup.py、test_send_file_obs_download.py、test_execution_contract.py、test_segment_execution.py，
参数为 -o addopts=--asyncio-mode=auto -o log_cli=false -q --tb=short --show-capture=no。
日志：C:/Users/13653/AppData/Local/Temp/codex-pr11453-publish-x426xkcz/phase1-targeted.log。
