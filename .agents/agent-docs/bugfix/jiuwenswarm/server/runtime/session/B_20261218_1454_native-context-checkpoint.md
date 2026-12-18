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
- Swarm 只把历史游标、尚未完成的已消费请求及语音去重信息附到同一份 Core 状态。步骤没有新增输入时复用已有边界。写入失败要保留上一次成功的游标。
- 版本 2 从同一条 Core 记录读取上下文和回放边界。只回放未消费的历史尾部。版本 1 仍按已提交引用校验文件长度和摘要，后续成功保存转为版本 2，保留原文件。手动压缩、历史迁移和审批清理仍需显式提交编辑结果。
- 对仅有旧 Core 窗口、没有回放标记的会话，预热后将重建结果装入 Session，再允许派发。直接恢复和 Team 审批清理只把恢复前已保存的请求标记为已记录，保留新输入。
- 中断步骤和最终合并可能分两次读取状态。一次提交共用 Core 已安装的消息列表，隔离可变的会话字段。准备期间若换入其他窗口，终止本次提交，保留新窗口供重试。
- 收尾先记录本轮是否中断。历史读取失败后，下一次提交先补做 Core 步骤关闭。持续失败则返回异常。新一轮开始后，旧轮次的重试标记失效。
- 升级 Core 时复核 Session 的步骤转发。当前版本会解包暴露 `delegate` 的包装器，跳过其步骤方法。应检查中途重启时的实际步骤记录，仅检查最终提交会漏掉这个窗口。还需核对宿主 Session 与内部 Session 的对应关系，以及 Core 安装新窗口时替换上下文字典的行为。

## 回归证据

对照 Swarm `6d2297c435` 和本次修改，两组都用锁定的 Core `e6a3ba71c9`。Windows 本地 SQLite，8 个独立会话共享一个检查点后端。每会话约 270 KB 输入，两轮确定性模拟模型响应，中间执行一次加法工具，最后调用 `post_run`。在步骤追加、全量保存和快照文件写出位置分别计数。每批步骤均为 16 次，全量保存从 24 次降到 8 次，额外 JSON 从 40 个降到 0 个。

独立进程在首轮工具完成且步骤写入后直接退出。新进程用同一会话、Agent 和查询从第二轮继续，模型看到一份用户输入和一份工具结果，完成后步骤键已清理。自动回归另覆盖部分审批、排队输入、失败重试、旧文件迁移和跨成员提交。重新打开独立 SQLite 后端验证预热后的三条历史均保留，中断写入期间追加的第二条输入只恢复一次，收尾重试成功后不再残留旧续跑点。

该对照未接入线上模型或网关，不足以判断生产环境 60 秒超时的全部成因。
