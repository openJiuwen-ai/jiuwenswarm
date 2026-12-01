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
