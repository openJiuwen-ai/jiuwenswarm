---
id: S_02_stream-completion-retention
title: 驻留 Worker 流完成确认与恢复记录回收
type: S
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/server/ipc
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/server/ipc/protocol.py
  - jiuwenswarm/server/ipc/stream.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/worker/service.py
---

# 驻留 Worker 流完成确认与恢复记录回收

最近修订：2026-12-24。适用于当前 Front 与 Worker 的内部 IPC；对外 E2A 形态不变。
修复背景见 [#7768 修复记录](../../../../bugfix/jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md)。

## 记录生命周期

- SC-01：通过 WorkerDispatcher 接纳的流请求设置 `awaiting_completion_ack`。处理函数返回、
  业务终态和 IPC 写入完成都不能单独解除该保留标记；内部事件记录和普通单次查询不设置此标记。
- SC-02：`WorkerEventStore.finish()` 只回收未活跃、未处理中、无待答交互且无需完成确认的记录。
  记录回收目标 512、普通请求接纳上限 2048 以及现有事件/字节回放上限继续生效；资源不足时明确拒绝接纳。
  取消请求另有 8 个受限记录名额，避免普通保留记录满载阻止用户停止；总记录不超过 2056。
- SC-03：重连按原 `dispatch_id`、请求作用域、Worker 实例和回放游标恢复输出与完成结果。
  不重复调用 Runtime、模型或工具。不匹配、未知请求和回放过期继续使用原失败路径。

## 完成确认协议

| 方向 | kind 与必要字段 | 语义 |
| --- | --- | --- |
| Worker → Front | `request.done`，附 `completion_ack_required=true`、`worker_instance` | 该流的完成结果需要回收确认 |
| Front → Worker | `request.done.ack`，携带 `dispatch_id`、当前 `generation`、`worker_instance` | Front 已消费该完成结果，Worker 可解除记录保留 |
| Worker → Front | `request.done.ack`，相同身份字段，附 `acknowledged=true` | 回收确认已处理，Front 可删除确认重试项 |
| Front → Worker | `execution.retention`，当前代次/Worker 实例及 `dispatch_ids` | 重连时声明仍由 Front 持有的流与完成确认 |

- SC-04：Front 在同一转发队列中的前序输出处理完成、完成结果交给原请求等待者之后才发回收确认。
  请求已经在 Front 终态失败或等待者已退出时，按 SC-10 独立确认回收，不再等待成功投递。
  无 `completion_ack_required` 的已有 `request.done` 保持原行为；单次查询不增加确认流量。
- SC-05：Worker 校验 IPC 代次和 Worker 实例。尚未产生完成结果时不解除保留。
  记录已经回收时仍确认重复回收请求，确保确认响应丢失后可以幂等重试。
- SC-06：Front 收到当前代次、当前 Worker 实例的 `acknowledged=true` 才删除重试项。
  本地 `send()` 成功不足以证明对端已消费。重连相同 Worker 时补发尚未确认的回收请求；
  没有在途业务流时也执行补发；Worker 实例更换时丢弃旧实例的回收请求。
- SC-07：每次建立连接时，Front 声明仍待恢复的流和待确认的完成结果。Worker 解除旧代次中
  不再被持有记录的保留标记，支持 Front 重启和放弃请求后的回收；不停止仍在执行的业务，
  不解除本代次新接纳请求的保留标记，避免连接建立与新请求并发造成提前清理。
  缺少 Worker 实例身份时不发送无法校验的保留集合，沿用旧对端握手且不声明原流恢复能力。

- SC-08：Worker 的完成确认回复由当前 IPC 连接及代次拥有的单一后台发送任务处理，接收循环只登记回复，
  不等待写锁或传输 drain。同一 dispatch_id 的待发及正在发送回复合并，最多保留 2048 个不同回复，
  与现有记录接纳上限一致。队列、发送任务、写入计时及关闭均属于连接的独立 I/O 循环，
  不为每个确认另建任务；只将失败结果线程安全地通知会话所属循环。
  实际写入最多等待 5 秒，等待对端业务容量及共享业务写锁不计入传输写入超时。
  容量等待另受 [S_01 的 S-IPC-07](S_01_control-thread-isolation.md) 约束，不允许无限等待消费进展。
- SC-09：回复实际写入超时、失败或队列溢出均结束当前 IPC 会话，沿用现有断连处理；驻留模式保留已接纳业务，
  Front 在重连后按 SC-06 重试。会话退出、代次退役和 Worker drain 均清理旧发送任务与待发回复，
  不把旧代次回复发送到新连接。正常关闭先限时排空回复，避免取消本机管道写入导致 `shutdown.done`
  之前管道关闭；等待计入 drain 的既有超时预算，外部取消也必须完成任务清理。
  这不改变 Front-attached 模式既有的断连关闭策略。
  完成确认回复只能刷新传输活性，不证明业务循环已恢复；I/O 快照和 Supervisor 消费帧时均不能用它更新业务 beat。

- SC-10：`request.done` 与前序输出共享接收窗口并按序等待转发。
  已失败或无等待者的请求收到完成结果时独立登记回收确认，不将完成结果继续排入 Gateway 转发队列。
  连接只有一个合并发送任务，不在 IPC 接收循环中等待发送容量或写锁；实际传输仍归连接 I/O 循环。
  未收到 Worker 确认时每秒补发，健康 IPC 无需重连即可回收；重复通知合并为同一 dispatch_id 的待确认项。
  接收及确认均校验当前整数代次与 Worker 实例，旧连接发送任务随连接退役清理；同一 Worker 重连继续补发，
  更换实例丢弃旧确认。不把转发失败改写为成功，不提前回收尚未完成的执行，也不重派 Runtime 请求。

- SC-11：失败的 `request.done` 可携带 `code`，与 `error`、`delivered` 一同保存并按原值重放。
  Worker 优先传递异常的 `code` 或 `error_code`。Front 只为未交付的失败补发一次错误，
  旧完成帧缺码时使用 `REQUEST_FAILED`。仅凭失败完成帧不能判定 Worker 已退出。
  若原流无法恢复，Front 返回 `STREAM_RECOVERY_FAILED`，不重派请求。确认和回收规则不变。

## 限制与验证入口

本规约只保证已接纳且仍在回放窗口内的原流恢复；不将未知请求自动重新执行，不覆盖 Worker
进程更换、持久化恢复、IPC 消费延迟或换代失败自愈。

回归入口为 `tests/unit_tests/agentserver/test_inflight_stream_recovery.py`：记录回收压力、
完成确认丢失、代次/实例隔离、幂等回收及真实 Worker 同进程续流；相邻测试覆盖转发与既有回放边界。

`tests/unit_tests/agentserver/test_worker_completion_replies.py` 覆盖真实 TCP 写入背压下的 ACK、取消、关闭消费，
以及重复确认合并、队列上限、发送超时/失败和代次退役清理。

`test_supervisor_forwarding.py` 覆盖失败后的独立回收、健康连接重试、容量等待不阻塞接收、顺序成功确认及发送任务清理。
`test_inflight_stream_recovery.py` 验证 TCP/本机 IPC 下 20、50 个会话的按序交付、异常释放和快照，
以及 Gateway 阻塞时 2048 个已放弃等待的请求完成后，Worker 回收记录并在原连接上继续接纳请求。
