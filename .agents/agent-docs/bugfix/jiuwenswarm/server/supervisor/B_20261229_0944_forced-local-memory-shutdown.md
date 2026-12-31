---
id: B_20261229_0944_forced-local-memory-shutdown
title: 强制结束托管 Local 后清理运行记录并标记关停失败
type: B
author: y00841611
author_email: yangweimin5@huawei.com
modules: [agent-server, agent-runtime]
files:
  - jiuwenswarm/server/memory_shutdown.py
  - jiuwenswarm/server/runtime/memory_local_service.py
  - jiuwenswarm/server/supervisor/resident_lifecycle.py
  - tests/unit_tests/agentserver/memory/test_forced_shutdown_records.py
  - tests/integration/test_local_memory_forced_shutdown.py
designs: []
design_note: 修复现有 Worker 托管 Local 的强退回执和运行记录，沿用既有生命周期协议，无独立设计。
---

# 强制结束托管 Local 后清理运行记录并标记关停失败

## 故障与原因

Windows 下 Worker 强停 Local 或 Supervisor 在等待关停确认超时后结束 Worker 进程树，
都能中断 Local 自身的退出清理。旧进程和监听端口已经消失，服务发现文件与启动票据仍存在，
最后一份回执仍为 `ready`。仅凭这些文件无法确定哪个分支触发了强停，也无法确定业务清理的阻塞点。

## 处理

强停入口复用 `server/memory_shutdown.py`。初版在强停前持启动锁改写回执，Local 写终态使用服务锁，
二者仍可能互相覆盖。修复后，强停前仅保存实例身份和失败原因。确认进程退出并取得服务锁后，
复核专属 Home、两端 PID、代次和 nonce，仅将同代 `ready` 原子替换为 `failed`，再清理发现文件和票据。
保留 Local 自己写出的终态及未完成项。强杀阶段不加载 Memory 模型依赖。

Supervisor 在发送关停请求前记录直属 Local 的身份，超时后重新枚举并验证当前进程树。
已撤下发现文件时，通过直属子进程参数、Worker 票据和同代回执识别实例。Worker 启动调用尚未返回时也可使用此路径。
Worker 先通知关停，再尝试暂停已确认的 Local，枚举同目录扫描和 Portal 子进程，使用原有句柄结束 Local。
文件错误不会跳过辅助进程回收。异步关停将进程枚举、等待和文件重试移至线程执行。

Windows 前端重连超时时，`TerminateProcess` 只终止驻留 Worker。Supervisor 在确认 Worker 身份和空闲租约后
记录直属 Local 的身份，发出终止请求前再次核对空闲租约。确认 Worker 退出后，在原有时限内等待 Local
检测到归属锁释放并自行关闭。若 Local 仍未退出，再核对进程创建时间、父进程、启动参数和目录，
回收受管辅助进程及 Local，确认退出后按同一规则核对回执并清理运行记录。

## 验证

Windows 命名管道测试中，修复前驻留 Worker 退出函数已返回成功，Local 仍存活且回执为 `ready`。
修复后，能自行退出的 Local 保留 `closed`，模拟卡住的 Local 经强停后回执为 `failed`。
两种情况均验证了进程退出、端口关闭、服务锁与归属锁释放、发现文件和票据清理，卡住场景另验证扫描和 Portal 进程已退出。

在 Windows 隔离数据目录使用真实 Local 子进程与离线配置，分别触发 Worker 主动强停、
关闭等待超时、取消关停任务和 Supervisor 超时。最后一项使用真实 Worker 启动入口和 IPC，
通过延迟测试 Worker 就绪来触发超时。四项均独立核对 PID、端口、两把锁、同代失败回执、
两份运行记录及持久文件。原目录重启后，代次和 nonce 均变化，正常关闭写入 `closed`。
单测覆盖身份不符、替换实例、文件占用、重复调用和保留已有终态。
同一目录连续九次强退后一次正常退出，九份失败回执和最后一份正常回执均对应各自的实例。
另用后台扫描与 Portal 辅助进程模拟在途任务，退出后复查已记录的后代进程，均已退出。
Work、Code、Team 的正常关停测试通过真实本地 HTTP 校验召回、提交和已持久化的操作记录。
未验证安装包的托盘交互及真实模型在途写入。

### 并发修复复测

本轮 Windows 定向回归通过 206 项，跳过 3 项 POSIX 专属用例。除原有四条路径外，新增四个强停场景，
分别覆盖启动调用尚未返回、启动锁被占用且扫描和 Portal 任务运行中、发现文件已撤下、
Worker 结束 Local 后未及清理即被 Supervisor 强停。辅助任务使用真实子进程和离线等待脚本。
八个场景均核对同代失败回执、运行记录、端口、锁和进程。三种 Supervisor 场景均在同一目录重新启动，
验证新实例正常关闭。另有单测覆盖关停期间写入终态、服务锁占用、强停失败恢复、异步关停线程与替换实例保护。

另将 agent-memory 提交 `5c44535e` 导出到独立虚拟环境，复测 35 项核心用例全部通过，含上述八个强停场景。
单独安装分支锁定的 PyPI 发行包 JiuwenMemory 0.2.2 后，
包内未找到 `jiuwen_memory_entry.local`。发布验证需核对安装包实际使用的 Memory 构建。
