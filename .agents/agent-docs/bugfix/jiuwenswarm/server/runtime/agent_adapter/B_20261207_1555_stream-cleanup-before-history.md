---
id: B_20261207_1555_stream-cleanup-before-history
title: 慢历史写入下先释放请求流的 producer 和 Team waiter
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/server/runtime/agent_adapter/execution_driver.py
  - jiuwenswarm/server/runtime/agent_adapter/history_committer.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_projection.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - tests/unit_tests/agentserver/test_stream_cleanup_history.py
  - docs/zh/runtime-worker-lifecycle.md
  - docs/en/runtime-worker-lifecycle.md
designs: []
design_note: 修复既有请求流的资源释放顺序，保留已接纳历史排空、订阅路由和轮次围栏，不新增公共协议。
---

# 慢历史写入下的请求流回收

## 现象与影响

0.2.10 长稳日志存在旧 waiter 队列满 64/64 后持续重试的现象。现场没有阻塞栈，不能仅据此断定历史写入是当时的阻塞点。本次在 develop 的公开 `JiuWenSwarm.process_message_stream` 入口构造慢写入，确认同类资源滞留可以发生：消费者关闭或取消后，producer 没有结束，Team waiter 仍在注册表中，终态广播及轮次 admission 释放一起等待。

修复前基线为 `6ce732dfc5602b206b5dc237281e7acb7e8859ba`，之前分析的 `20a42f3e` 也具有相同顺序。使用真实 Team attach waiter、生产历史 FIFO 队列、写入回执和 JSONL，只延迟本请求的一次底层写入。六个退出补写场景及两个在途写入取消场景均在修复前失败；失败断言指向 producer 尚未退出或等待退出超时。

## 关联设计与当前契约

本次没有独立 D。沿用 `ExecutionDriver` 对单个 adapter producer 的所有权，以及 `HistoryCommitter` 对已接纳输出、补充输入和有序落盘的所有权，修复两者的退出顺序。

本修复保留[轮内回复历史修复](../../B_20261203_0854_team-reply-history.md)的分段与内容完整性要求；它不替代该记录，也不改变 IPC 完成确认、持久 Team 恢复或 Gateway 暂停控制的协议。

## 根因与修复决策

1. `StreamResponsePipeline.run` 的 finally 原先先补写成员输出、Goal 正文或 reasoning，再取消 producer。历史写入要求真实落盘回执，慢写入可以使 producer 取消迟迟无法开始。
2. 在途历史写入还受到 accepted-operation 排空屏障保护。消费者被取消时，屏障等待写入后再传播取消；只调整 finally 无法覆盖取消发生在写入中的情况。
3. producer 退出才能关闭所拥有的 adapter 生成器、执行 Team waiter 退订。只要这个 waiter 仍被选中，广播就会持续重试满队列；终态广播完成后才释放轮次，所以不能把 0.1 秒重检查当成总超时。

当前实现：

- 退出处理由一个受屏障保护的清理协程完成：先请求 producer 停止、取消 A2UI 后处理，再等待 producer 退出，随后排空待写历史和已接纳但尚未展示的补充输入。停止接纳后再做末尾补写，保持缓冲的稳定归属。
- 把原有 accepted-operation 屏障提取为 `drain_accepted_operation`。可选的同步取消通知只请求 producer 停止，不取消已接纳的持久化工作；正常返回、写入错误和取消仍按原语义传播。
- `HistoryCommitter` 的记录提交、补充输入边界和批次排空，以及投影层的直接历史写入，都可及时通知 producer。默认调用方不安装通知，控制输入执行沿用原来的静态屏障调用契约。
- `ExecutionDriver.request_stop` 对正在取消的 producer 不再次取消，避免重复取消打断 adapter 已进入的资源清理；`close` 仍等待实际结束。

采用的边界是“输出订阅可以先释放，保存历史的请求仍拥有未完成的写入”。若存储永远不返回，该请求仍可能等待排空；这不再授权已离开的 waiter 持续占住 Team 广播。没有新增无归属的后台保存任务。

## 拒绝的方案

- 直接对历史等待加超时并抛弃写入：线程中的写入无法随协程取消而停止，可能导致半条记录、补充输入丢失或后续写入乱序。
- 仅把 finally 中的 producer.close 前移：遗漏在途 accepted-write 屏障延后取消的路径。
- 仅触发 task.cancel 而不等待实际退出：不能证明 adapter finally 和 waiter 退订已经完成；重复 task.cancel 还可能打断清理。
- 扩大 waiter 队列、丢弃终态、强制停止所有持久 Team：没有解决订阅生命周期，且会改变有效消费者及后台执行的语义。

## 回归证据与适用范围

`test_stream_cleanup_history.py` 从公开 Swarm 流入口验证：

- reasoning、Goal 正文、成员正文的尾部补写，分别覆盖 aclose 与 task.cancel。
- 生产历史写入仍受阻时，producer 已结束、真实 Team waiter 已摘除，满队列终态广播及 admission 释放完成。
- 在补充输入边界或直接 final 写入中取消，仍先停止 producer；写入恢复后内容恰好保存一次，补充输入排在先前 reasoning 之后。
- 重复取消不跳过已接纳写入，也不打断 producer 已进入的清理。

Windows / Python 3.11.15，按当前 uv.lock 创建独立环境；使用产品的 `JIUWENSWARM_DATA_LAYOUT=legacy` 配置隔离测试，避免测试收集进入 Windows profile 迁移权限申请。配置、历史和生命周期文件均在 pytest 临时目录，未访问真实用户会话或真实模型。

验证命令为 `uv run --no-sync python -m pytest <相关测试路径> --asyncio-mode=auto -q -o addopts= -o log_cli=false`。同步到 `b401d0b141` 后，相关回归合计 **539 passed，0 failed / skipped**，耗时 24.82 秒；覆盖新增 9 项以及历史组件、流完成边界、Team 成员历史、SDK 流清理、控制输入、外部 Harness steering、Goal 历史和 A2UI 投影/上下文。不能把本记录当作已完成全仓或 Linux 长稳验收。

## 防错模式与资料同步

请求生产与输出订阅的释放不得串在不可中断的持久化排空之后；屏障保留已接纳工作的同时，要将调用方取消及时通知资源拥有者。对同一个 producer，停止通知和等待退出分开，重复通知不打断已开始的清理。

中英文 `runtime-worker-lifecycle.md` 同步说明退出顺序、历史仍可能等待以及订阅与 Team 执行的生命周期边界。本次不修改主会话协议、持久化格式或现有订阅选择规则。

## 遗留与后续

存储无限阻塞时，保留完整性的保存请求仍可能等待；生产存储可用性不属于本次修复。未执行真实模型、完整 Front/Worker/Gateway 服务链、Linux 长稳或远端 CI；原长稳现场的准确阻塞点仍需现场调用栈确认。
