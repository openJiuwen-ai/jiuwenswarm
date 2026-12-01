# 段执行启动时技能记录缺失的受控错误

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | bugfix / B_15 |
| 日期 | 2026-12-01 |
| 关联 | [[S_11]]；PR #11316 |

## 现象与根因

段模式执行器在复核源码指纹后，按 external_name 从环境查找技能记录。原 next() 未提供缺省值，
注册记录被移除或名称不匹配时抛出 StopIteration，经异步生成器边界变为 RuntimeError。
段入口虽收口为 failed，错误正文却是 async generator raised StopIteration，缺少准确的原因标识。

## 修复口径

查找增加 None 缺省值，缺失时抛出 PlanCodeLoadError(execution_definition_unknown_skill)。
复用现有加载失败透传与段结果收口；不注册替代技能、不重试、不执行节点或记录完成 run。
保持生成器表达式单行，避免多行推导式和行宽规则问题。

## 验证

使用临时技能与隔离存储，在正常发现/注册后、执行器启动查表前注入记录移除或 external_name
不匹配，分别从 executor.execute_plan_stream 与 run_accelerator_stream 两个入口验证。
修复前 4 个用例均失败，原因分别为异常类型错误或段结果错误标识不符。
测试还验证业务节点零调用，以及台账没有新增完成 run。

修复后完整 SkillTurbo 模块与原有 HITL/ReAct、TIE 改写、中断恢复、resume usage、tools、
prompt disabled 六组回归共 1035 passed（57.67s），退出码 0，包含新增 4 个故障注入用例。
命令沿用仓库 pytest，覆盖 addopts 为 --asyncio-mode=auto；日志位于本机临时目录
pr11316-fixes-0c18d2bdfbd341b6b35229b1c4581ce4/unknown-skill-regression.log。

环境沿用现有 Python 3.13.14 venv 和锁定 agent-core 228bd7da2 源码，模型与外部工具使用替身。
未进行真实模型或产品 UI 验收。
