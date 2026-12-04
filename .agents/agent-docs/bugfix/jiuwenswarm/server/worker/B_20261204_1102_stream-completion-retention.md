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

## 遗留与重验条件

本地验证不等同于原 Linux WHL、真实模型或长稳现场重放。issue 的 ACK 消费阻塞、依赖身份变化与
Supervisor 换代失败由各自问题继续处理；本 PR 仅关联 issue，不关闭它。候选、内部协议、
接纳/回收流程或对应依赖改变时，重验受影响的恢复与转发场景。
