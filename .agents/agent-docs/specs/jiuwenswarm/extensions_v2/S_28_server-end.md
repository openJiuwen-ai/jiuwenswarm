---
id: S_28_server-end
title: Worker Server 结束事件
type: S
author: y00841611
author_email: yangweimin5@huawei.com
modules: [extension-runtime, agent-runtime]
files: [jiuwenswarm/extensions_v2/event_types/server_end.py, jiuwenswarm/extensions_v2/assembly.py, jiuwenswarm/server/worker/runtime_host.py]
---

# Worker Server 结束事件

最近一次修订日期：2026-12-29。

- AgentServer 域系统插件可通过 `register_event_handler("server.end", handler, {}, "user")` 订阅。
- 输入为 `ServerEndInput(reason="worker_exit")`；CORE 返回 `ServerEndOutput(completed=True)`。
- `event_types/server_end.py` 定义输入、输出、匹配、校验和默认 CORE，并登记事件类型。
- Worker 调用 `assembly.shutdown_extensions()`。该入口构造事件并显式传入 `reason="worker_exit"`，
  在撤回 Runner 总线、撤销包和处理器之前触发并等待事件。处理器通过
  `await next_handler(event)` 延续事件链，沿用 EventBus 的异常隔离及调用归属语义。
- 通知属于常驻 Worker 的实际关闭，Gateway 断连及保留 Worker 的退出方式不触发。
- Worker 即使在前置清理或 `server.stop()` 中失败，也尝试通知扩展并释放自身 Local 所有权；
  通知及退出等待受既有 Worker 总关闭时限约束，不保证强制终止时能执行处理器。
- 插件清理须可重入。`completed=True` 只是事件链的 CORE 回执；资源清理成功还需依赖各自的
  关闭结果，不能替代 LocalService 实例确认和实际进程退出。
- Worker 强停已就绪的托管 Local 或 Supervisor 强制回收进程树时，先记录专属 Home、进程归属、
  Worker 代次和实例 nonce。确认进程退出后，持有服务锁复核同一实例，仅将仍为 `ready` 的回执
  标为 `failed`，记录原因及 `pending=["shutdown_incomplete"]`，再移除 `service.json` 与
  `worker-session.json`。保留 Local 自己写出的终态和未完成项。身份不符或未取得服务锁时禁止改写和删除。
  运行记录不提供结束进程的权限。受管扫描和 Portal 辅助进程的回收独立于文件清理结果。
