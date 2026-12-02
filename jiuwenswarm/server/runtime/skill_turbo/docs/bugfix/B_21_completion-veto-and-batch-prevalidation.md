# 完成否决与批次入口参数前置校验

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | bugfix / B_21 |
| 日期 | 2026-12-02 |
| 关联 | PR #11453 新增检视中的 skill_complete veto 与批次参数顺序；[[S_13]]、[[S_14]]、[[F_13]] |

## 根因与修复

- skill_complete 直接写调用间共享的 extra['_skip_tool']，兄弟调用可能提前消费。复用现有 skip_tool_compat.mark_skipped；原读取已使用 was_skipped，不增加新通道，不修改 core。
- run_batch_stream 在纯入口检查前准备契约。前移模式、入口组合、params 类型及工作区合法性检查，保留错误码；声明相关校验仍由原 build_batch_plan 负责。
- 新 core 使用真实 AgentCallbackContext 的按调用级标记；旧 core 保留兼容回落。未承诺旧共享标记具有新的并发隔离能力。

## 迁入与验证边界

两项修复从原开发工作区迁入 PR 工作区，保留 env/run_state 接口及 CodeCheck 已拆分的条件，不复制旧版 batch.py 或 StreamEventRail。
新否决回归放在 tests/unit_tests/agents/harness/common/，使用真实 Rail、core 上下文和执行器主体，观察实际业务派发。
新 core 下兄弟调用先执行，完成调用仍被拒绝；旧 core 验证原串行回落。原 SDK 队列回归增加工具体计数，拒绝时零执行、完成后仅执行一次。

原工作区先红对照：旧 core 的十类参数 10 failed；新 core 定向 11 failed、4 passed。修复后原环境回归 1061 passed，新 core 定向 15 passed。
这些历史结果不代替本次 PR 候选验证。PR 候选使用原 Python 3.13、锁定 core 228bd7da2 源码，另以临时 d1f9908732fc9005c3b18b7d0bdc5c7a0ea3d59b 源码验证新标记分支，未升级依赖或改动 uv.lock。

原工作区对新 core 的额外恢复用例存在 5 项失败，用修改前 batch.py 对照仍为同样 5 项失败；旧 Flash adapter 对新 core 还存在 auto_harness.infra 导入差异。
本次只验证新 core 的否决和纯参数场景，不作为完整 Swarm 升级到新 core 的兼容验收。

同会话多契约管理暂不支持，逐工具恢复开销待性能测量后决定；此前末尾标准阶段完成登记也不在本次范围。
无服务重启、真实模型/发送、生产持久化操作、依赖锁修改、格式化或静态检查。

## PR 提交候选验证

- 锁定 core 228bd7da2：SkillTurbo 全模块、兼容入口/否决、发送去重/对象存储/路由、公开工具、结果归一化及六组既有 HITL/中断消费方，**1241 passed in 60.21s**，无失败或跳过；包含 B_20 的首批回归。
- 新 core d1f99087：兼容入口、真实上下文/执行器及十类入口参数，**15 passed in 2.23s**，无失败或跳过。
- 命令使用原 .venv 的 python -B -m pytest，当前 PR 工作区在 PYTHONPATH 首位，分别加载锁定或新版 core 源码；参数为 -o addopts=--asyncio-mode=auto -o log_cli=false -q --tb=short --show-capture=no。
- 日志位于 C:/Users/13653/AppData/Local/Temp/codex-pr11453-publish-x426xkcz/：candidate-regression.log、candidate-new-core.log。
- 候选为 69fe73bdd9df 加 B_20 提交及本轮两项修复；不将原开发工作区的未提交功能改动纳入提交。

## 流水线 UT 的执行器包装兼容修订

流水线在 c8858d9b7 上报告完成否决测试的两个 allowed 参数均在调用执行器前失败：
AttributeError: 'function' object has no attribute '__wrapped__'。既有应用入口在导入时应用
openjiuwen_skip_tool_patch，替换 SDK 执行器；替换函数没有 __wrapped__，原测试对固定包装层数的假设失效。
先前定向通过的 1241 项未覆盖该测试与应用入口一起收集的环境，不能代替这条流水线证据。

仅调整 test_skill_complete_veto.py：补齐真实 AgentCallbackManager，通过正常绑定方法调用执行器，
并确认 AFTER_TOOL_CALL 生命周期已触发。保留生产 before_tool_call 的直接验证，以及拒绝时业务派发为零、
允许时派发一次、兄弟调用一次、TASK_INCOMPLETE 消息和新版 core 按调用隔离的全部断言。
增加当前执行器和显式启用运行时补丁两种场景；补丁修改的方法与全局标志由 monkeypatch 恢复，
不会将单测的补丁状态遗留给其他用例。应用已启用补丁时，两种场景都验证现有补丁路径；
独立进程中的定向运行另行覆盖尚未启用补丁的路径。

不修改生产补丁或技能门禁，不通过补 __wrapped__、跳过测试或降低断言规避问题；包装元数据不能作为
生产执行入口的稳定契约。本次不改变 S_14 的业务契约。

修复前从 c8858d9b7 导出旧测试到临时目录，与 test_app_agentserver.py 同进程执行，
得到 2 failed、1 passed，两个失败均为相同的 __wrapped__ AttributeError。
验证日志保存在 C:/Users/13653/AppData/Local/Temp/codex-pr11453-ut-veto-a0_2o10i/。

- 修复后锁定 core 228bd7da2：否决测试独立运行 4 passed；与 test_app_agentserver.py 一起运行 5 passed。
- 锁定 core 的组合回归：SkillTurbo 全模块、否决与兼容层、图片依赖装配、应用入口及四组 StreamEventRail 消费方，
  1107 passed in 417.21s，无失败或跳过，进程退出码 0；命令与日志为 regression-command.txt、candidate-regression.log。
- 新 core d1f99087：否决与 skip_tool_compat 两个文件 7 passed in 5.64s，无失败或跳过。
- 环境沿用 Python 3.13，未修改依赖锁；本地定向结果不代表 Linux/Python 3.11 流水线全量通过。
- 应用入口相关进程退出时仍有关闭输出流后写日志的既有提示，修复前对照亦出现；未改动其退出日志逻辑。
