---
id: F_20261212_1411_first-turn-performance
title: Normal、Code、Work 首轮性能优化
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
designs: []
design_note: 按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。
modules: [jiuwenswarm/agents/harness/common, jiuwenswarm/common, jiuwenswarm/runtime, jiuwenswarm/server/runtime, scripts]
files: [jiuwenswarm/agents/harness/common/session_ops_service.py, jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py, jiuwenswarm/common/config.py, jiuwenswarm/common/projectless_workspace.py, jiuwenswarm/runtime/service.py, jiuwenswarm/server/runtime/agent_adapter/interface_code.py, jiuwenswarm/server/runtime/agent_adapter/interface_deep.py, jiuwenswarm/server/runtime/agent_warm_pool.py, jiuwenswarm/server/runtime/session/context_snapshot.py, jiuwenswarm/server/runtime/session/history_artifacts.py, jiuwenswarm/server/runtime/session/history_replay.py, jiuwenswarm/server/runtime/session/session_history.py, jiuwenswarm/server/runtime/session/session_token_usage.py, tests/unit_tests/agentserver/test_agent_warm_pool.py, tests/unit_tests/agentserver/test_deep_adapter_tool_ownership.py, tests/unit_tests/agentserver/fixtures/session_owner_worker.py, tests/unit_tests/agentserver/test_eval_mode_assembly.py, tests/unit_tests/agentserver/test_stable_git_facts_cache.py, tests/unit_tests/test_history_replay.py, scripts/run_eval_batch.py, tests/unit_tests/test_first_turn_performance.py]
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261212_1411_first-turn-performance.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: a45156b75a8672ded1ada5d0fd5b61d53d495b9e
  migration_sha256: e6b443bc1c0081ed3ceb9cf37c2b577f93c389b237703b44edd65485ed053741
migration_source: .agents/agent-docs/features/F_20261212_1411_first-turn-performance.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: a45156b75a8672ded1ada5d0fd5b61d53d495b9e
migration_sha256: e6b443bc1c0081ed3ceb9cf37c2b577f93c389b237703b44edd65485ed053741
---

# Normal、Code、Work 首轮性能优化

## 实现范围

| 编号 | 范围 | 改动与保留条件 |
|---|---|---|
| 01 | 通用，主要影响 Code | 合并 Git 仓库判定和目录查询，冷快照并行查询分支、日志和状态。运行态发布先在事件循环排队，进程级并发上限仍为 2。Code 继续等待提示词所用状态就绪。 |
| 02 | 通用 | 在线程中执行归属检查和写入，保留同会话互斥，取消时等待已开始的操作收尾。首条消息等待在途创建后复查注册状态。关闭时拒绝新注册，等待已受理的归属写入和注册完成后再获取关闭快照。 |
| 03 | Code、Work | 将独立配置计算和适配器自有事件循环创建移出共享注册锁。共享构建并发仍为 1。 |
| 04 | 通用及评测 | 普通标量跳过递归，模型配置仅复制有关子树，复用同轮语言和权限配置。评测关闭自动权限时跳过无用配置读取。 |
| 05 | 通用 | 减少无项目目录扫描中的路径对象分配，未绑定工作区的解析移出事件循环，保留已有绑定检查与冲突重试。 |
| 06 | 通用 | 按约 64 KiB 合并快照写入和摘要更新，字符串直接做 JSON 转义。保留总量限制、刷盘和原子替换。 |
| 07 | 通用 | 在有界历史缓存中记录单条用户输入。生命周期和待写队列检查后，仅文件身份、字节数和请求边界匹配才跳过重读，其他情况保留原扫描。 |
| 08 | 通用 | 工具发现属性相同时跳过重复赋值，各所有者仍独立持有可变数据。 |
| 09 | Work 评测 | 仅当无状态工具与 Runner 中实例逐一相同才直接返回卡片，缺失时补注册，同 ID 实例不符时在共享注册锁内刷新并核验。普通模式保留首次注册实例。 |
| 10 | 已启用预热池时 | 领取后在空闲时补充，待处理队列优先最近请求的组合，前台任务仍可抢占。 |
| 11 | 通用 | SQLite 首次建表、事件去重与修订号更新合并到同一事务，去除重复 PRAGMA，保留提交和日志模式。 |
| 12 | 评测显式使用 | 新增批次启动脚本，给子进程分配独立的任务目录和绑定目录。 |

批次运行示例为 `python scripts/run_eval_batch.py <全新目录> python <评测入口>`。入口应启动被测服务，已运行的服务不会继承变量。该脚本开启现有评测开关，保留批次产物，不隔离配置和会话数据目录。对照组需要保持 Git 仓库上下文一致。

## 验证

Windows 本地 WebSocket 实测，使用本地流式模型桩，关闭预热池，开启评测。性能基线 cbbe541a18 已包含评测工具恢复，数据仅反映其后的优化。两侧各跑两轮，按请求标记匹配首次到达模型的时间。每种模式在并发 1、16、32 下每侧分别计入 24、64、64 个新会话。吞吐按整波完成时间汇总，包含回复收尾。以下是组合效果，各项收益不能单独相加。

| 模式 | 并发 | 创建至模型 p50（ms） | p95（ms） | 会话/秒 |
|---|---:|---:|---:|---:|
| normal | 1 | 80.5 → 81.4 | 90.2 → 91.3 | 4.58 → 4.81 |
| normal | 16 | 1360.3 → 1295.8 | 1592.1 → 1489.8 | 5.73 → 5.94 |
| normal | 32 | 2971.6 → 3057.7 | 3226.1 → 3295.1 | 5.38 → 5.37 |
| code | 1 | 412.1 → 357.1 | 678.8 → 632.1 | 1.92 → 2.2 |
| code | 16 | 6122.9 → 3587.8 | 6462.2 → 4636.4 | 2.22 → 3.25 |
| code | 32 | 12409.7 → 7694.0 | 13195.4 → 9325.9 | 2.25 → 3.18 |
| work | 1 | 259.9 → 251.5 | 279.2 → 272.0 | 2.94 → 3.0 |
| work | 16 | 3660.6 → 3360.2 | 5271.8 → 4734.7 | 2.98 → 3.19 |
| work | 32 | 7079.1 → 6313.5 | 10432.8 → 8981.6 | 2.83 → 3.29 |

核对响应、终态、模式、工具名、历史事件类型、用量和快照是否存在。该对照不覆盖真实模型推理或多轮工具执行。高并发下首条消息先取得归属、创建随后完成时，仍保留创建路径的归属校验和写入。

Normal 在单并发和 32 并发下 p50 分别上升 1.1% 和 2.9%，未观察到稳定提速。Code 和 Work 三档 p50 均下降。定向测试分组执行，374 项通过。工具发现语言组另有 56 项通过、2 项失败，原提交同样在 test_tool_discovery_language.py 第 152 行的中文 call_goal 说明断言失败。保留原语言行为。

复查修复后使用项目 .venv 和锁定的 agent-core 405f42082e97 源码运行 12 项定向测试，全部通过。覆盖注册期间关闭、关闭后拒绝新请求、取消、并发接管与跨进程存活归属保护，以及评测工具同 ID 旧实例替换、再次复用和普通共享工具的首次注册语义。未重跑性能对照。
