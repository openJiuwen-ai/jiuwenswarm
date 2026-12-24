---
id: B_20261224_0934_worker-failure-codes
title: 保留 Worker 请求失败原码并区分进程退出与 IPC 中断
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - agent-server
  - worker-dispatch
  - web-ui
files:
  - jiuwenswarm/server/ipc/protocol.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/worker/service.py
  - jiuwenswarm/server/worker/signals.py
  - jiuwenswarm/channels/web/frontend/src/services/workerErrors.ts
  - tests/unit_tests/agentserver/test_inflight_stream_recovery.py
  - tests/unit_tests/agentserver/test_ipc_backpressure.py
  - tests/unit_tests/agentserver/test_worker_failure_history.py
designs: []
design_note: 沿用现有完成帧和 E2A 错误信封，补充可选错误码及其消费规则。
---

# 保留 Worker 请求失败原码并区分进程退出与 IPC 中断

## 现象与根因

Worker 的失败完成帧和流完成记录只保存错误文本与交付标志。Front 对缺码的失败、
连接中断和续流失败都使用 `WORKER_CLOSED`，导致 Worker 仍可接收请求时客户端也会收到进程关闭提示。

## 修复与兼容

- Worker 在初始化、接纳和执行阶段保留异常原码。失败完成帧与重放记录带同一错误码，
  旧帧缺码时使用 `REQUEST_FAILED`。已交付结果不再补发。
- Front 按进程退出证据、看门狗判定、IPC 状态和续流结果分别编码。只为 Front 检测到的
  用户回合中断补写历史，排除 Worker 已返回的普通请求失败。Web 根据错误码区分提示与恢复行为。
- [完成帧规约](../../../../specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md)
  中的确认、回收和不重派约束保持不变。

## 回归证据

Windows 真实驻留 Worker 加测试业务处理器验证了历史恢复异常 `HISTORY_RESTORE_LIMIT`、
重复接纳 `DUPLICATE_REQUEST` 及同进程断连 `IPC_DISCONNECTED`。原流在连接换代后仅执行一次。
`test_ipc_backpressure.py` 覆盖心跳丢失、业务循环持续卡住和异常退出。
`test_inflight_stream_recovery.py` 覆盖错误重放、旧帧缺码、已交付结果和恢复失败。
