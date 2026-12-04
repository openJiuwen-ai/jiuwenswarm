---
id: B_20261204_1102_stream-completion-retention
title: Issue 7768 已结束流恢复记录提前回收
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/server/ipc
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/server/ipc/protocol.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/worker/service.py
  - tests/unit_tests/agentserver/test_worker_completion_replies.py
  - tests/unit_tests/agentserver/test_inflight_stream_recovery.py
  - tests/unit_tests/agentserver/fixtures/inflight_stream_runtime.py
designs: []
design_note: 在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。
---

# Issue 7768 已结束流恢复记录提前回收

## 现象、范围与依据

关联 [#7768](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7768)。本修复只处理同一驻留
Worker 中已接纳流的恢复记录提前清理，不覆盖 issue 的 IPC 消费阻塞或 Worker 换代失败。

处理函数返回后，事件存储原先可在超过 512 条记录时回收已结束流；Front 未必已收到其
`request.done`。在断连期间完成并出现普通请求回收压力时，重连会得到
`runtime worker no longer retains the original stream`，尽管原业务已执行且 Worker 未更换。
这是一条可复现路径；原长稳材料缺少完整构建身份和主会话历史，不能把它认定为每个现场气泡的唯一原因。

## 修复决策

当前契约见 [流完成确认规约](../../../../specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md)。
Worker 将已接纳流保留到 Front 确认消费完成结果，随后才允许有界回收。Front 的确认在
相同 Worker 重连后重试，直到 Worker 明确响应已处理；重复确认在记录回收后仍可成功。
确认受 Worker 实例与 IPC 代次约束，不借此重新执行业务。
重连还声明 Front 当前持有的流集合，解除旧代次中已无人等待记录的保留标记，
避免 Front 重启或放弃原请求后形成永久占位；仍活跃的业务及本代次新接纳的请求保持原生命周期。

未采用单纯提高记录上限：只延迟故障且放大保留内存。未采用缺记录即重派：无法证明请求从未执行，
可能重复工具副作用。未知请求、作用域不匹配、实例更换和回放过期继续明确失败。

## 验证记录

比较基线：develop `aafd2f4a9c63452dbb65b238d0d840916fd8d78d`；
releases/0.2.10 `cfe0c23c1420cee2f3f6bddd1789166f33b6fd19`。
Windows Python 3.11.15，按目标分支核对实际安装的 Core/Gateway/E2A git revision，
独立工作区与运行数据目录；develop 使用既有 `JIUWENSWARM_DATA_LAYOUT=legacy` 避开无关的迁移权限前置。

- 两分支未修复基线均在完成后 600 次普通记录回收压力下恢复失败；0.2.10 直接返回上述原文。
- 0.2.10 的真实 Worker 基线同样失败：断连期间完成、600 个真实单次查询后恢复原流失败，业务未被再次派发。
- 候选覆盖 `test_inflight_stream_recovery.py` 及相邻的 Worker 驻留、Supervisor 转发、
  snapshot 发送、问题交互恢复、IPC 接收恢复、Front loopback 和 Worker 恢复共八个测试文件。
  develop 共 312 项；0.2.10 共 304 项。两分支各包含六个真实 Worker 场景。
  最终执行结果与失败复查写入交付证据；不将远端 CI 视为本地验证。
- 真实进程用生产 Worker/IPC/Supervisor，业务 Runtime 为确定性夹具；独立断言输出序列、
  唯一业务执行记录、同 PID/创建时间/实例、在途表清理及结束后的进程退出。

初次 develop 测试收集被数据布局迁移的 Windows 符号链接权限前置阻止，未运行产品用例。
改用仓库现有 legacy 配置后重新验证，未改动路径迁移实现。
0.2.10 首次扩展回归为 303 通过、1 失败：启动窗口测试的模拟连接缺少新控制帧所需的
`send` 接口。补齐该测试夹具并断言保留集合报文后，启动窗口两个参数用例重跑通过；
其余 303 项所依赖的产品源码未再修改。

交付前目标分支更新到 develop `f163f3875218aa2e0c0d5eb3cc520180c8620dfd`、
0.2.10 `c2fa7b150236ee0e81426539f70a13663ec2df83`，上游新增仅为 REA 下载源顺序。
重放后核对恢复源码、测试和依赖指纹未变，并在两个候选上各补跑六个真实 Worker 场景。

## 完成确认回复背压复查与修正

初版 PR 的 Worker 在串行 IPC 接收循环中直接等待 `request.done.ack` 回复写入。
另一个流占住共享写锁时，接收循环无法继续消费 wire ACK、取消或关闭帧，会把接收队列推到上限。
该 P1 是本次确认协议新增的等待点；不将其混同为原长稳事故中其他 IPC 阻塞的已证实根因。

修正遵循 SC-08/SC-09：每个连接一个有界发送任务，合并重复确认，保留正在发送项计入上限，
超时或发送失败通知会话退出，连接退役清空回复。沿用 Front 对未明确确认项的重试，
不取消驻留 Worker 的已接纳业务，不改变接纳、记录回收、回放和跨实例隔离的既有规则。

以初版 develop `e6189350f46cc7f16fbade876fbb9e274fb520f9`、0.2.10
`5af3262614d1646a1970c65b2fad039bc5947e09` 为修正前对照，使用生产 StreamConnection/Dispatcher/会话接收入口：
两分支均在真实 loopback TCP、Front 暂停读、约 2 MiB 待写缓冲时，复现 ACK 消费 0/257、积压 256 并报
`ipc business receive backlog exceeded`。修正后同条件消费 257/257，积压为 0 且无接收错误。
独立新增回归确认回复受阻期间取消与关闭仍可消费，并覆盖重复确认、超时、写入失败、溢出和旧代次清理。

修正过程的首轮十文件回归中，develop 为 360 通过、1 失败、1 平台跳过；0.2.10 为 353 通过、1 平台跳过。
develop 失败位于 2048 帧回放后的正常关闭：取消仍在写入的完成回复会关闭 Windows 管道，阻止 `shutdown.done`。
随后补充正常关闭限时排空回复、共享 drain 超时预算和取消时清理，并用两种关闭入口的真实本机管道测试
确定性覆盖该时序；业务回放 1..2049 和跨会话恢复在首轮失败前已完成，失败不能当作全轮通过。

最终 develop 十文件回归为 365 通过、1 项平台条件跳过、0 失败；涵盖新增十项回复/关闭回归及六个真实 Worker 原流恢复场景。

修正证据保存在隔离工作区 `fix-reply-backpressure/` 的 `tcp-before-after-*.json`、
`*-environment.json`、首轮 `full-*.xml`、最终 `final-*.xml` 和对应日志；
比较的是生产传输路径与确定性 Runtime，非原事故重放。

## 遗留与重验条件

本地验证不等同于原 Linux WHL、真实模型或长稳现场重放。issue 的 ACK 消费阻塞、依赖身份变化与
Supervisor 换代失败由各自问题继续处理；本 PR 仅关联 issue，不关闭它。候选、内部协议、
接纳/回收流程或对应依赖改变时，重验受影响的恢复与转发场景。

## 与 IPC 独立线程 PR 整合

原 !11763 / !11764 的完整改动已按用户要求整合至 !11767 / !11768，当前两条 PR 同时处理独立 IPC 控制流与原流保留缺口。
本记录保留原独立候选的根因、决策和验证事实；集成后的调整、候选与验证结果统一维护在
[IPC 隔离记录](../ipc/B_20261204_1057_control-thread-isolation.md) 的“与 IPC 独立线程 PR 整合”章节。
当前有效契约为 S_01_control-thread-isolation 与 S_02_stream-completion-retention，未扩大原现场唯一根因的证明范围。
