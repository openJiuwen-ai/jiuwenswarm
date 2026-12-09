# 批次内初始化结果复用

## 元信息

| 项 | 值 |
|---|---|
| 类型 / 编号 | feature / F_14 |
| 日期 | 2026-12-02 |
| 关联模块 | batch.py、executor.py、plan_node.py；技能侧 pptx-craft P0 |
| 关联 spec | [[S_04]]、[[S_13]] |

## 问题与范围

连续 PPT 四阶段批次仍创建独立执行器，P0 重复探测解释器和读取风格菜单。
本次只复用同一次批次调用内成功的环境初始化结果，保留四阶段及每段独立执行器。
交付完成判定、外层结果大小、工具装载和整执行器复用均不在本次范围。

## 决策与实现

批入口创建局部字典，经 Executor / PlanNode.set_runtime_callbacks 递归绑定同一引用，
默认 None 的单段和 full 仍完整初始化。缓存不是回调，不新增运行时门面导出或 import 权限。
不使用业务 inputs 传缓存，避免参数伪造及进入模型消息、段快照或台账。
所有退出路径 finally 清空；恢复使用新字典。已有段复用跳过时不预热。

P0 以技能目录、工作区、run_dir 和 python_cmd 为键，只缓存静态环境及风格结果。
读取和写入缓存均复制 JSON 数据，防止后续修改列表污染其他段。
MCP has_tool 逐段执行，节点状态新增 init_reused 以观察复用情况。
技能注册白名单不允许 copy 导入，因此采用已允许的 json 往返复制；未放宽 validator。

## 验证与交接

当前实现对应未提交工作区差异。引擎测试使用真实 PlanNode 和 SDK 临时存储，
技能集成测试使用真实分段入口、PowerShell 及实际 PPTX 文件，模型、MCP 和发送边界为替身。
已执行：

- 引擎 test_batch_execution.py + test_auto_batch_execution.py：84 passed（100.51s）。
- 节点绑定、python_cmd 注入、fallback flag：17 passed（4.29s）。
- 技能新增初始化测试、注册门禁、批次/独立调用两个成品测试：14 passed（48.56s）。
- 既有逐页清单兼容用例 prep / __full__：2 passed（28.40s）。

日志位于仓库忽略目录 `.scratch/p0-batch-cache-{engine-final,node,skill,full-compat}.log`。
上述成功结果对应并发改动之前的 P0 候选。扩大技能回归时，P0 在 11:01:44 被外部改成
getattr 取缓存；当前注册策略拒绝该函数，后续出现注册失败。用户已确认无需保留该并发改动，
现已移除并恢复原候选。原生流程重验 39 passed、7 deselected（409.24s），
包含 P0 缓存、注册门禁、原生制作/导出、质量告警及中断恢复；7 个未纳入项为旧批次测试，
不宣称旧测试集或全仓全绿。日志 `.scratch/p0-batch-cache-native-final.log`。

Relay pnpm check 报 9003 项格式等错误；pnpm lint 因未修改包的依赖/类型问题失败，未修复这些问题。
未进行真实服务/真实模型性能验收，未重启服务、修改运行配置或提交推送。

### 旧测试的独立基线对照

对 `test_two_batches_match_four_segments_with_real_conversion_and_delivery`，
在临时技能副本分别放入改动前 P0 和当前候选，均在同一断言失败；两份日志均为
P3 因 mcp_native_ready 非 True 拒绝原生构图。该旧用例的 runtime 替身未提供 MCP 工具，
本轮不改变其工具配置或生产门禁。对照只证明这一用例的失败在修改前已存在，不推及其余失败。
日志为 `.scratch/p0-batch-cache-baseline.log`（22.23s）及
`.scratch/p0-batch-cache-candidate-comparison.log`（17.35s）。

### 最终交付状态

核心源码仅 batch.py、executor.py、plan_node.py 和技能侧 p0_pipeline_init.py。
引擎局部验证 101 项通过，最终技能原生验证 39 项、另行 full/prep 兼容 2 项通过；
此前 14 项定向结果与最终 39 项有重叠，不累加。测试均使用临时存储和目录，未删除实际用户数据。
未修改公开参数、交付判定、全执行器复用及运行配置；未提交或重启服务。
后端进程需重新启动以加载新增的 PlanNode/Executor 字段，再进行真实 OfficeAce 耗时验收。


## 2026-12-04 上游增量整理

本记录前文为原工作区历史实施与测试证据。现将实际增量迁移到最新上游的独立工作树，原工作区保留；历史通过数不代表迁移候选已通过。

迁移时保留上游 run_batch_stream 的环境/结果状态参数和 start_cursor 恢复前缀检查，仅叠加缓存资源的创建、绑定与清理。

本轮基线为 upstream/dev-stable 的 425427edd，候选为 fix/multi-entry-increments-20261204 未提交差异。
使用原仓库 Python 3.13 虚拟环境的解释器及第三方包，另以 PYTHONPATH 引入本轮 uv.lock 锁定的 agent-core f8fa8655525b4e034badf23ee69b8f93c8608116 源码快照；runtime-foundation 已安装版本与锁定的 503700c0e93ef54cb45a41474ae36f104c1642e7 一致。未执行依赖安装或改写锁文件，不将其描述为全依赖重新安装验收。
初次沿用原环境时，两份测试在收集阶段因旧 core 缺少 AutoHarness 模块报错；引入锁定 core 后九份直接相关测试共 213 passed（71.86s），无跳过，详见 `C:\Users\13653\AppData\Local\Temp\multi-entry-extraction-20261204-bpl787om\targeted-pinned-core.log`。
上游源码副本配本次测试的负向对照为 10 failed（缓存、账本回执读取、六种长事实、两种技能 full 交接）及 4 failed（真实 Flash 模型消息暴露长诊断），均失败在目标行为断言；候选同批场景均已包含在上述通过结果中。日志为 `C:\Users\13653\AppData\Local\Temp\multi-entry-extraction-20261204-bpl787om\baseline-negative.log` 和 `C:\Users\13653\AppData\Local\Temp\multi-entry-extraction-20261204-bpl787om\baseline-display-negative.log`。这 14 项与 213 项重叠，不累加统计。
新 full 交接测试放在 tests/unit_tests/server/runtime/skill_turbo/test_full_standard_handoff.py，复用历史工具夹具；不在 agentserver 历史目录新增测试。原工作区文件哈希保持不变。未重启服务、执行真实模型任务、修改运行配置或提交推送；跨仓技能配套仍由原技能侧仓持有。

迁移候选扩展回归 **1323 passed in 171.23s**，无失败或跳过，日志 `C:\Users\13653\AppData\Local\Temp\multi-entry-extraction-20261204-bpl787om\regression-pinned-core.log`。范围为 SkillTurbo 全模块、历史公开工具/HITL/中断恢复/usage、四份 StreamEventRail 消费方测试、工具结果规范化、三份发送测试及完成否决测试。该范围包含 213 项定向用例，不累加统计；测试通过不等于真实模型/产品端到端验收或独立代码评审通过。
执行入口为原仓库 `.venv/Scripts/python.exe -u -m pytest`，当前工作目录为新工作树，`PYTHONPATH` 仅在该测试进程指定当前仓库及上述锁定 core 源码；统一参数 `-o addopts="--asyncio-mode=auto" -o log_cli=false --tb=short --show-capture=no -q`。测试日志和原工作区哈希清单位于上述临时审计目录。生产代码在定向与扩展回归之间未再修改。


## 2026-12-04 PR 11746 CodeCheck 整改
批次缓存资源改经现有公开单段入口传递；六项问题、修复范围与本轮验证见
[B_26](../bugfix/B_26_pr11746-codecheck-boundaries.md)。
