---
id: B_20261207_0902_swarm-request-latency
title: 修复请求中的重复记忆读取、会话装配与 checkpoint 等待
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/memory
  - jiuwenswarm/agents/harness/common/rails/eternal_conversation
  - jiuwenswarm/runtime
  - jiuwenswarm/server
  - jiuwenswarm/server/runtime
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py
  - jiuwenswarm/agents/harness/common/rails/eternal_conversation/coordinator.py
  - jiuwenswarm/agents/harness/common/rails/eternal_conversation/rail.py
  - jiuwenswarm/runtime/checkpoint_budget.py
  - jiuwenswarm/runtime/context_checkpointer.py
  - jiuwenswarm/server/runtime/agent_manager.py
  - jiuwenswarm/server/runtime/agent_warm_pool.py
  - jiuwenswarm/server/runtime/managed_memory_http.py
  - jiuwenswarm/server/runtime/session/context_snapshot.py
  - jiuwenswarm/server/worker/capabilities.py
  - jiuwenswarm/server/worker/execution_host.py
  - jiuwenswarm/server/agent_ws_server.py
designs: []
design_note: Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。
---

# 请求链路耗时修复

## 现象与决策

暖会话重复调用正式记忆投影读取，涉及本地 CLI 进程启动。现在只在用户消息接纳前读取一次，用同一份正式状态判断恢复游标和已应用版本。大上下文可以复用已应用且完全覆盖的投影，证据追加与审批恢复仍沿用现有顺序。

个人版 Worker 在必要启动完成后准备一个默认 Web Work 会话，复用原有 pool 和会话领取 ID。Gateway 无需发起同步即可触发这一默认槽。显式启用预热时继续使用历史共享资源预热方式，明确关闭、企业版或非默认项目时沿用既有行为。

预热会话由 `session.create` 首次写入正式 metadata。装配期间出现的工作目录由预热 marker 管理，弃置时回收带 marker 且没有正式 metadata 的目录。前台进入前等待被取消的背景装配清理完毕，也等待已经晋升为认领任务的装配完成，避免并发修改 SDK 全局注册表；前台空闲等待改为条件变量，认领晋升会唤醒已在暂停中等待的装配。

工具迭代之间可能产生完整内容相同的 checkpoint。对不超过 256 KiB 的候选，只有快照字节、已发布文件及恢复边界全部校验一致才复用引用，原生状态仍按原路径提交。进程级单槽使用可取消的先进先出交接，清理旧快照时释放全局配额并保留同会话顺序。

同一条用户消息会被多个 SDK Rail 各调用一次同一 provider 的 prefetch，查询与 scope 完全相同。仓库内的 provider 包装层按查询、身份以及 `background`、`top_k`、`scope` 等召回参数做 2 秒窗口去重，避免把后台召回结果复用到前台召回。`sync_turn` 与记忆工具调用完成时递增缓存代次并清空条目：写入期间已经发起的 prefetch 即使晚于写入返回，也不会把旧结果写回缓存。个人版记忆 HTTP 监听在后台等待启动任务完成后执行一次只读查询，把首个 `/v1/search` 的索引冷启动从首条用户消息移到启动阶段，监听器慢启动时也不会漏掉预热。

## 验证范围

PR #11867 的检视修复在关闭 Worker 时允许缺省的记忆预热任务，并且只在预热池启用默认 Web Work 且 Worker 未进入关闭流程时创建预热任务。Windows 项目 `.venv` 下 4 项定向用例通过，覆盖原有关闭顺序、停止后延迟回调的所有权约束、关闭默认预热时不创建任务，以及启用时等待最低就绪后只预热 Web。该轮只运行了定向用例。

定向验证覆盖记忆投影、预热命中与关闭、快照复用、游标推进、取消交接、并行会话清理、恢复及原生中断提交。新增的记忆预取去重用例覆盖窗口命中、空结果缓存、TTL 过期、容量淘汰、`background`/`top_k` 等召回参数的键区分、写入期间在途结果不回填，以及 `sync_turn` / 工具调用后的失效。

Windows 上分别使用 develop 和 releases/0.2.10 锁定的 Core 与 Gateway 依赖，每条发布线通过 161 项定向测试，增加对旁路前台等待后台清理、认领中的装配及首次调度前取消的回归。隔离的 Front、Worker、Gateway 链路均验收了 `session.create` 命中同一个已装配的预热会话，首条 `chat.send` 经本地流式模型夹具返回预期正文。预热 workspace 在领取前没有 metadata，正常停止服务后只保留正式会话目录。

使用 releases/0.2.10 锁定的依赖、同一数据根和真实模型（DeepSeek-V4.1-Flash）对比父提交 `29f8aa949d`：预热命中时 `session.create` 为 14–16ms 并返回 `prewarm_hit=true`；`chat.send` 到进入模型调用的中位数由 627ms 降到 413–432ms，持久会话第二轮由 758ms 降到 669ms。记忆预取去重后 11 轮请求只产生 11 次 `prefetch`（原为 22 次），启动预热把服务重启后首条消息的装配由 958ms 降到 564ms。模型侧 TTFT 仍受远端服务波动影响，未做更多样本的统计显著性检验。
