---
id: B_20261203_2036_worker-send-isolation
title: 隔离 Worker 会话重放与送达确认期间的跨会话发送等待
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/server/worker/dispatcher.py
  - tests/unit_tests/agentserver/test_worker_send_isolation.py
designs: []
design_note: 恢复 bridge 已有的调用方作用域排序契约，属于现有传输链路的小范围缺陷修复，无独立设计文档。
---

# 隔离 Worker 会话重放与送达确认期间的跨会话发送等待

## 现象与影响

长稳现场出现 Team 停止期间 Worker 连续约 114 秒没有向 Gateway 发出保活、推送和其他会话停止结果。
Worker 仍能接收请求，另一会话的停止结果已完成编码，直至 Team 停止末尾才一起送出。
这表明发送链路存在跨会话等待传播；现场日志与堆分配快照支持重放相关路径参与，
但不包含完整协程栈和锁持有者，无法唯一确定首个占锁任务，也不能将整个 114 秒精确归给某个 await。

受控对照进一步证实：同一会话的重放占用 publication lock 时，该会话的新响应先取得
Worker 全局发送锁，再等待 publication lock，导致其他会话响应、server push、保活均在全局锁外排队。
单个 unary 回复等待 Front 的 delivery ACK，也会在这把全局锁内等待并传播阻塞。

## 关联设计与当前契约

- 适用项目规则为根 `AGENTS.md` 与 `jiuwenswarm/AGENTS.md`。
- `WorkerGatewayBridge.publication_lock` 明确要求恢复帧和实时帧仅在解析后的调用方作用域内有序；
  `WorkerEventStore.publication_scope` 解析请求或 server push 的目标作用域。
- `StreamConnection` / `PipeConnection` 负责底层帧写入串行化；业务会话不应重复承担整个连接的写入互斥。
- unary 回复必须保留 delivery ACK 和失败语义，`request.done.delivered` 不能提前宣告成功。
- 当前没有独立的 Worker 跨会话发送 spec。本修复依据以上代码契约、IPC schema 与行为用例，
  不将 Team 自动恢复规约扩展为传输锁规则。

## 根因与修复决策

旧链路为 Runtime 的 `async with send_lock` → bridge 的作用域 publication lock →
IPC 帧写锁 → unary delivery ACK 等待。第一层锁属于整个 Worker，而恢复只应约束目标作用域。
当内层等待变长，外层全局锁将本来局部的等待扩大到所有发送。

仅将 `WorkerDispatcher` 传给虚拟 bridge 的全局 `asyncio.Lock` 替换为可重入的
异步 `nullcontext`，保留 Runtime 原有上下文管理器调用方式。
会话内顺序仍由 bridge 保证，帧完整性仍由 IPC 保证，ACK 仍由各自请求等待。
原生 WebSocket 入口自己创建的发送锁、会话状态、协议、持久化及依赖版本均保持既有行为。

考虑并拒绝的方案：

- 缩短停止或 ACK 超时：只压缩症状窗口，无法阻止跨会话传播，还会改变成功判定。
- 拆除 publication lock：会让同一会话的恢复与新消息交错，破坏恢复顺序。
- 提前报告 unary 成功或丢弃旧帧：会破坏送达确认或恢复语义。
- 增加另一套按会话锁映射：bridge 已有解析目标作用域的锁，额外维护会重复状态和清理责任。
- 修改 Core 的 Team 清理或 Gateway 请求消费循环：属于其他等待来源或后续放大环节，不是本次 Worker 发送隔离的必要改动。

## 回归证据与适用范围

验证环境为 Windows、Python 3.11.15、各分支独立 venv，按各自 `uv.lock` 冻结安装；
使用隔离测试数据与 legacy 布局，未替换为本地 editable core。
比较基线为 develop `52703a080a9160ed61a86614742a90a9c83b0335`，
releases/0.2.10 `618ed00126b33c958fb0bc8b34b0fbd3bb0655ac`。

新增 `test_worker_send_isolation.py` 通过真实 WorkerDispatcher 装配和 bridge，
使用可控连接与无模型 Runtime，覆盖：

1. 同会话重放暂停时，其他会话停止回复、已绑定发送入口的 push、真实保活实现仍能发送；
   恢复后两条重放帧及本会话停止回复保持顺序。
2. unary ACK 尚未返回时，其他输出继续发送；原请求保持未完成。
3. 分别收到成功和失败 ACK 后，`request.done.ok/delivered` 保留正确结果。

两个分支修复前均为上述 3 个用例失败，原因为跨会话发送超时。
修复后上述 3 项均通过，执行部分合计约 30 毫秒，连同测试加载约 2 秒。

本地周边回归包含 Worker IPC/取消/重启、在途流恢复、驻留、问答恢复、保活、背压和 front loopback，
执行命令为激活 venv、设置仓库根 PYTHONPATH 与 legacy 布局后，使用
`python -m pytest -o addopts= --asyncio-mode=auto --tb=short -q` 运行
`test_worker_send_isolation.py`、`test_runtime_worker_phase2.py`、`test_inflight_stream_recovery.py`、
`test_worker_residency.py`、`test_worker_question_recovery.py`、`test_ws_keepalive_task.py`、
`test_ipc_backpressure.py`、`test_front_loopback_ipc.py`，均位于 `tests/unit_tests/agentserver/`。

| 分支 | 首轮完整结果 | 首轮失败项独立复验 | 去重后的结果 |
| --- | --- | --- | --- |
| develop | 328 passed / 3 failed / 3 skipped | 3 passed，196.72 秒 | 331 passed / 3 skipped |
| releases/0.2.10 | 321 passed / 2 failed / 3 skipped | 2 passed，230.64 秒 | 323 passed / 3 skipped |

首轮失败位于真实子进程的 IPC 启动 10 秒门限或重启就绪 15 秒门限；保留首轮失败记录，
独立复验包含完整 180 秒阈值及后续正常请求校验，不将首轮结果表述为全通过。
跳过的 3 项分别涉及 POSIX Unix socket 权限、Unix listener 并发关闭和取消清理。
本次新增测试仅上述 3 项快速回归；既有 60/180 秒测试仅用于本地验收，未修改其代码，
下述负载驱动亦保留在 PR 之外。

另用本地驱动执行真实 StreamConnection TCP loopback：
2000 条帧由真实订阅/重放入口发送，独立 I/O 线程收发并确认 ACK，
业务循环每轮加入 1 毫秒有界调度负载，Runtime 为无模型替身。
使用候选源码的实际发送上下文，未在实验中替换发送锁、延迟 ACK 或阻塞原生写入。

| 分支 | 重放耗时，修复前 / 后 | 其他会话停止回复等待，前 / 后 | 重放期间保活数，前 / 后 |
| --- | --- | --- | --- |
| develop | 6.743 / 6.557 秒 | 6.710 / 0.002 秒 | 0 / 510 |
| releases/0.2.10 | 6.453 / 6.577 秒 | 6.427 / 0.002 秒 | 0 / 510 |

两侧均校验 2000 帧顺序、同会话停止回复位于重放之后、其他 unary 送达成功；
单次原生写入最大耗时均低于 2 毫秒，业务循环持续推进。

这证明该机制和源码修复效果，不等价于原 Linux 环境、真实模型及完整长稳复跑；
未验证安装 wheel、生产发布或远端 CI。原现场首次占锁任务及完整 114 秒的分段耗时仍需协程级采样确认。

## 防错模式与资料同步

发送等待按资源所有者分层：会话恢复顺序在 bridge 处理，帧互斥在 IPC 处理，
送达确认只等待所属请求。新增行为测试保护这些已有边界，本次不扩展为全仓通用规则。
同步本修复记录及自动索引，无公共 API 或配置文档变更。

## 遗留与后续

本修复不缩短 Team 自身的成员清理，也不消除物理 IPC 或 Gateway 真正停止接收时的公共传输背压。
真实模型长稳验收与原现场协程持有者采样属于后续验证，不能由本次受控对照替代。
