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
  - jiuwenswarm/server/agent_ws_server.py
designs: []
design_note: Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。
---

# 请求链路耗时修复

## 现象与决策

暖会话重复调用正式记忆投影读取，涉及本地 CLI 进程启动。现在只在用户消息接纳前读取一次，用同一份正式状态判断恢复游标和已应用版本。大上下文可以复用已应用且完全覆盖的投影，证据追加与审批恢复仍沿用现有顺序。

个人版 Worker 在必要启动完成后准备一个默认 Web Work 会话，复用原有 pool 和会话领取 ID。Gateway 无需发起同步即可触发这一默认槽。显式启用预热时继续使用历史共享资源预热方式，明确关闭、企业版或非默认项目时沿用既有行为。

预热会话由 `session.create` 首次写入正式 metadata。装配期间出现的工作目录由预热 marker 管理，弃置时回收带 marker 且没有正式 metadata 的目录。前台进入前等待被取消的背景装配清理完毕，也等待已经晋升为认领任务的装配完成，避免并发修改 SDK 全局注册表。

工具迭代之间可能产生完整内容相同的 checkpoint。对不超过 256 KiB 的候选，只有快照字节、已发布文件及恢复边界全部校验一致才复用引用，原生状态仍按原路径提交。进程级单槽使用可取消的先进先出交接，清理旧快照时释放全局配额并保留同会话顺序。

同一条用户消息会被多个 SDK Rail 各调用一次同一 provider 的 prefetch，查询与 scope 完全相同。仓库内的 provider 包装层按查询、身份以及 `background`、`top_k`、`scope` 等召回参数做 2 秒窗口去重，避免把后台召回结果复用到前台召回。`sync_turn` 与记忆工具调用完成时递增缓存代次并清空条目：写入期间已经发起的 prefetch 即使晚于写入返回，也不会把旧结果写回缓存。个人版记忆 HTTP 监听在后台等待启动任务完成后执行一次只读查询，把首个 `/v1/search` 的索引冷启动从首条用户消息移到启动阶段，监听器慢启动时也不会漏掉预热。

## 验证范围

定向验证覆盖记忆投影、预热命中与关闭、快照复用、游标推进、取消交接、并行会话清理、恢复及原生中断提交。新增的记忆预取去重用例覆盖窗口命中、空结果缓存、TTL 过期、容量淘汰、`background`/`top_k` 等召回参数的键区分、写入期间在途结果不回填，以及 `sync_turn` / 工具调用后的失效。

Windows 上分别使用 develop 和 releases/0.2.10 锁定的 Core 与 Gateway 依赖，每条发布线通过 161 项定向测试，增加对旁路前台等待后台清理、认领中的装配及首次调度前取消的回归。隔离的 Front、Worker、Gateway 链路均验收了 `session.create` 命中同一个已装配的预热会话，首条 `chat.send` 经本地流式模型夹具返回预期正文。预热 workspace 在领取前没有 metadata，正常停止服务后只保留正式会话目录。

使用 releases/0.2.10 锁定的依赖、同一数据根和真实模型（DeepSeek-V4.1-Flash）对比父提交 `29f8aa949d`：预热命中时 `session.create` 为 14–16ms 并返回 `prewarm_hit=true`；`chat.send` 到进入模型调用的中位数由 627ms 降到 413–432ms，持久会话第二轮由 758ms 降到 669ms。记忆预取去重后 11 轮请求只产生 11 次 `prefetch`（原为 22 次），启动预热把服务重启后首条消息的装配由 958ms 降到 564ms。模型侧 TTFT 仍受远端服务波动影响，未做更多样本的统计显著性检验。

## 发布分支 checkpoint 局部优化

正常回合的适配器收尾提交失败时仅记录日志，因此保留 Rail 的显式保存及原有中断提交边界。对锁定的 Core 0.1.22 原生代理状态，`dump()` 已独立复制全局和代理状态，只对仍共享的 trace 状态补做深拷贝，其他状态类型继续全量冻结。主历史和语音游标完全相同时共用一次锚点读取及发布校验，不同游标仍分别校验，保留原有快照字段和提交协议。

在 Windows、项目 .venv Python 3.11.15 上，原生正常和中断提交、并发冻结顺序、快照复用及语音边界相关的 8 项定向用例通过。对包含 4,000 条合成消息的原生状态，单独冻结耗时由约 7.96 ms 降到 3.87 ms（每组 30 次、5 组中位数）。该测量仅覆盖状态冻结，尚未复跑 16 会话端到端压测。

## 发布分支的会话间并发

进程配额由一槽调整为默认两槽，支持在 Worker 启动前通过 `JIUWENSWARM_CHECKPOINT_CONCURRENCY` 设为 1 至 4。同一会话跨事件循环仍按顺序使用配额，其他会话可以越过正在等待本会话释放的请求。配额仍在全量准备前取得，并保持取消交接和同任务重入。通过并发快照数量限制同时分配的数量，尚未建立按字节计量的 Worker 全局内存预算。

保留派发时的回合身份持久化，以及模型前、工具后、正常收尾和原生中断的保存时机。现有收尾失败路径仍依赖早先保存提供恢复兜底。槽日志增加触发来源，用于在真实调用链区分派发、模型前、工具后、中断和收尾。

Windows 项目 .venv 通过 checkpoint、语音恢复和暂停相关 48 项定向用例。独立 SQLite 探针用 16 个会话各做 4 次提交，在原生提交前注入 70 ms 等待，1、2、4 槽完成整批分别用时 5.58 s、2.90 s、1.50 s，每组 16 个会话均可从持久引用加载快照。探针结束时临时数据库因连接尚未关闭触发 Windows 清理错误，退出后清理成功。该探针未覆盖真实聊天链路、强杀恢复或长上下文峰值内存。

## 暖 Web 回合合并提交

普通 Web 流式请求已持有输出流、会话空闲且已有上下文引用时，在派发前将回合身份写入同一个 live Session，交给模型前或中断 checkpoint 持久化。成功答案由读完 Core 回合边界的输出方提交一次，完成提交前持有输出流。错误、取消、未完成流仍经过原有收尾清理，最终提交失败进入错误路径。此次保留模型前保存，以及工具后、审批中断的同步恢复边界。

真实 SDK Web 流式链路配合脚本模型与 SQLite 验证暖文本回合只有两次槽获取，重开数据库后能恢复最终答案和回合编号。模拟最终提交失败时，流报告错误且收尾兜底仍能完成持久化。定向回归 80 项通过；MoA mailbox 的两个既有失败在分支 HEAD 同样复现。

独立 SQLite 探针对 32 个会话在每次原生提交前注入 70 ms 等待。4 槽下每会话 4 次提交的整批耗时为 2.90 s，改为 2 次后为 1.48 s，单次槽等待 p95 为 0.71 s。2 槽、每会话 2 次的整批耗时为 2.97 s，单次槽等待 p95 为 1.48 s。三组各 32 个会话均通过持久引用恢复。

在相同 4 槽的 32 个暖 Web 适配器上，使用真实 SDK 和 SQLite、模型夹具注入 200 ms 延迟，依次执行旧路径和合并路径各一批。总槽获取次数从 128 降为 64，首次可见正文 p95 从 1.772 s 降为 1.260 s，整轮 p95 从 2.582 s 降为 1.797 s，单次槽等待 p95 从 0.585 s 降为 0.522 s。该对照不经过 Gateway 和 WebSocket，未覆盖长上下文峰值内存、进程强杀或无排队验收。

在相同的 32 个暖 Web 文本会话上按 4、8、8、4 槽依次比较，8 槽单次槽等待 p95 为 0.37–0.41 s，4 槽为 0.53–0.78 s；首次可见正文 p95 分别为 1.54–1.59 s 和 1.29–1.44 s。按用户确认将默认值调为 4，环境变量仍允许 1 至 4。该对照未覆盖长上下文内存。

## 提示文件与工具续轮去重

恢复提示是固定内容，快照发布时复用已有提示，只在缺失时在生命周期围栏外暂存和刷盘。原生 checkpoint 引用继续决定快照是否已经提交。

小型单上下文的工具后提交可产生一次性复用凭据。下一次模型前，在工具配对和多模态修复之后检查凭据，覆盖原生 Session 状态、有效上下文、历史与语音恢复边界、文件身份和当前所有权。条件不匹配、读取失败或比较超出预算时继续原有同步保存。槽日志增加 collect、history、snapshot、freeze 和 commit 分段耗时。

定向验证覆盖提示缺失重建、慢刷盘、历史改写、原生中断、暖 Web 收尾和工具续轮一次性复用。32 个暖 Web 文本会话、4 槽和 200 ms 模型夹具复跑两批，每批 64 次全量提交，首次可见正文 p95 为 1.17–1.36 s，整轮 p95 为 1.62–1.82 s，单次槽等待 p95 为 0.48–0.50 s。该复跑仅覆盖 Web 适配器、SDK 与 SQLite。首个模型调用仍同步保存，尚无证据证明进程强杀后可仅凭历史尾部重建新的有效输入窗口及原生运行状态。

## 回复语义与跨组件复查

故障注入对照发现，旧路径在模型已完成但收尾持续写入失败时仍输出已生成的正文。合并路径因此在持有输出流时重试一次，重试仍失败时记录服务端日志并保留回复，不在释放输出流后重试。真实 SDK 与 SQLite 用例覆盖零次、一次和两次收尾写入故障。暂时故障恢复后可重新加载最终回复，持续故障保留上一次已提交快照。非输出所有者的非流式请求在发布基线和候选均返回 `SESSION_BUSY`，修正早期测试对异常类型的过时预期。

checkpoint、历史、审批、暂停和输出归属的组合回归 187 项通过。Team、Process CLI、WebSocket 和原生生命周期回归共 102 项断言通过，测试进程退出时清理扩展锁文件出现的 Windows 错误在发布基线同样复现。Worker 退役、Front 重连与流恢复的定向回归 14 项通过。32 个暖 Web 文本会话复跑两批，每批 64 次提交，首次正文 p95 为 1.21–1.38 s，整轮 p95 为 1.67–1.83 s。该探针不经过 Gateway 与 WebSocket，长上下文和企业数据库未验收。
