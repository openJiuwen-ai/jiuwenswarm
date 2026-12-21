---
id: B_20261214_1425_session-burst-backpressure
title: 多会话冷恢复与响应转发突发拥塞
type: B
author: douran
author_email: douran1@huawei.com
modules:
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/server/ipc
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/runtime/session/recovery_budget.py
  - jiuwenswarm/server/ipc/stream.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - tests/unit_tests/test_context_recovery_queue.py
  - tests/unit_tests/test_session_history_prefetch.py
  - tests/unit_tests/agentserver/test_inflight_stream_recovery.py
  - tests/unit_tests/agentserver/test_ipc_control_isolation.py
  - tests/unit_tests/agentserver/test_supervisor_forwarding.py
  - tests/unit_tests/agentserver/test_runtime_worker_phase2.py
  - tests/unit_tests/agentserver/test_worker_loop_liveness.py
  - tests/unit_tests/agentserver/test_worker_recovery.py
  - tests/unit_tests/agentserver/test_worker_residency.py
  - tests/unit_tests/agentserver/test_worker_process_identity.py
  - tests/unit_tests/agentserver/test_worker_shutdown_deadline.py
  - tests/unit_tests/agentserver/test_worker_start_identity.py
  - tests/unit_tests/observability/runtime_trace/test_runtime_supervisor_events.py
designs: []
design_note: 复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。
---

# 多会话冷恢复与响应转发突发拥塞

## 现象与根因

Worker 在 Runtime 就绪前暂存已登记的普通请求。原有 32 条启动等待限制会在第 33 条请求时
返回 `worker queue is full`。等待中的请求已经占用 Worker 的 256 个普通调度名额，移除重复限制，
保留取消、就绪后执行、启动失败和关闭清理。

冷恢复的两路并发名额被占用后，原有 16 个等待名额令第 19 个同时进入的恢复任务立即得到
`Context recovery queue is full`。保留跨事件循环 FIFO、两路并发、60 秒等待超时及取消交接，
移除固定等待人数检查。等待者仍持有其调用上下文，内部任务不一定经过 Front 的请求预算。

Front 从 IPC 取出帧就归还额度，随后在转发队列上另算 JSON 大小。Gateway 短暂停顿时，Worker
仍可继续发送，导致共享转发队列触发 `Gateway forwarding queue is full`。直接在接收循环等待
Gateway 会拖住快照。实测直接写入阻塞时，后续 AGENT_READY 也无法推进。保留异步发送，转发项携带
IPC 已知的帧长度，由原连接在处理完成后归还额度，避免重新编码和第二次容量拒绝。
快照和完成确认回复与关闭回执共用现有预留，反方向的取消与关闭请求仍有独立预留。

## 契约与验证

`test_runtime_worker_phase2.py` 验证启动期 256 个普通请求等待、第 257 个被调度上限拒绝，
取消 1 个后其余 255 个各执行一次。初始化失败时，已等待和后续请求均收到原始错误。

见 [IPC 接收窗口](../../../../specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md)
及[完成确认](../../../../specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md)。
Front 只发布已协商 `receive-credits-v1` 的业务连接，删除旧连接的第二套转发限制和失败分支。
保留常驻 Worker 的身份校验和安全退役，线协议与回放顺序不变。

Windows 受控实验使用真实 IPC、WorkerDispatcher 和 GatewayBridge，模拟 Runtime 与 Gateway。
阻塞发送 1 秒，每会话发送 20 帧，TCP 和 Windows Pipe 的 20、50 会话都按序收齐，
待回收完成确认归零。两种传输均完成 18 个 4 MiB 帧的顺序发送并恢复完整窗口。
50 个恢复任务验证两路执行和 FIFO 等待。以上未覆盖真实模型吞吐、长时间内存峰值或桌面 UI。

持续无法写入仍可能触发转发超时，取消回执仍依赖物理连接恢复。监测等待任务占用及发送预算，
不能由短时突发验证推断持续过载也可无损接纳。
