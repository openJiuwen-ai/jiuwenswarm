---
id: B_20261203_2355_symphony-snapshot-off-loop
title: 修复 SkillPack 证据快照在事件循环上哈希成员技能
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/runtime/symphony
files:
  - jiuwenswarm/runtime/symphony/service.py
  - tests/unit_tests/symphony/test_skillpack_tool.py
designs: []
design_note: 对既有 SkillPack 经验沉淀流程的小范围修复，仅把只读的成员哈希移出事件循环，不改变契约。
---

# 修复 SkillPack 证据快照在事件循环上哈希成员技能

## 现象与根因

开启 SkillPack 经验沉淀后，每次 Symphony 执行结束，`SwarmSymphonyService.submit_evolution_and_notify` 都在 AgentServer 事件循环上同步执行：`annotate_member_types` 读取成员技能目录，`member_snapshot` 遍历并 sha256 每个成员技能的全部文件，`CandidateScopeStore.record_trace` 写 JSON 并 fsync。成员技能带有较大资源时，其它会话的流式输出和心跳会被整体阻塞，停顿随技能体积线性增长（两个 100 MB 资源约 0.3 s）。同文件的 `_prepare_skillpack_candidates` 已经用 `asyncio.to_thread` 调用同一个 `member_snapshot`，此处遗漏。耗时与技能体积成正比的是只读的遍历与哈希；`record_trace` 只写一个小 JSON。

## 修复决策

- `annotate_member_types` 改为 `await asyncio.to_thread(...)`。
- 禁用技能读取、成员快照哈希与会话归属解析合并为只读同步函数 `_trace_member_snapshot`，一次 `asyncio.to_thread` 调用（`to_thread` 会复制 contextvars，会话路由身份不受影响）。`annotate_member_types` 需在 `submit_evolution` 之前完成，而快照成员取自其后读出的证据，因此两处各自一次 `to_thread`。
- `CandidateScopeStore.record_trace` 与 `grant` 保持与 develop 相同，在事件循环上同步执行：该存储使用 `timeout=0` 的文件锁，竞争即失败；留在事件循环线程可以保持进程内写入串行，避免引入新的锁或锁嵌套。剩余的单个小 JSON 写入加 fsync 与 develop 一致。
- `trace_recorded` 仍在写入完成后置位，候选评审与通知顺序不变；异常处理保持 `(OSError, ValueError)`。
- 自动推荐的 `CandidateEvidenceScope.resolve` 复用随快照一次读出的会话归属，不再在 `_start_flow` 等多个 await 之后重新读取，推荐范围与写入证据的归属一致。
- 行为变化：`to_thread` 期间调用被取消时，本次运行不再记录证据（`trace_recorded` 保持 False），工作线程中的哈希照常跑完但结果被丢弃；develop 的同步实现不可在此处取消。

## 回归证据

新增 5 项单元测试：成员类型标注与快照哈希不在事件循环线程、证据写入仍在事件循环线程且记录正确；推荐通知发出时 3 条证据均已记录；成员不可读时不记录证据、不发通知；快照哈希期间取消调用时不记录证据、不发通知；自动推荐使用写入证据时读出的会话归属。第一项在 `96e734d91` 上失败，修复后通过；其余为顺序、失败、取消与归属一致性的回归保护。

N3-03 spike 的验收调整：修复后输出 `OK member_snapshot ran in a worker thread`，事件循环最大停顿由约 0.3 s 降到毫秒级；spike 中 `FAIL record_trace ran on the event-loop thread` 一行按本次范围预期保留（小 JSON 写入有意留在事件循环上，与 develop 相同），因此 spike 退出码仍为 1，不作为本修复的失败判据。
