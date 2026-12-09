---
id: B_20261204_1057_control-thread-isolation
title: 业务阻塞下 ACK 积压和 IPC 心跳隔离补全
type: B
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
  - jiuwenswarm/server/worker/service.py
  - jiuwenswarm/server/worker/stub.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/supervisor/resident_lifecycle.py
  - jiuwenswarm/server/ipc/protocol.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/worker/event_store.py
  - tests/unit_tests/agentserver/test_worker_completion_replies.py
  - tests/unit_tests/agentserver/test_worker_identity_replacement.py
  - tests/unit_tests/agentserver/test_inflight_stream_recovery.py
  - tests/unit_tests/agentserver/test_worker_process_identity.py
  - tests/unit_tests/agentserver/test_ipc_control_isolation.py
  - tests/unit_tests/agentserver/test_ipc_send_admission.py
  - tests/unit_tests/agentserver/test_exception_logging_worker.py
  - tests/unit_tests/agentserver/test_debug_worker_shutdown_budget.py
  - tests/unit_tests/test_agentos_file_api_iam.py
  - tests/unit_tests/agentserver/fixtures/diagnostic_worker.py
  - tests/unit_tests/agentserver/fixtures/ipc_thread_probe.py
designs: []
design_note: 用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。
---

# 业务阻塞下 ACK 积压和 IPC 心跳隔离补全

## 现象、根因与历史边界

2026-12-03 长稳资料出现接收积压达到 256 条后的 IPC 断连，绝大多数触发帧为 `wire.ack`。
资料缺少现场加载代码的精确 SHA，不能把本地对照扩大为该现场唯一根因证明。

[!9604](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/9604) 已将 socket 连接、鉴权、
读取、整帧写入和 pong 放入 IPC 循环，但 ACK 仍由 Worker 业务循环的 dispatcher 消费。
Front 定时 ping 与主动探测状态仍由主循环调度。业务缓冲满后，读取只等待 0.5 秒，随后失败并停止后续心跳读取。
因此线程隔离没有覆盖控制帧消费及满载时的双向背压。

[B_20261110_1042_issue6191-ipc-recovery](B_20261110_1042_issue6191-ipc-recovery.md)
的 0.5 秒突发吸收和当时验证事实继续保留；本次只在双方支持容量协商时替代其持续超载失败策略，
原有就绪、重连预算及旧对端兼容决定不变。当前契约见
[S_01_control-thread-isolation](../../../../specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md)。

## 修复决定

采用原有 IPC 循环统一处理 pipe/socket 控制流，业务状态仍在业务循环。
ACK 注册与移除使用线程锁；投递标记用 Event，critical Future 通过所属循环完成。
定时 ping、主动探测锁/超时/写任务和 pong 均归 I/O 循环；定时 ping 与 pong 不等待业务写锁；管道原生写依然串行，原生读取不等待控制写完成。

接收缓冲继续为 256 条、64 MiB，通过条数/字节容量约束发送方，满载时等待容量而非停止读取。
HELLO 可选能力和有序协商标记保留旧对端兼容，并计算协商前已经缓存的帧。Worker 暂缓 HELLO 后的业务输出，
Front I/O 自动协商；避免 Front 业务循环尚未恢复时出现无容量约束的首轮突发。旧 Front 的首帧选择 legacy 模式。
拒绝扩大队列、取消容量上限或放宽 30/180 秒阈值：这些做法不能消除控制流对业务消费的依赖。

鸿蒙继续复用 [!9452](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/9452) 的
Front-owned loopback 与一次性认证，不重新引入 Unix socket、socketpair 或 pass_fds。
持续读取要在认证完成后开始；[!10796](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/10796)
及 S_01_process-identity 的受限系统身份、日志目录和失败诊断约束保持有效。

## 验证记录

基线为 develop `aafd2f4a9c63452dbb65b238d0d840916fd8d78d`、0.2.10
`cfe0c23c1420cee2f3f6bddd1789166f33b6fd19`。两个隔离工作树分别通过 frozen uv.lock
安装 Python 3.11.15 环境。测试使用独立数据根和 legacy 布局，避免触发测试目录的 Windows 迁移。

已执行开发中验证：3 条/等效字节窗口满载、主循环暂停 0.8 秒，600 条业务帧按序完整恢复，
600 条流 ACK 在暂停期间消费；critical 成功/失败、错误 generation、关闭与取消等待均覆盖。
真实生产 Worker 入口、service、dispatcher、IPC、Supervisor 和 WebSocket 转发链中，Runtime 使用受控流量替身：
Worker 主循环暂停 2 秒期间消费 601 条延迟 ACK 并回应探测；恢复前 ACK 表已空，完成帧投递成功，
PID 不变、零重启，最终退出码 0 且实际 Worker PID 消失。覆盖 Windows named pipe 与模拟鸿蒙 loopback。

最终成功记录按用例去重：develop **522 passed、33 skipped**，0.2.10 **521 passed、33 skipped**；
跳过均为当前 Windows 环境不支持的 Unix/POSIX 用例。覆盖 IPC 控制隔离、接收恢复、stream heartbeat、
backpressure、Worker residency、front loopback、进程身份、loop liveness、流恢复、Supervisor forwarding、
shutdown deadline 与 runtime phase2。主动探测最终归属修订后，两分支重跑受影响控制/探测/活性用例，
各 **126 passed、26 skipped**。命令均使用 `-o addopts="" -o asyncio_mode=auto -o log_cli=false`，
常规选集使用 `-m "not slow"`。

补齐 HELLO 首轮容量门控后，两分支的控制隔离与完整 loopback 生命周期回归各 **149 passed、22 skipped**，
覆盖 Front 主循环未恢复时的握手、首轮突发及旧 Front 首帧降级。提交前同步上游新增的 REA 下载顺序修改及 develop 前端定时任务回复修复，
这些更新均未触及 IPC 或本分支依赖锁。同步后两分支重新验证握手、旧对端兼容与真实 Worker 场景，各 6 passed、2 skipped。

0.2.10 额外运行原默认 30/180 秒阈值的真实 Worker 60 秒停顿，resident 与 front_loopback **2 passed**：
四个会话中的三个排队请求均在恢复后完成，同一 PID、零重启，原生栈转储存在，最终正常退出。
未修改产品的 0.2.10 基线只加入相同流量夹具和结果断言，两种模式均失败：resident 在 ACK 发送中连接关闭，
loopback 主动探测返回 reply_timeout，随后关闭应答不完整。失败不是缺 API 或缺依赖导致；原始失败报告保留。

两分支分别使用本分支 frozen 锁定依赖，Core/Gateway/E2A 均为非 editable 安装：
develop 为 a3153f529f / 33f27d7238 / 1514600403，0.2.10 为 d9f8032fd0 / 6532fc099c / 10ad4a2eef。
开发工作树的 Swarm 本体为 editable 源码验证。另已构建 develop WHL，检查 flow_control、stream 和 bridge
的成品代码与最终源码一致；此项仅为构建/资源包含验证，没有宣称安装后模型验收。

本地先前一次 loopback 失败暴露持续读取与认证并行，已修复并回归；
另一次生命周期测试遗漏 asyncio_mode=auto，属于测试调用错误，已按正确模式重跑。
Windows/Python 3.11 的旧 stale/duplicate probe 用例现在等待严格晚于原请求的 monotonic tick，
保留原拒绝陈旧证据断言；管道写锁测试改为在新的 I/O 所属循环操作。

## 2026-12-04 合入 Worker 修复后的 rebase 验证

本轮基线为 develop `a8a7393d14595cc40c746b9321371638e8860fe7`、releases/0.2.10
`d37fa0b874bfa77b7e3cd2ecc8e5db3ac6fc9abd`，已分别包含
[!11759](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/11759) /
[!11760](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/11760) 的指纹变化替换修复。
两条 PR 分支 rebase 均无冲突。新修复在确认旧进程退出及 lifetime lease 释放后，
允许 `WorkerShutdownIncomplete` 保留持久化告警并继续替换；未确认身份、仍存活或 lease 仍被占用时继续拒绝。
本 PR 的 HELLO 容量协商与连接关闭路径与它交叉，已进行集成验证，没有为适配新修复修改产品代码。

使用各分支更新后的 frozen uv.lock，Core 分别为 `a1d7a76b50db382188110d4f4482ce19783ec2bb` /
`96e1f2823460c8e2e74342f5f61c67b58e5c0dab`；Gateway/E2A 锁定版本与上轮相同，均非 editable。
14 个模块的本轮源码回归为 develop **548 passed、33 skipped、24 deselected**，
0.2.10 **547 passed、33 skipped、24 deselected**。包括新增上游的 15 项身份替换测试与 runtime ownership，
覆盖未完成/缺失关闭应答、强退、旧进程未退出、lease 未释放和拒绝越权接管；其余为前述 IPC、重连、流恢复与关闭回归。
两分支另各运行原默认 30/180 秒阈值的 60 秒业务停顿，resident / front_loopback 各 **2 passed**：
排队会话恢复、同 PID、零误重启、诊断栈存在、正常退出。

在已有真实 Worker 流量回归中增加 `fixtures/ipc_thread_probe.py`，包装原方法记录实际线程及循环而不替换其行为。
断言双方收发、容量协商、控制回应、Worker ACK 消费，以及 Front 定时心跳、主动探测和关闭控制，
均在各自唯一的 `runtime-ipc-loop`；Runtime dispatch、publish、业务 beat 及 Front Gateway 处理仍在业务线程。
Windows 管道原生读写分别在专用 `runtime-ipc-read_*` / `runtime-ipc-write_*` 执行器，未占用业务循环。

两分支均构建 WHL 并核对 flow_control、stream、runtime_supervisor、resident_lifecycle 成品代码与本轮源码一致，
随后将 Swarm 本体以非 editable WHL 安装，从包目录外执行；父子进程的 transport_source 均证实来自 site-packages。
每分支 4 个安装后场景通过，共 **8 个**：两种传输在业务暂停 2 秒期间消费 601 条 ACK 并响应探测，
以及 `incomplete` / `blocked` 两种真实 Worker 指纹替换。替换场景确认旧 PID 退出、新 PID/instance、
新身份、请求完成和最终 IPC/lease 清理；控制隔离场景最终退出码 0 且实际 Worker PID 消失。

| 安装后候选 | 传输 | Worker PID | 业务线程 | IPC 控制线程 | 暂停期消费 ACK |
| --- | --- | --- | --- | --- | --- |
| develop | resident | 3828 | 15492 | 38172 | 601 |
| develop | front_loopback | 33524 | 43664 | 13276 | 601 |
| 0.2.10 | resident | 39812 | 34600 | 31648 | 601 |
| 0.2.10 | front_loopback | 16408 | 35376 | 752 | 601 |

本机完整证据位于 `D:\work_space\ipc-control-isolation-20261204\rebase-worker-fixes-20261204`：
`source-*.xml`、`default-stall-*.xml`、`installed-*/summary.json` 及每种传输的 `thread-affinity-*.json`。
这些是 Windows 上的真实进程和模拟鸿蒙路径证据；Runtime 为流量替身，未扩展为鸿蒙真机或真实模型长稳验收。
验证后恢复各工作树的 frozen 源码环境。

## 当前目标分支及故障边界复查

验证期间又合入审批变更 !11718 / !11747，develop 另同步桌面资产导出修复，最终再次 rebase 到 develop
`ad42dff1a67ff9171f59da19c4f1ab135d753fac` 与 releases/0.2.10 `4f4506febf6008d1bcb68d26d9b5cc41a6cba99d`，均无冲突。
新变更触及 develop Worker 的 `execution_requests.py` 与 0.2.10 的 `agent_ws_server.py`，
其过期审批回执仍走既有 RuntimeEvent 编码和 Gateway bridge；IPC/依赖锁无新增上游变化。
将对应完整入口测试模块纳入选集，最终 15 模块回归为本分支 **577 passed、38 skipped、24 deselected**。
两分支各在最终产品代码上重跑 60 秒业务阻塞，两种传输 **2 passed**；WHL 安装后的线程/ACK 与指纹替换各 **4 个场景通过**。
本轮完整证据位于 `D:\work_space\ipc-control-isolation-20261204\rebase-worker-fixes-final-20261204`，
包括 `validation-summary.json`、`source-*.xml`、`default-stall-*.xml`、`installed-*/summary.json` 与实际线程报告。

同时复核远端检视意见，确认并修复了本 PR 引入的两处失败处理缺口：

- 容量协商超时、协议错误、对端关闭或取消时，原实现保留 `_conn` / `_validated_conn`。
  现在关闭该连接、清理当前连接引用，协商成功后才发布 `_validated_conn`；保留已经验证的进程身份供 attached Worker 退出核验。
  不绕过既有进程归属、退出确认或 lifetime lease 规则。
- 心跳控制写可能抛 `IpcError`，原异常集合未覆盖。现在观察该错误，并在非关闭、非换代期间记录失败原因；
  不更改重启阈值和故障恢复决策。

新故障回归在未加这两处修复的 develop 产品代码上为 **10 failed、5 skipped**，
原始失败见 `boundaries-before-develop.xml`；修复后两分支各 **10 passed、5 skipped**，并已包含在上述最终完整选集。
测试使用真实管道/loopback 连接注入协商与控制写故障，独立观察对端 EOF，避免只验证引用置空；
取消路径不吞原始取消，心跳写失败不再留下未观测异常。

## 限制与后续

未在鸿蒙真机/HNP/HAP、原生 Linux/macOS 或真实模型长稳环境验收，Windows 上的 Unix socket 用例跳过。
本次不修改推荐业务的同步 SQLite 调用；其业务阻塞仍需独立治理，但不应再使已协商 IPC 控制流等待业务。
整个进程无法调度线程或真实传输失败仍需要监督恢复。未运行格式化或静态检查。

## 与 IPC 独立线程 PR 整合

按用户要求，原 !11763 / !11764 的记录保留、完成确认重试、重连保留集合及有界回复发送完整整合至
!11767 / !11768。原独立 PR 的两次提交均纳入；本记录中的 365/357 项等结果保留为原独立候选的历史证据。
已读取其关联会话的需求与交付历史：原范围为 #7768 中同一驻留 Worker 已接纳流的恢复缺口，
不将现场所有缺记录提示认定为同一原因，也不把未知请求重新执行为恢复。

直接叠加后，本地真实管道和 loopback 新增四项测试均失败：业务循环暂停会将已完成写入误判为超时，
而接收容量等待也会触发回复发送超时。原始报告为整合工作目录的 `integration-before-develop.xml`。
因此进一步将回复队列、发送任务、计时与关闭移动到连接 I/O 循环；只有错误结果通知会话业务循环。
5 秒上限只约束实际传输写入，等待业务容量或共享业务写锁不触发该超时；队列上限仍为 2048，包含在途回复。
I/O 完成回执在快照和 Supervisor 消费入口均不刷新业务 beat，保持 30 秒通信与 180 秒持续业务卡顿策略。
正常关闭仍先在原预算内排空回复，故障和取消均清理旧代次任务；未把接纳业务或记录状态移至 I/O 线程。

组合候选本分支 19 模块回归为 **658 passed、38 skipped、26 deselected**，
另有默认阈值下 60 秒停顿两种传输 **2 passed**。首轮两个分支各有一项鸿蒙身份测试替身不兼容新保留集合报文，
补全发送接口及确切报文断言后重跑；身份失败时仍不发送许可或保留报文。
WHL 非 editable 安装后每分支 **17 个场景通过**：10 个真实 Worker 场景（线程/601 ACK、指纹替换及六种原流恢复），
6 个真实 IPC 的回复线程/容量/写锁场景，以及 1 个业务活性判据场景。六种恢复均验证只执行业务一次、
同 PID/出生身份/实例、输出完整、确认丢失重试和最终进程退出；包括离线完成后的 600 次普通查询回收压力。
生产 IPC 仍在独立线程；鸿蒙 loopback 与受限进程身份用例一并覆盖，未进行真机、原生 POSIX 或真实模型长稳验收。

完整证据保存在 `D:\work_space\ipc-control-isolation-20261204\merge-stream-recovery-20261204`，
含源码 XML、线程报告、默认停顿 XML、安装后 summary 与 WHL 身份；最新提交的远端 CI 单独核对。

## Gateway 依赖锁定更新

按用户要求，本分支 Gateway 从 `33f27d7238f61c7b34c4c10318e172afcd93b9ef` 更新至 `develop` 的固定提交
`1055ba2991c6aa5be523735e6c5a6f2630456bc6`。普通依赖、harmony extra、tool.uv.sources 及 uv.lock 同步，
近期完成流处理修复 !555 / !556 已包含在对应版本中；Core/E2A 等其他锁定版本未变。

develop Gateway 的企业表初始化依赖 `foundation.db.schema_migration`，初次仅更新 Gateway 时，
Swarm 的 PyPI foundation 0.1.2b1 导入该路径失败。因此按 Gateway 依赖要求，将 foundation 的普通依赖、
override 和 uv source 一并钉住 agent-runtime `70548ece15a0080da705237ae5900883678f1940` 的 foundation 子包。
其源包版本标记为 0.1.0，选择依据是所需 API 及不可变提交，而非版本号大小。启动入口、消息处理、
企业表初始化与 schema_migration 导入均已从实际安装包验证成功；未执行生产库迁移。

使用 uv 0.12.24 定向重新解析，uv sync --frozen 与 uv lock --check --offline 均通过。
锁文件格式由工具生成 revision 5；没有手工伪造解析结果。包级差异仅包含 Gateway、Swarm 依赖元数据
以及 develop 必需的 foundation；develop 移除 Gateway 的直接 h11 依赖边，h11 仍由其余依赖保留。

新输入下 Swarm 20 模块回归 **659 passed、38 skipped、26 deselected**；
使用 Swarm 锁定环境中非 editable Gateway 运行其对应版本的相关测试，**458 passed**。
WHL 构建后检查普通及 harmony 的 Gateway Requires-Dist 均为新提交；每分支重新执行 **17 项安装后场景并全部通过**，
包括同 Worker 原流恢复只执行一次、601 条 ACK、指纹替换及回复线程/容量/写锁边界。
完整环境来源、XML、构建与安装结果位于 `D:\work_space\ipc-control-isolation-20261204\gateway-lock-20261204`。
仍未进行鸿蒙真机、原生 Linux/macOS、真实模型长稳或新提交远端 CI 验收。

## 消费无进展的有界退役

容量控制防止满载阻断 IPC 控制读取，但此前未设置消费进展期限。事件循环仍可调度、
特定消费者却不取消息时，心跳和业务 beat 保持新鲜，发送协程及其作用域发布锁可以长期等待；
原 30 秒通信和 180 秒业务循环停顿判据不能覆盖这一状态。

容量等待现由连接 I/O 循环监测：持续 180 秒无正容量授权时退役当前连接；
单次业务发送自首次容量检查起保留 600 秒总预算，写锁后重新竞争容量不重置该预算。
只有正条数或正字节授权刷新进展，心跳、ACK 和零容量授权不能延长等待。
180 秒沿用既有业务停顿宽限，保留正常 60 秒停顿；600 秒限制持续零星进展下的大帧饥饿。
超时先关闭当前 IPC 并以正常传输断连唤醒等待者，可回放输出遵循既有 bridge 断连保留语义，
不把已接纳的 Runtime 执行改写为业务失败。恢复调度的调用方释放发布锁；resident Worker 可原流重连。
Front-attached 仍按原规则在 EOF 后排水退出。容量等待与完成回复的 5 秒实际写入计时分开。
Front 转发队列的满载失败、10 秒转发超时、接收窗口、进程身份及日志路径均保持既有规则。
I/O 容量退役路径不直接调用同步日志处理器；关闭原因保存在当前连接，由业务接收异常报告。
这避免业务线程持有日志锁时，I/O 线程也在告警处等待，重新拖住心跳和连接清理。

新增受控 TCP/本机管道反例在修复前为 **6 failed、2 passed、4 skipped**，
失败来自无消费时不能退役及大帧无限等待，非缺依赖或启动失败；修复后定向验证 **8 passed、4 skipped**。
同步日志阻塞反例在中间候选 **2 failed、1 skipped**；移除 I/O 同步告警依赖后通过。
新增超时故障注入使用加速阈值；默认阈值另行执行下述 60 秒停顿回归。
回归覆盖心跳/业务 beat 正常但消费者不取消息、零容量报文、多个发送者退出、发布锁释放、
缓慢消费、正容量进展下的大帧总预算，以及主循环暂停期间 I/O 侧独立计时和关闭。
原断连探测测试改为先确认 EOF 再发起探测，验证已知断连不能被缓存完成结果覆盖；
不再要求已返回的有效探测结果预测未来断连，未修改产品探测算法。

本分支 20 模块源码回归 **667 passed、42 skipped、27 deselected**；
七种真实 Worker 原流恢复 **7 passed**，新增暂停 Front 消费至 Worker 容量超时、
原执行离线完成再重连的场景，验证同 PID/出生身份/实例、600 条输出完整、业务只执行一次及实际退出。
默认 30/180 秒阈值下 60 秒停顿，resident 与模拟鸿蒙 loopback **2 passed**，无误重启。
WHL 非 editable 安装后 **26 个场景通过**：11 个真实 Worker 场景、14 个真实 IPC 场景及 1 个业务活性判据。
父子进程产品代码来自 site-packages，成品 11 个产品文件与最终源码核对；Gateway 普通/鸿蒙依赖声明一致，
Core/Gateway/E2A/foundation 锁定依赖非 editable，未改动本轮依赖锁。

证据位于 `D:\work_space\ipc-control-isolation-20261204\capacity-stall-final-20261204`。
仍未覆盖鸿蒙真机、原生 Linux/macOS 或真实模型长稳；最新提交远端 CI 单独核对。

## 最新基线与 ACK 诊断适配

本轮再次 rebase 到 develop `f6ed002c2357700f452168671ffb39bd042c598c` 和 releases/0.2.10
`0b016ce7d7865b0b4a1086c1c03b6409175b495c`。依赖锁与上一轮相同。
上节的 667/761 项及 26 个安装场景属于旧基线验证；本节记录新基线的独立结果。

develop 新合入的请求投递诊断原本在业务循环消费 ACK 时输出日志；与本 PR 的 I/O 消费组合后，
需避免同步日志处理器和 ACK 锁重新耦合业务与 I/O。保留这些诊断，以最多 128 条记录、一个待执行通知
合并提交至业务循环；普通成功流 ACK 不增加通知。溢出只累计诊断丢弃数，不改变投递结果。
ACK 注册表只在短锁内修改，日志输出均在锁外及业务循环；过期 Future 的 owner loop 关闭时也不在 I/O 写日志。
release 没有该新增诊断，保持原日志功能，并移除关闭 Future owner 时的 I/O 同步 debug 日志。

扩展成功/失败的普通及 critical ACK 场景，业务循环与同步日志处理器暂停期间仍完成真实 TCP/本机管道消费。
develop 的投递诊断与 ACK 专项 **20 passed、4 skipped**；release **8 passed、4 skipped**。
诊断关联及不输出业务正文的上游测试一并通过；失败 ACK 突发验证 128 条上限及丢弃计数。

本分支 21 模块新基线回归 **681 passed、43 skipped、27 deselected**；
七种真实 Worker 原流恢复 **7 passed**，默认阈值下 60 秒业务停顿两种传输 **2 passed**。
WHL 非 editable 安装后 **34 个场景通过**：11 个真实 Worker、22 个真实 IPC 和 1 个业务活性判据；
新增 8 个安装后 ACK/诊断线程场景。父子进程从 site-packages 导入，11 个产品文件与最终源码核对。
仍验证同 Worker、完整输出、业务只执行一次、601 条 ACK 和进程实际退出；平台/模型限制同上节。

新基线证据：`D:\work_space\ipc-control-isolation-20261204\capacity-stall-rebased-20261204`。

## Front 失败结束后的完成记录回收缺口

复查 !11767 `5daf022bc474d86d26945e166385781ab63e7111` 和 !11768
`44872c63a6464134fa29e8a19c58fdcd37ccbe9d` 仍存在该 P2：转发队列满时，
`request.done` 无法入队，Front 将等待请求置为失败，但没有登记完成回收确认。
Worker 的 `awaiting_completion_ack` 因此一直保留；健康 IPC 不重连时，旧代次保留集合对账也不会发生。
前轮恢复、线程隔离和容量期限验证不能证明这条失败路径已闭环。

两分支均使用生产认证 loopback TCP 与 Windows 本机管道、独立 I/O、容量协商和默认 256 条转发队列，
以受控 Runtime 连续完成 2048 个请求：Front 已无等待请求、无在途流，Worker 仍有 2048 条待确认记录；
心跳正常、代次保持 1，解除转发压力后下一请求报 `worker retained interaction limit reached`。
初轮反例每分支为 8 failed、5 passed，包含上述两种真实 IPC 压力场景；失败不来自依赖或启动前置。

修复遵循 S_02 的 SC-10：完成通知入队失败、或其请求已失败/等待者已退出时，独立登记回收确认，
不再等待 Gateway 队列。每个连接只有一个合并发送任务；等待 IPC 发送容量或写锁不会拖住接收循环，
实际写入仍由连接的 I/O 循环完成。每秒重试直至当前代次、当前实例的 Worker 明确确认。
重复通知共用同一待确认项；旧发送任务随连接取消，同 Worker 重连补发，跨实例丢弃旧项。
正常成功路径仍在前序输出处理完成后确认，不将失败请求改写为成功，不解除未完成执行的保留，
不重派 Runtime，不增加新的线协议、强制 TTL 回收或平台专有 API。

修复后的 TCP/本机管道压力验证均在不重连、Gateway 仍受阻时解除待确认标记，记录回到 512 条，
恢复转发后第 2049 个请求成功接纳；业务调用恰为 2049 次且顺序唯一。
专项还覆盖 wire 先失败、转发超时、发送异常、无等待者、同连接丢确认重试、600 次重复完成通知、
发送容量等待期间继续接收、成功路径顺序、整数代次/实例隔离及发送任务清理。

本轮证据位于 `D:\work_space\ipc-control-isolation-20261204\completion-reclaim-20261204`。
上述压力实验是受控 Runtime 与真实 IPC 的前后对照，不是原长稳事故重放；鸿蒙真机和真实模型长稳仍未验证。

本轮 P2 修复最终回归：本分支 **696 passed、43 skipped、27 deselected**；
新增 15 项行为场景包含两种生产 IPC 压力验证。WHL 非 editable 安装后 **36 个场景通过**，
其中 11 个真实 Worker 场景、24 个真实 IPC 场景和 1 个业务活性判据；新增两项安装后回收压力验证。
父子进程的产品导入来自 site-packages，11 个产品文件与候选源码一致；依赖锁未改动，离线一致性通过。
远端 CI 与 CLA 状态在发布后按最终提交独立核对；本地结果不替代远端门禁。

## 两条 PR 评审意见闭环

复查候选为 develop `845259075cd8c5de2faf5c4a105a2484a13485d7` 和 0.2.10
`b2771760e008e9340d8c6b76555717643bd59aa7`。GitCode 六条未解决行评归并为四类：
心跳 IpcError 未观察（206909225/206909234）、协商失败未清理（206909235）、
业务活性覆盖（206909226/206909236）、写失败后的额度归还（206909224）。
前两类在该候选已修复，本轮以真实 TCP/管道重新验证异常日志、失败/取消清理和对端 EOF，避免重复实现。

业务活性原先会被后续无节拍的业务帧和 I/O ping 覆盖，抹掉 loop_beat_age/loop_stall；
排队输出也不足以证明 Worker 当前业务循环已恢复。I/O 快照和 Supervisor 消费入口现统一保留明确节拍，
直到新的明确节拍报告；新连接重置该判断。旧 Worker 的业务帧、带 PID 的 legacy pong 及支持容量但不提供
节拍的 Stub 仍保留活性兼容。已有测试中“缓存 wire 证明当前业务恢复”的假设改为新鲜 pong 证明恢复。

额度问题按不确定写入处理，未采用建议中的无条件本地 refund：write/drain 失败或取消时，
帧可能已被对端接收，对端消费后仍会返还额度；本地再返还会重复授权。两种传输在原生写入开始后的
失败、超时和取消均退役当前连接，下一代重新协商；容量/写锁等待期间取消仍不消耗额度、不关闭健康连接。
I/O 不写同步日志，写入/关闭失败类型保留在连接诊断，管道控制积压错误包含待写数、上限和 kind。

同时处理报告中的常量与封装建议：Stub 复用 FLOW_CAPABILITY，传输复用 KIND_HELLO，
loopback 经公开 start_reading() 在认证完成后启动接收。跨循环取消的原实现经实测已能清理内部心跳任务，
未另建取消机制；credit 合并属于报告认可的可选优化，沿用窗口与管道控制队列的现有有界策略。

最终有效反例在两分支均为 **13 failed、18 passed、15 skipped**；修复后的专项为 **35 passed、15 skipped**，
包含业务停顿归属/阈值、legacy 兼容、未知写入结果、心跳取消、协商退役及无需 I/O 日志的诊断。
测试使用实际 I/O 观察事件及等待跨循环取消落地，避免 Windows 时钟粒度或异步取消时序产生误判。
本轮证据：`D:\work_space\ipc-control-isolation-20261204\review-followup-20261204`。

本轮评审修复验证收尾：主回归 **717 passed、53 skipped、27 deselected**。
随后核对旧 CI 报告（GIT_COMMIT 为 a03984d09，不能视为新头结果），在 develop 复现旧对端缺实例时多发对账帧。
仅追加“无实例不发对账”的兼容守卫；未将 develop 独有的 startup 协议迁入 0.2.10。
最终身份/兼容定向验证 **67 passed**，其中包含新增的两个对账条件用例；develop 旧握手原测试也通过。
WHL 非 editable 安装后 **65 个场景通过**：11 个真实 Worker、53 个真实 IPC 和 1 个业务活性判据；
包含原流只执行一次、2048 条失败完成回收、节拍归属与 legacy pong、未知写入结果退役、心跳取消和协商清理。
11 个成品产品文件与最终源码一致，依赖锁未改动；鸿蒙真机、原生 Linux/macOS 与真实模型长稳仍未覆盖。

## CodeCheck 未解决导出整改

核对用户提供的 2026-12-04 16:16:54 导出，工作表“代码问题详情(1)”第 2–13 行共 12 项：
G.CTL.03 七项、G.EXP.04 三项、G.CLS.11 两项。比较头为 develop
`c73bf8678cc67121e4a17ab5032e36d05c32663c` 和 0.2.10 `cd732ebffa3e2ac21a178898322f36a02805235a`。

- 第 9/10 行的 loopback 私有读启动访问已在上述头改为公开 start_reading()，重新核对认证后启动的顺序。
- 第 2–5 行将 Front 完成通知分流、回收确认校验和心跳退出日志条件分阶段表达。
  Worker 实例、严格整数代次、有效 dispatch_id 和完成确认标记的校验语义保持。
- 第 6–8 行复用 Worker 完成协议身份校验，将记录保留标记与旧代次/仍持有判断分阶段执行。
  尚未完成的记录不能靠确认提前回收；新代次、仍持有及活跃记录继续受保护。
- 第 11 行将业务 beat 字段提取改为普通循环，并拆分当前节拍选择条件；明确节拍、legacy pong、
  无节拍 ping 和完成回执仍沿既有归属规则处理。
- 第 12 行将 Front 保留集合收集抽为单一私有方法，用普通循环筛选本实例的活跃等待者和待确认回执。
  第 13 行将最早可回收记录搜索改为普通循环，保持 OrderedDict 顺序和 512/2048 条边界。

本次仅整理上述判断和遍历，不修改 IPC 线程、协议、容量、超时、鸿蒙认证/退出行为或依赖锁；
不添加规则屏蔽，不以本地行为测试冒充远端 CodeCheck 已通过，也不改写原导出中的未解决状态。
证据位于 `D:\work_space\ipc-control-isolation-20261204\codecheck-20261204`。

本轮 CodeCheck 整改验证结果：本分支 **719 passed、53 skipped、27 deselected**；
WHL 非 editable 安装后 **65 个场景通过**。覆盖正常/失败完成、重复与错误确认、
旧代次保留集合、活动/交互/未确认记录保护、2048 条压力下回到 512 条、原流恢复只执行一次，
以及明确节拍/legacy pong、发送失败退役、独立 I/O 与平台关闭。11 个成品产品文件与最终源码一致；
依赖锁未改动。远端 CodeCheck/CI 结果在推送后按新提交独立核对，鸿蒙真机及真实模型长稳未验证。

## 发送侧预算与取消预留的本地修复

用户补充的两项问题均成立。反例基于 develop `ed634762ce6395e2630285aa0d4bc4fc86e15bbc`
及 0.2.10 `11406466517d953496ae0557ed168b3d6728b69a`，两分支均为 **13 failed、5 skipped**：
真实 TCP/Windows 管道在接收窗口满载时，72 个 1 MiB 发送者保留约 72 MiB 额外编码帧；
取消（含真实入口的 `request(chat.cancel)`）和关闭一直等待普通容量，Front 也未限制已接纳请求。
另确认 Worker 的 256 个普通活跃调度或 2048 条保留记录可以继续阻止取消接纳。
这证明了代码路径，不是生产 OOM 或原事故新根因的证明。

修复沿用现有协议和业务所有权，落实三层准入：

- 连接先检查数量、逐段计算字节权重并取得预算，再创建编码帧。普通上限 256 个/64 MiB，
  取消/关闭独立为 8 个/1 MiB；预算覆盖等待容量、写锁、原生写入，异常和取消均归还。
  不在本地预算外再挂等待者，避免转移到持有原始消息的无界等待队列。
- Front 在历史读取和 IPC 等待前限制 256 个/64 MiB 普通请求 payload 权重，直到调用清理；
  取消独立为 8 个/1 MiB。本地拒绝明确返回 `RUNTIME_QUEUE_FULL`，不写 Worker 崩溃历史，
  不关闭健康连接，不将已知未写入请求误判为不确定投递。已入 journal 的 Worker 输出若被拒绝，
  则结束该物理连接并按原 dispatch_id 回放，不能静默丢帧或重执行业务。
- 默认普通发送保留接收窗口中的 8 条/1 MiB，仍使用同一容量账本，接收总上限保持 256 条/64 MiB。
  小窗口按 S-IPC-09 缩减。取消/关闭有自己的待发预算，不能无限绕过容量；
  FIFO 保持原请求先登记，再处理后来的取消，实际取消仍归 Worker 业务循环。
  Worker 对取消允许额外 8 个活跃调度和 8 个记录名额，普通上限及原代次/实例/作用域校验不放宽。

新增测试先在原候选证明反例，再验证字节/数量上限、释放、取消预留、FIFO、双重注册满载、
已知未投递与不确定投递的区分。发送预算拒绝后的真实 Worker 回归另核对完整输出、同 PID/出生身份/
实例、单次 Runtime 副作用和真实进程退出。初轮专项两分支均 **19 passed、7 skipped**；
完整相关回归和成品安装验证另在本段收尾记录。证据目录为
`D:\work_space\ipc-control-isolation-20261204\send-admission-20261204`。

按用户本次只保留本地、不推送的要求，当前保留未提交改动，不推送、不更新远端 PR。依赖与平台选择未调整；
鸿蒙真机、原生 Linux/macOS 及真实模型长稳仍未验证。上述数据权重预算不等于整个进程 RSS 上限。

本地修复收尾：develop 主回归 **737 passed、60 skipped、28 deselected**；0.2.10 主回归
**819 passed、60 skipped、28 deselected**。两分支分别补跑原有真实 Worker 续流 **7 passed**、
默认 30/180 秒判据下的 60 秒业务停顿 **2 passed**（resident 与 loopback）；发送满载触发的
真实原流恢复包含在新增专项 **19 passed、7 skipped** 中。未宣称其余 deselected 慢场景已全部执行。

WHL 非 editable 安装后每分支 **84 个场景通过**，包含 12 个真实 Worker、67 个真实 IPC 场景和
5 个准入/活性断言；Runtime 为确定性夹具。12 个产品文件（含新增 send_budget.py）与本地源码核对一致，
普通和鸿蒙 Gateway 依赖 pin 未变。安装验证后恢复原 frozen 源码环境。本地线程归属、原流单次执行、
2048 条失败完成回收、字节/数量拒绝与取消预留均复验；未推送，不能把旧 PR 的 CI 当作本地补丁 CI。

文档同步工具已执行；本次只续写原规约和故障记录，标题与 modules 不变，没有新增索引条目。
重生成带出的无关历史索引差异已去除。最终候选是未提交工作区，精确产品摘要、完整补丁和结果索引见
send-admission-20261204/validation-summary.json、local-develop.patch 与 local-0210.patch。

## 附件 CodeCheck 与 UT 闭环及推送授权

用户本轮要求解决 CodeCheck/UT 并同步推送 !11767、!11768，替代前轮仅保留本地的交付限制。
截图指出 stream.py:526 的 122/120 字符超长行，现按原表达式换行，不改变异常原因优先级。
本地继续遵守禁止格式化/静态检查工具的约束，规则复检由新提交的远端流水线负责。

附件 ce0c3a32-a315-4eba-af11-afcc6e7c98ea.zip 的 j_hmBcUS4x 日志对应 develop ed634762ce，
47 分 39 秒全量 UT 为 32912 passed、17 failed、293 skipped。日志只作证据，未执行附件中的命令。
本地在修复前复现 13 failed、8 passed；其余 Linux 失败依据真实栈和平台路径核对：

- Windows 管道控制队列测试原先在 POSIX 取到 Unix socket，访问不存在的 _control_writes。
  测试改为显式 multiprocessing.Pipe 的真实 PipeConnection，两平台检验同一管道实现，不跳过该测试。
- 阻塞日志和异常日志测试读取五秒 watchdog 采样的镜像字段，短期限内不保证该镜像更新。
  改以相关主动 pong 和独立 I/O 快照取证，仍核对真实业务节拍、零误重启、响应及 Worker 实际退出。
- TCP 背压恢复前还原内核接收窗口，避免 Linux 的 4 KiB 窗口限制排水速度；测试等待覆盖真实五秒
  完成回复关闭预算。保留真实写背压、257 个 ACK、取消执行、关闭消费及完成确认实际收到的断言。
- IAM 测试原先构造后替换私有 _auth_client，新版 Gateway 已在构造时创建 gate，导致测试仍在无鉴权模式。
  现经公开构造参数注入 Fake IAM；保持拒绝、身份对账及文件 token 不作 IAM token 的原断言。
  两依赖版本共用 router backend 的 SandboxInfo，0.2.10 不再导入已移除的 yuanrong_frontend_client。
  Gateway 鉴权产品代码未修改。
- 短关闭预算仍须报告 persistence/shutdown incomplete，不要求固定的 forced-to-exit 分支文案。
  保存标记、退出码、debug 状态及进程实际退出继续验证。0.2.10 额外适配 Windows venv 启动器与真实
  Python 子进程 PID 不同的情况，验证祖先链、私有数据根和 Worker 命令后才跟踪/清理；不移植 develop 启动协议。

失败相关定向：develop 38 passed；0.2.10 首轮 36 passed，两个 Windows PID 断言修复后另测 2 passed。
扩大相关回归使用两个 pytest xdist worker：develop 754 passed、60 skipped；0.2.10 836 passed、60 skipped。
平台跳过、历史默认 60 秒停顿及原流恢复验证独立记录，不将 Windows 证据当成原生 Linux/鸿蒙验收。
当前机器无可用 WSL 发行版；Linux 的最终验证以本轮推送后新 SHA 的远端 UT 为准。

本轮成品及远端核验收尾记录追加于本段；原始附件、拆分失败栈、运行命令及结果位于
D:\work_space\ipc-control-isolation-20261204\codecheck-ut-20261204。

成品收尾：两分支非 editable WHL 各 **101 个场景通过**，含 16 个真实 Worker、67 个真实 IPC
场景及 18 个活性/准入/IAM 断言；新增四种异常日志与十三种 HTTP/IAM 情况均从锁定依赖及成品模块运行。
子进程 utils_origin 与父进程实际模块来源一致；12 个产品文件与当前源码一致，Gateway/Core/E2A/foundation
pin 未变，安装后已恢复 frozen 源码环境。旧版 0.2.10 的 venv launcher 清理探针以身份验证后的实际
Worker PID 为依据，两项原始关闭/持久化场景均通过。两分支保留受影响主回归与原流副作用证据。

本轮将前节仅本地的发送预算/取消预留修复与上述 CodeCheck、UT 适配成套提交到两个已有 PR；
实际提交和推送后头 SHA 记录在 codecheck-ut-20261204/validation-summary.json。远端全量 UT 与
CodeCheck 按新提交核对，不能沿用旧头的 ci-successful 标签或旧下载地址中的测试报告。


## 2026-12-04 第二轮全量 UT 的清理与退役竞态

附件 e97c14ee-c21e-4e4d-9d4f-d80f9e92b325.zip 内 j_Kug0SGOE.txt 的 pytest metadata
GIT_COMMIT 为 bee48b4f122f12340bb4436bf21e8ab93150b4d8；Linux/Python 3.11.5 全量结果为
32953 passed、2 failed、293 skipped，耗时 46 分 40 秒。附件只作为日志证据，未执行其中的命令。

- TCP 完成确认背压用例已执行 ACK、取消和关闭断言，失败发生在上下文清理：对已经关闭的
  Selector transport 再次调用 abort，进入已经清空 loop 的旧版 asyncio 清理路径。
  现在仅中止尚未关闭的 writer，并在 finally 中关闭 listener；保留真实 TCP 背压、257 个投递 ACK、
  取消执行和完成确认收到的断言。另用真实 SelectorEventLoop 验证两端已经关闭时的清理。
- changed-build/blocked 用例观察旧进程退出后，立即检查生命周期锁失败。受控复现用真实 FileLock
  让退出观测先返回、锁随后释放：旧实现的正常结果、保存失败、ACK 缺失三种情况均被错误拒绝。
  retire_worker 现在在原退役 deadline 内异步等待锁释放；仍被持有则拒绝替换，不删除锁文件，
  不延长预算，不放宽进程出生身份、作用域、旧进程退出或持锁拒绝检查。
  日志不能唯一确定现场锁释放延迟的底层原因；本修复覆盖已复现的退出观测与锁释放时序窗口。

修复前的定向对照为 3 failed、1 passed；本机 Python 3.11.15 的 TCP 清理对照通过，原始异常由
附件 Python 3.11.5 的退出栈证实。修复后两个分支的完整完成确认/身份替换模块各 36 passed，
包含五种真实 Worker 退役替换和生命周期锁保持到截止时间时的拒绝用例。
验证产物位于 D:/work_space/ipc-control-isolation-20261204/ut-followup-20261204。
Windows 原生管道、Selector TCP 和 loopback 证据不代替新提交的 Linux/鸿蒙原生 CI 验收。

本轮扩大相关回归：develop **758 passed、60 skipped**；0.2.10 **840 passed、60 skipped**。
两分支另外各有八种真实 Worker 原流恢复场景通过，executions.jsonl 均仅一条执行记录；
IPC 线程归属、ACK、容量背压、取消、关闭及完成回收压力由上述相关测试覆盖。
develop 还同步此前本地的冲突处理和最新 core 依赖；0.2.10 仅同步本轮修复，保留其旧协议及身份兼容路径。
新头的远端全量 UT/CodeCheck 状态须在推送后单独核对，不沿用附件或旧 CI 标签。
