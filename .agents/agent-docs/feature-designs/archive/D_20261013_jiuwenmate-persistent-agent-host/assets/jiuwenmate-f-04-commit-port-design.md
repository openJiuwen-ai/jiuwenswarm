---
title: JiuwenMate F_04 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_04_commit-port
---

# JiuwenMate F_04 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate Core 宿主契约适配。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_04_commit-port](../../../../implementation-records/F_20261013_jiuwenmate-request-dispatch-and-control_commit-port.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

core 通过 `CommitPort.record(execution, event)` 提交执行过程中的全部事件，这是事件唯一的持久化入口。各类事件的可靠性要求不同。普通进度事件量大，写入失败不应拖慢执行。`tool.intent`、`execution.paused`、`execution.final` 是续做和防止重复副作用的依据，必须在返回前落盘，失败时 core 需要停止执行。`execution.final` 通过 `output_refs` 引用此前的候选输出；如果候选的普通写入尚未完成或已失败，而 final 已经保存，结果交接就会缺少内容。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 普通事件 | 不支持 | 入队后立即返回，后台写入 |
| 普通事件写入失败 | 不支持 | 记录警告，日志留缺口，不阻断后续关键事件 |
| 关键事件写入失败 | 不支持 | 异常抛给 core |
| final 引用的候选尚在队列中或写入失败 | 不支持 | final 在同一事务中补存这些候选 |
| final 引用的候选完全缺失 | 不支持 | 以 `OUTPUT_MISSING` 拒绝，final 不保存 |
| 同一事件重交 | 不支持 | 内容相同则跳过，内容不同返回 `CONFLICT` |
| 续做读取旧执行日志 | 不支持 | 只允许读取同一 Session、同一 Request 的执行，按 `local_seq` 排序 |

### 2.3 本次范围与非目标

- 本次包含：`HostCommitPort`、`CommitQueue`、事件与候选输出两张表、日志读取与候选查询。
- 本次不包含：在 AgentServer 启停时持有队列，以及执行异常时调用 `forget`（JM-07）；候选输出的投递（JM-09）；依据日志续做（JM-13）。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
sequenceDiagram
    participant Core as agent-core
    participant Port as HostCommitPort
    participant Queue as CommitQueue
    participant DB as ExecutionRepository
    Core->>Port: record(普通事件)
    Port->>Queue: submit（候选同时保存在内存）
    Port-->>Core: 立即返回
    Queue->>DB: 后台 record_events([event])
    Note over Queue,DB: 失败只记录警告
    Core->>Port: record(execution.final)
    Port->>Queue: pending_outputs(final)
    Port->>DB: record_events([候选..., final]) 单事务
    DB-->>Port: 成功或抛出 OUTPUT_MISSING / CONFLICT
    Port->>Queue: forget(execution)
    Port-->>Core: 返回或抛出异常
```

普通事件只经过队列；关键事件经 `asyncio.to_thread` 同步写入数据库。final 写入时会附带内存中尚未确认落盘的候选，两者在同一事务中提交。

### 4.2 关键决策

#### D-01 普通事件与关键事件分两条写入路径

- 选择与依据：普通事件的写入失败只造成日志缺口，异步写入避免阻塞执行；关键事件的写入失败必须让 core 感知。
- 代价与成立条件：普通事件可能在关键事件之后才落盘，读取时按 `local_seq` 排序，而不是按写入时间排序。
- 实现体现：`HostCommitPort.record`、`CRITICAL_EVENTS`；验证见 JM-04-V-02。

#### D-02 候选在内存中保留到终态事件

- 选择与依据：`CommitQueue.submit` 对 `output.proposed` 事件按 (namespace_id, execution_id) 保留一份副本；final 写入时取出被引用的候选一并提交。这样即使候选的后台写入失败，final 也能保证引用完整。
- 代价与成立条件：内存占用持续到 final / paused 或 `forget`；若执行异常且未调用 `forget`，副本会一直保留，因此 JM-07 需要在执行收尾时调用 `forget`。
- 实现体现：`pending_outputs`、`forget`；验证见 JM-04-V-03。

#### D-03 以 event_id 加内容摘要去重

- 选择与依据：重交相同事件属于正常重试，应跳过；同一 ID 携带不同内容说明上游有错误，应拒绝。
- 实现体现：`execution_events.digest`；验证见 JM-04-V-01。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 关键差异 | 拒绝原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 所有事件同步写入 | 实现简单，日志无缺口 | 每个流式事件都等待数据库，执行延迟随事件量增长 | 实测普通事件写入开销可忽略时 |
| R-02 / D-02 final 写入前等待队列清空 | 不需要内存副本 | 无法处理候选写入已失败的情况；队列积压时会拖慢 final | 无 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

- `CommitQueue`：普通事件的后台写入与候选副本。生命周期由 AgentServer 持有（`start` / `aclose`）。
- `HostCommitPort`：实现 core 的 `CommitPort` 协议，负责归属校验（`event.assert_matches(execution)`）与路径选择。
- `ExecutionRepository`：事件与候选的事务写入与读取。
- 不变量：
  - 已保存的 final 所引用的候选全部已保存（JM-04-V-03）。
  - 每个 Execution 至多一个 final 或 paused（JM-04-V-04）。
  - 一个 `output_id` 只属于首次提出它的事件。

### 5.2 关键类与函数设计

`CommitQueue(repository: ExecutionRepository, *, maxsize: int = 10_000, clock=...)`：

| 方法签名 | 职责 | 异常与副作用 |
| --- | --- | --- |
| `async start() -> None` | 创建队列和后台任务；重复调用不产生变化 | 无 |
| `async aclose() -> None` | 停止接收，写完已入队事件后停止任务 | 无 |
| `async drain() -> None` | 等待当前已入队事件处理完毕 | 无 |
| `submit(event: AgentEvent) -> None` | 入队；候选同时保存在内存 | 队列未运行时返回 `QUEUE_CLOSED`；队列满时抛 `QueueFull` |
| `pending_outputs(final: AgentEvent) -> list[AgentEvent]` | 按 `output_refs` 顺序返回内存中的候选 | 无 |
| `forget(namespace_id: str, execution_id: str) -> None` | 释放该 Execution 的候选副本 | 无 |

`HostCommitPort(repository, queue, *, clock=...)`：

| 方法签名 | 职责 | 异常与副作用 |
| --- | --- | --- |
| `async record(execution: ExecutionContext, event: AgentEvent) -> None` | 校验归属后分流写入；终态事件写入后调用 `forget` | 非 `AgentEvent` 或归属不符时抛 `PersistentContractError`；关键事件写入失败时原样抛出 |
| `async read_execution_log(execution: ExecutionContext, execution_id: str) -> tuple[AgentEvent, ...]` | 读取同一 Session、同一 Request 中目标执行的日志 | 不属于该 Request 时返回 `NOT_FOUND` |

`ExecutionRepository` 新增方法：

| 方法签名 | 职责 | 异常 |
| --- | --- | --- |
| `record_events(events: Sequence[AgentEvent], *, now: datetime) -> None` | 单事务写入一组事件；任一被拒绝则全部回滚 | `NOT_FOUND`（Execution 不存在或身份不符）、`CONFLICT`、`OUTPUT_MISSING` |
| `read_execution_log(namespace_id, session_id, request_id, execution_id) -> tuple[AgentEvent, ...]` | 按 `local_seq` 返回已保存事件 | `NOT_FOUND` |
| `candidate_output(namespace_id, output_id) -> AgentEvent \| None` | 供投递交接读取候选 | 无 |

### 5.5 数据模型与事实归属

| 数据 | 隔离范围 | 权威位置 | 创建与释放 |
| --- | --- | --- | --- |
| 执行事件 | (namespace_id, event_id)；另有 `UNIQUE (namespace_id, execution_id, local_seq)` | `execution_events` 表，含 `digest` 与完整 `event_json` | `record_events` 写入；当前不删除 |
| 候选输出 | (namespace_id, output_id) | `candidate_outputs` 表，记录 request、execution、event、`target_ref`、`share_mode` | 随 `output.proposed` 事件写入 |
| 候选副本 | (namespace_id, execution_id) | `CommitQueue` 内存 | 终态事件或 `forget` 时释放；不跨进程 |

### 5.8 异常、中断与重试处理

- 普通事件写入失败：日志留下缺口；续做读取时不能把缺口推断为“工具未执行”，由 JM-13 查证。
- 关键事件写入失败：异常传给 core，由 core 停止执行；事务已回滚，不留下部分写入。
- 重交：相同内容跳过；final 重交时候选与 final 都已存在，二者保持原 ID。
- 关闭：`aclose` 后再提交普通事件返回 `QUEUE_CLOSED`；关闭前已入队的事件全部写完。
- 进程崩溃：队列中尚未写入的普通事件丢失，只造成日志缺口；关键事件已在返回前落盘。

## 6. 影响面与实施设计

| 实施项 | 文件 | 修改内容 | 验证产物 |
| --- | --- | --- | --- |
| I-01 | [`execution_repository.py`](../../../../../../jiuwenswarm/server/jiuwenmate/execution_repository.py) | 两张表与 `record_events`、`read_execution_log`、`candidate_output` | JM-04-V-01、V-03～V-05 |
| I-02 | [`ports/commit.py`](../../../../../../jiuwenswarm/server/jiuwenmate/ports/commit.py)、[`ports/__init__.py`](../../../../../../jiuwenswarm/server/jiuwenmate/ports/__init__.py) | `HostCommitPort`、`CommitQueue` | JM-04-V-02、V-06 |
| I-03 | [`test_commit_port.py`](../../../../../../tests/unit_tests/server/jiuwenmate/test_commit_port.py) | 测试与故障注入 | — |
| I-04（部分实施） | AgentServer 启停流程 | 持有 `CommitQueue`；执行收尾时调用 `forget` | JM-07 的 `AgentManager` 已持有队列，执行收尾已调用 `forget`（见 [F_07](../../../../implementation-records/F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md)）；AgentServer 接线推迟到 S1 |

兼容核对：新增表位于新版专用数据库；个人版事件链路不受影响。

开发计划：JM-04 的“证据”列链接本文。

### 8.1 验证设计与通过条件

| 验证 ID | 场景 | 验证入口（`test_commit_port.py`） | 预期结果 | 层级 |
| --- | --- | --- | --- | --- |
| JM-04-V-01 | 写入、去重与冲突 | `test_ordinary_events_are_queued_and_read_back_in_order`、`test_resubmitted_event_id_is_stored_once`、`test_same_event_id_with_other_content_is_rejected` | 按序读回；重交只存一次；异内容被拒绝 | 单测，真实 SQLite |
| JM-04-V-02 | 失败隔离 | `test_failed_ordinary_write_does_not_block_a_later_critical_event`、`test_critical_write_failure_is_raised` | 普通失败不阻断；关键失败抛出 | 单测，替身仓库注入故障 |
| JM-04-V-03 | final 与候选 | `test_final_without_saved_candidate_fails_and_is_not_stored`、`test_final_stores_a_candidate_whose_queued_write_failed`、`test_final_stores_a_candidate_still_in_the_queue`、`test_resubmitted_candidate_and_final_keep_their_ids` | 缺失时拒绝；补存成功；重交保持 ID | 单测 |
| JM-04-V-04 | 唯一性约束 | `test_output_id_cannot_be_reused_by_another_event`、`test_execution_has_at_most_one_terminal_event` | `CONFLICT` | 单测 |
| JM-04-V-05 | 归属与持久 | `test_event_of_another_execution_is_rejected`、`test_reading_a_log_of_another_request_is_rejected`、`test_log_survives_restart` | 跨归属被拒绝；重建仓库后日志仍在 | 单测 |
| JM-04-V-06 | 生命周期与协议 | `test_closed_queue_rejects_ordinary_events_but_writes_what_was_queued`、`test_port_satisfies_the_core_contract` | 关闭语义正确；满足 core `CommitPort` 协议 | 单测，真实 core 类型 |

