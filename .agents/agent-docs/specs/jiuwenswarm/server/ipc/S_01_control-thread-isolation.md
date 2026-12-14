---
id: S_01_control-thread-isolation
title: IPC 控制流线程隔离与业务接收容量
type: S
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/server/ipc
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/supervisor
files:
  - jiuwenswarm/server/ipc/flow_control.py
  - jiuwenswarm/server/ipc/send_budget.py
  - jiuwenswarm/server/ipc/stream.py
  - jiuwenswarm/server/ipc/loopback.py
  - jiuwenswarm/server/worker/gateway_bridge.py
  - jiuwenswarm/server/worker/stub.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
---

# IPC 控制流线程隔离与业务接收容量

最近修订日期：2026-12-04。

## 范围与职责

Front 与 Worker 各自拥有进程级 `runtime-ipc-loop`。socket 收发、管道收发调度、心跳定时发送、主动探测状态与响应、
接收容量协商、投递 ACK 消费、完成确认回复的队列/发送/计时/清理均由该循环驱动；
管道原生阻塞调用另用连接专属读写执行器。流完成确认和记录回收状态仍由各自业务循环管理，
触发的回复传输遵循 [S_02_stream-completion-retention](S_02_stream-completion-retention.md)。
Runtime 执行、事件存储、Gateway WebSocket 转发、readiness 应用及监督恢复决策仍归各自业务循环。

平台选择沿用 `runtime_ipc_mode()`：Windows resident 用命名管道，普通 POSIX resident 用 Unix socket，
鸿蒙默认 Front-owned `127.0.0.1:0` loopback。鸿蒙一次性凭据认证完成后才能启动持续读取，
不得让认证读取与业务读取同时消费一个 StreamReader。
认证方通过公开的 `start_reading()` 在连接所属 I/O 循环启动读取，不跨模块调用私有读启动方法。
进程出生身份、受限 `/proc` 回退和退出前身份复核遵循
[S_01_process-identity](../../common/S_01_process-identity.md)。

## 不变量

- **S-IPC-01**：业务循环停顿、业务写锁等待及接收缓冲满载均不能暂停控制帧消费或心跳定时器。
  生产连接从 HELLO 发送或首次接收开始持续读取；循环归属在连接生命期内不变。
- **S-IPC-02**：接收业务缓冲仍限制为 256 条、64 MiB；帧仍限制为 32 MiB 正文。
  已协商的发送方必须先取得条数和字节容量，再写入完整业务帧；无容量时异步等待，不能持有 IPC 写锁。
  取消等待不消耗容量，连接关闭和读失败必须唤醒等待者。协议越界仍以 IpcError 拒绝。
  取得容量并开始原生写入后，写失败、drain 失败、写入超时或取消都退役当前连接；
  不在结果不确定时本地返还额度，避免对端随后消费同一帧再次授权形成双重返还。新连接重新协商容量。
- **S-IPC-03**：`heartbeat`、`wire.ack`、`ipc.flow` 不消耗业务接收容量，不进入 Runtime 消费队列。
  管道回应写入不能阻塞原生读线程；原生写互斥仍防止帧字节交错，控制写队列有界。
- **S-IPC-04**：每个 ACK 仅匹配同一 wire_id、generation；重复、过期和错误代 ACK 不得改变投递结果。
  ACK 注册表受线程锁保护，投递标记为有界线程安全事件；只有 critical Future 的完成回到其所属循环。
  非 critical 流 ACK 在 I/O 循环消费，不为每条 ACK 排队一个业务循环回调。
  开启投递诊断时，异常/critical ACK 日志通过最多 128 条记录和一个待执行通知合并交给业务循环；
  溢出仅累计诊断丢弃数，不改变投递结果。不得在 I/O 线程或持有 ACK 锁时调用同步日志处理器。
- **S-IPC-05**：Front 将 `wire` 和 `request.done` 的接收额度保留到异步转发结束。
  未入队的帧在处理结束时释放，已入队的帧由发送者或断连清理路径释放。每帧仅向原连接归还一次。
  其余业务帧在 IPC 取出时归还额度。释放额度不证明 Gateway 投递成功；
  `wire.ack.delivered`、critical 回复失败和 `request.done.delivered` 保留原语义。
- **S-IPC-06**：关闭连接令其定时器退出，并唤醒读取和容量等待；旧连接的协商、ACK 和控制写状态不得带入下一代。
  容量协商失败或取消时必须关闭连接并清理当前引用，协商成功后才发布为已验证连接；
  已验证的进程身份保留供既有退出核验使用。
- **S-IPC-07**：容量等待由 I/O 循环计时。持续 180 秒未取得对端消费进展时关闭当前连接；
  单次业务发送自首次容量检查起最多等待 600 秒，预算在写锁后的容量重新竞争之间保持，不因零星授权无限延期。
  只有正条数或正字节的 `credit` 更新消费进展；心跳、ACK、零容量授权不能延长无进展期限。
  新的阻塞等待从当前时刻开始计时，连接此前空闲不消耗该期限。超时前再次检查容量、关闭和进展状态。
  超时唤醒所有容量等待者并沿正常断连路径释放调用方可能持有的业务发布锁；
  不将驻留 Worker 的可回放输出改写为 Runtime 执行失败。Front-attached 仍遵循断连退出语义。
  I/O 退役路径不得等待同步日志处理器；失败原因由业务循环的接收异常报告。
- **S-IPC-08**：每条物理连接的普通待发限制为 256 个发送者、64 MiB 编码帧权重；
  取消/关闭另有 8 个发送者、1 MiB 的受限预算。先取得数量和字节准入再编码、等待容量及写锁，
  不建立无限等待本地预算的队列。大小测量逐段处理 JSON，不保留另一份完整 JSON 字符串或字节帧。
  本地预算不足抛出 `IpcSendBusy`，表示该帧没有写入；取消、编码异常、发送失败和连接关闭均释放预算。
  这些是待发数据的权重与数量限制，不是整个进程 RSS 或上游任意任务创建的内存保证。
- **S-IPC-09**：在既有接收窗口中为 `cancel`、`request(chat.cancel)`、`shutdown` 和 `shutdown.done`
  预留容量。普通发送保留 `min(8, messages//2)` 条及 `min(1 MiB, bytes//4)` 字节，
  默认普通帧最多占用 248 条、63 MiB；小窗口按比例缩减，单条窗口无条数预留。
  取消/关闭仍消费同一有界窗口，不能无限绕过容量；发送者持有写锁时仍须复核剩余容量。
  不增加线协议字段、不改变 v1 容量协商，旧发送方的兼容接收上限仍为 256 条、64 MiB。
  接收保持 FIFO，避免取消越过尚未登记的原请求。取消实际由 Worker 业务循环执行，
  不承诺业务循环自身卡住时取消立即生效。普通查询请求不占用取消预留。
  Worker 发往 Front 的 `execution.snapshot` 和带 `acknowledged=true` 的完成确认回复由 Front 直接消费，
  与 `shutdown.done` 共用该方向的预留容量。Front 发往 Worker 的取消和关闭使用反方向的独立窗口。
  此例外只涉及接收窗口，不扩大本地发送预算，也不适用于 `request.done`。
- **S-IPC-10**：Front 在历史读取、IPC 等待和恢复状态登记前，限制普通请求为 256 个、
  64 MiB JSON payload 权重，直到调用结束或取消；`chat.cancel` 独立限制为 8 个、1 MiB。
  Front 入口或请求传输的本地准入拒绝使用 `RUNTIME_QUEUE_FULL`，不创建 Worker 崩溃历史、
  不关闭健康 IPC，不将已知未写入误判为不确定投递或启动原流恢复。
  Worker 已入 journal 的可回放输出若被本地发送准入拒绝，须退役该连接并沿原流回放恢复，
  不能在健康连接上静默丢帧；换代、回放过期等既有恢复边界仍然有效。
  Worker 为取消额外保留 8 个活跃调度和 8 个记录名额，普通 256/2048 限制及原身份校验不放宽。

## 容量协商与兼容

Worker HELLO 通过 `ipc_flow_control: receive-credits-v1` 声明支持。
Worker 暂缓 HELLO 后的业务输出。Front I/O 读取 HELLO 后直接发送 `ipc.flow` 的 `open`，无需等待业务循环；
容量协商不授予执行或终止权限。Supervisor 完成既有身份与部署校验后，调用 `enable_flow_control()` 等待协商完成。
对端接收后发送有序 `ready` 标记，两端分别发放 `credit`。每个窗口同时声明 `messages` 与 `bytes`。
`ready` 之前的旧业务帧仍计入本端初始可用容量；标记之后的业务帧必须持有接收容量。
发送方在持有写锁后再次检查容量，防止等待写锁时发生协商切换而漏记帧。

窗口与状态绑定物理连接。非法阶段、非整数/负容量、过量授权、超过接收容量及过大窗口均拒绝。
Front 在身份校验后要求 Worker 的 HELLO 声明 `receive-credits-v1`。缺失、未知或协商失败时关闭连接，
不发布业务连接。常驻 Worker 的身份校验和安全退役沿用原流程。底层 Worker 仍可按旧 Front 的
首个 attach、启动许可、请求或心跳帧选择 legacy 模式，不用超时推断对端版本。
legacy 模式保留原有 0.5 秒有界积压失败策略，不升级分支既有协议版本。

## 活性、恢复与限制

I/O 循环记录最近入站时间及业务 beat；控制容量帧和 ACK 不构成业务循环恢复证据。
I/O 线程产生的完成确认回复在接收快照和 Supervisor 消费入口均不更新业务 beat。
已收到明确 `loop_beat_age` 后，缓存业务帧、无业务节拍的 ping 都不能覆盖该报告、刷新业务活性或清空停顿归属；
新的明确节拍报告才能证明恢复。尚未提供明确节拍的旧 Worker 保留业务帧及带 PID 的 legacy pong 活性兼容。
该规则同时应用于 I/O 快照和 Supervisor 消费入口，并随新连接重置。
Supervisor 从快照采样状态并保留原 30 秒通信超时与 180 秒持续业务停顿恢复策略。
容量等待保护独立于这些活性判据，覆盖事件循环仍可调度、具体业务消费者却没有进展的情况。
转发中的帧计入 IPC 条数及字节窗口，异步发送队列不另设容量阈值。
Gateway 转发保留 10 秒超时。容量等待不计入完成回复的 5 秒原生写入上限。
非关闭、非换代期间的心跳发送错误必须被观察并记录原因，由既有监督策略处理传输失败。
管道控制写积压错误包含待写数、上限及帧 kind，并由连接诊断暴露计数；原生写入/关闭错误也保留诊断字段。
这些 I/O 错误路径不调用同步日志处理器；错误由业务循环观察，不能为诊断重新引入 I/O 与业务日志锁依赖。
I/O 心跳不能使业务执行自动续跑，也不能解决整个进程不能调度 Python 线程、GIL 长期占用或真实链路不通。

鸿蒙 Front EOF 后 attached Worker 仍排水退出；普通 resident Worker 的 Front 重连及同 PID 复用不变。
日志目录和失败诊断不参与 IPC 地址选择，继续沿用 `JIUWEN_WORKER_LOG_DIR` 和
`JIUWEN_WORKER_DIAGNOSTIC_PATH` 的既有路径与轮转行为。

验证入口为 `test_ipc_control_isolation.py`、`test_stream_heartbeat.py`、`test_ipc_receive_recovery.py`、
`test_front_loopback_ipc.py` 与 `test_worker_process_identity.py`。
真实 Worker 线程归属回归使用 `fixtures/ipc_thread_probe.py` 记录并断言控制流的实际线程及事件循环，
同时验证业务状态处理仍归业务线程。与 Worker 替换交叉的回归入口为
`test_worker_identity_replacement.py` 与 `test_worker_runtime_ownership.py`，覆盖旧连接关闭、
新连接协商、进程身份及 lifetime lease 的接管边界。

`test_ipc_send_admission.py` 覆盖待发数量/字节、本地拒绝与不确定投递区分、预算释放、
双重满载下的取消名额、条数/字节窗口预留与 FIFO，以及真实 Worker 发送预算拒绝后的原流单次恢复。
