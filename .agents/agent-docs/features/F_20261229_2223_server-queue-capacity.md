---
id: F_20261229_2223_server-queue-capacity
title: AgentServer 分层扩大请求与转发队列容量
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/server
files:
  - jiuwenswarm/server/front/admission.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/gateway_push/http_hub.py
designs: []
design_note: 按已确认的发布分支容量调整方案修改默认值，无独立设计。
---

# AgentServer 分层扩大请求与转发队列容量

为减少冷启动和流式输出突发时的拒绝，Front 与 Worker 启动等待上限从 32 提至 256，
Supervisor 普通在途请求和 Worker 普通活跃调度上限从 256 提至 1024。
保留 2048 条记录的总预算，给等待交互或完成确认的记录留出空间。
Gateway 转发队列从 256 提至 2048，HTTP 每个订阅者从 256 提至 512，满时仍淘汰最旧帧。

IPC 接收窗口受对端协商限制，维持 256。字节预算、取消预留、超时和失败语义均不变。
详见 [准入与流控](../specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md)
和[完成确认](../specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md)。

## 验证

Windows、项目 .venv Python 3.11.15，在 39953e3398 上应用本次修改后，
定向 pytest 覆盖启动溢出、数量和字节拒绝、饱和时取消、TCP 与命名管道转发失败后恢复。
9 项通过，Unix 套接字用例跳过。另核对启动默认值及 HTTP 连续推送 513 帧后按序保留最后 512 帧。
未做真实模型负载压测。大消息仍可能先触发字节限制，实际并发能力受宿主资源影响。
