---
id: B_20261218_1454_native-context-checkpoint
title: 移除与 Core 步骤检查点重复的 Swarm 上下文快照写入
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - session-management
  - agent-harness
files:
  - jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
  - jiuwenswarm/agents/harness/common/session_ops_service.py
  - jiuwenswarm/runtime/context_checkpointer.py
  - jiuwenswarm/server/runtime/session/context_snapshot.py
  - jiuwenswarm/server/runtime/agent_adapter/team_permission_recovery.py
  - tests/unit_tests/test_context_checkpointer.py
  - tests/unit_tests/test_checkpoint_memory_budget.py
  - tests/unit_tests/agentserver/permissions/test_permission_cold_snapshot.py
designs: []
design_note: 沿用 Core 的 S_02_session-step-checkpoints 和 Swarm 的历史回放、审批恢复契约，无独立设计。
---

# 移除与 Core 步骤检查点重复的 Swarm 上下文快照写入

## 现象与根因

恢复时需要保留已经压缩的有效上下文，并区分已接收的请求与仍在排队的输入。原实现把整个窗口另存为 JSON，再将文件引用提交给 Core。模型调用前、工具迭代后、调用结束时的 Rail 都会触发保存。Core 的步骤记录已经包含同一窗口，额外提交还会在 Worker 内排队。超过 256 KiB 的快照无法走原有的小文件复用路径。

## 持久化和恢复边界

- 由 Core 决定何时追加步骤、保存中断、合并最终状态和清理步骤。不同成员独立提交，同一会话和 Agent 仍校验写入者并保持顺序。
- Swarm 在接收用户输入时把请求 ID 标记在内存会话中，不触发保存。恢复时依据 Core 实际保存的消息识别工具结果，排除已处理的请求。历史游标、请求去重信息和语音去重信息随 Core 状态保存。
- 版本 2 从同一条 Core 记录读取上下文和回放边界。只回放未消费的历史尾部。版本 1 仍按已提交引用校验文件长度和摘要，后续成功保存转为版本 2，保留原文件。手动压缩、历史迁移和审批清理仍需显式提交编辑结果。
- 对仅有旧 Core 窗口、没有回放标记的会话，预热后将重建结果装入 Session，再允许派发。直接恢复和 Team 审批清理只把恢复前已保存的请求标记为已记录，保留新输入。
- 中断步骤和最终合并可能分两次读取状态。一次提交共用 Core 已安装的消息列表，隔离可变的会话字段。准备期间若换入其他窗口，终止本次提交，保留新窗口供重试。
- 保留原有的 `delegate` 委托关系，ReAct 步骤的开始、追加、续跑和关闭直接由 Core 处理。Swarm 在宿主提交时准备回放信息。即使历史读取失败，Core 也可以独立结束步骤。故障解除后可以重新提交，Swarm 不补调步骤关闭。
- 旧快照恢复后将回放边界和恢复出的窗口一起装入内存。若未完成最终提交就退出，下一次启动使用 Core 保存的最新步骤。升级 Core 时复核委托关系、宿主 Session 和内部 Session 的对应关系，以及 Core 安装新窗口时替换上下文字典的行为。

## 回归证据

对照 Swarm `6d2297c435` 和本次修改，两组都用锁定的 Core `e6a3ba71c9`。Windows 本地 SQLite，8 个独立会话共享一个检查点后端。每会话约 270 KB 输入，两轮确定性模拟模型响应，中间执行一次加法工具，最后调用 `post_run`。在步骤追加、全量保存和快照文件写出位置分别计数。每批步骤均为 16 次，全量保存从 24 次降到 8 次，额外 JSON 从 40 个降到 0 个。

独立进程在首轮工具完成且步骤写入后直接退出。新进程用同一会话、Agent 和查询从第二轮继续，模型看到一份用户输入和一份工具结果，完成后步骤键已清理。自动回归另覆盖部分审批、排队输入、失败重试、旧文件迁移和跨成员提交。重新打开独立 SQLite 后端验证预热后的三条历史均保留，中断写入期间追加的第二条输入只恢复一次，历史读取恢复且提交成功后没有残留的续跑点。

该对照未接入线上模型或网关，不足以判断生产环境 60 秒超时的全部成因。

## 冷启动后首次提交的修正

Swarm 在预热前绑定 Session，此时引擎可能还没有上下文。若用户输入先进入引擎，派发提交随后发生，缺少初始消息版本号会使提交跳过同步。此时历史游标已经越过该输入，Core 保存的消息仍是旧问答。若在首个步骤写入前退出，恢复时就会漏掉这条输入。

从检查点恢复或从历史重建成功后，Swarm 立即记录当前消息版本号。首次派发沿用普通提交的版本判断。这样既能识别预热后新接收的输入，也能在原引擎没有编辑时保留其他写入者已装入 Session 的新消息。预热本身不增加提交，也不强制做全量消息比对。

在 Windows 上使用独立 SQLite 后端，首个模型调用前让进程退出，新进程通过同一会话恢复出一份新输入。回归用例还覆盖排队输入只回放一次、Core 已同步时不重复保存，以及另一引擎更新 Session 后原引擎不覆盖新消息。8 个会话并发提交未编辑的上下文，每个会话约 270 KB，分别使用 1 条、256 条、带用量信息的 256 条和 1024 条消息。首次及后续提交均未额外调用 `save_contexts()`，每批 SQLite 写语句与修正前相同。

## 中断提交等待写入时的并发输入

Core 等待前一步写入完成时，后到的输入可能已经更新 Session 的消费标记，消息却还没有加入上下文。此时若中断保存读取实时 Session，重启回放就会漏掉这条输入。对已绑定的会话，Swarm 现在在准备好回放边界后立即用 `_CheckpointSession` 固定本次中断状态，复用 Core 已安装的消息列表。未绑定的会话继续直接交给 Core。

回归测试分别在 Core 读取前只登记第二条输入和同时装入第二条消息。重新打开 SQLite 后，中断记录均保留原审批状态，第二条输入从历史中回放一次。使用 Core `5c6e67e39c` 阻塞前一步写入也验证了这一顺序。
