---
title: JiuwenMate F_07 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_07_execution-driver
---

# JiuwenMate F_07 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 请求受理、会话调度与执行控制。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_07_execution-driver](../../../../implementation-records/F_20261014_jiuwenmate-request-dispatch-and-control_execution-driver.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

JM-03 已经把 Request 持久排队，并保证同一 Session 同一时刻至多一个 Request 处于 `dispatched`。JM-04～JM-06 分别提供了记账、窗口和预算端口。目前没有组件按顺序取出 Request、组装端口、调用 core 执行入口、等待流结束并记录结局，也没有组件处理停止、取消、删除同事和关闭。

core 的 `execute_persistent_request` 返回事件流。宿主须消费到结束；流结束时，core 已完成实例清理。`abort_persistent_request(context, reason)` 只记录停止或取消原因并请求中断，结局仍由执行入口写出。

### 2.2 目标与关键场景


### 2.3 本次范围与非目标

- 本次包含：`SessionScheduler`、`ExecutionDriver`、`AgentManager`；`BudgetRepository.settle_unreported`。
- 本次不包含：
  - 接入 AgentServer 启停（负责人确认推迟到 S1 联调；`AgentManager.start` / `aclose` 已具备）；
  - 渠道入站与投递（JM-08、JM-09）；
  - 续做执行的写入与恢复判断（JM-13，依赖 PA-17、PA-18）；
  - 确认后的恢复执行（JM-12 / PA-09）。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
sequenceDiagram
    participant Caller as 入站（JM-08 / JM-10）
    participant Sched as SessionScheduler
    participant Repo as ExecutionRepository
    participant Driver as ExecutionDriver
    participant Core as agent-core 执行入口
    Caller->>Sched: accept(...)（检查排队上限）
    Sched->>Repo: accept_request
    Sched->>Sched: pump：按容量挑选空闲 Session 的最早 Request
    Sched->>Repo: start_execution
    Sched->>Driver: run(request, execution, handle)
    Driver->>Driver: 组装记账、预算与本 Session 窗口端口；build_invocation
    Driver->>Core: execute_persistent_request，消费到流结束
    Core-->>Driver: 事件流（含终态）
    Driver->>Driver: forget 候选副本；结算悬挂预算
    Driver-->>Sched: 结局
    Sched->>Repo: finish_request
    Sched->>Sched: 释放占用，再次 pump
```

### 4.2 关键决策

#### D-01 调度器只在内存中记录占用，持久状态以 JM-03 的仓库为准

- 选择与依据：Request 的排队与派发状态已由 `ExecutionRepository` 持久保存，`start_execution` 自身拒绝同一 Session 的第二个派发。调度器只记录本进程正在运行的执行，用于容量判断和控制。
- 代价与成立条件：进程重启后，上次处于 `dispatched` 的 Request 不会自动恢复；`recover` 只返回它们，处理由 JM-13 完成。
- 实现体现：`SessionScheduler._running`、`recover`；验证见 JM-07-V-01。



#### D-03 控制在 core 入口之前到达时，先登记再交给 core

- 选择与依据：停止或取消可能发生在上下文构造之前。驱动器先保存原因；上下文构造完成后，在调用执行入口之前调用 `abort_persistent_request`。core 在进入原生调用前检查原因并写出对应终态，结局仍由 core 决定。
- 实现体现：`ExecutionHandle`；验证见 JM-07-V-02。

#### D-04 执行结束后统一收尾


#### D-05 删除同事先结束其工作，再删除资料

- 选择与依据：先阻止该同事的新受理，把排队中的 Request 记为 `cancelled`，取消执行中的 Execution 并等待结束，最后调用 `PersistentAgentService.delete_colleague`。这样删除时不会有执行仍在写入窗口或预算。
- 实现体现：`AgentManager.delete_colleague`；验证见 JM-07-V-04。

### 4.3 替代方案与排除理由

## 5. 详细设计

### 5.1 模块责任与关键不变量

- `ExecutionDriver`：执行一次 Execution 并返回结局，不修改 Request 状态。
- `SessionScheduler`：受理、容量判断、派发、控制、关闭，以及写入 `finish_request`。
- `AgentManager`：组合以上组件和 `CommitQueue`，管理定时清理任务和删除同事。
- **不变量：**
  - 同一 Session 同一时刻至多一个执行在运行（JM-07-V-01）。
  - 驱动器返回之前，调度器不释放该 Session，也不派发其下一条 Request（JM-07-V-02）。
  - 每个运行中的执行都占用全局和该同事的一个并发名额（JM-07-V-03）。

### 5.2 关键类与函数设计

`ExecutionDriver(*, snapshots, sessions, commit_port, queue, budget_port, budgets, windows, workspaces, execute=..., abort=..., clock=...)`（`workspaces` 于 2026-10-15 由 JM-14 加入，用于构造本同事的只读范围端口，见 [F_14](../../../../implementation-records/F_20261015_jiuwenmate-workspace-and-knowledge_office-files.md)）：


`ExecutionHandle`：`async abort(reason: Literal["cancel", "stop"]) -> None`。上下文已就绪时调用 core 中断；否则登记原因，由驱动器在进入 core 前提交。

`SessionScheduler(sessions, driver, *, limits: SchedulerLimits, clock=...)`：

| 方法签名 | 职责 | 异常与副作用 |
| --- | --- | --- |
| `accept(session, **accept_kwargs) -> tuple[RequestState, bool]` | 检查排队上限并受理，然后尝试派发 | 排队已满时抛 `QUEUE_FULL`；关闭后抛 `SCHEDULER_CLOSED`；该同事正在删除时抛 `AGENT_DELETING` |
| `resume(state: RequestState) -> None` | 续做的调度入口（预留） | 当前抛 `PERSISTENT_NOT_OPENED` |
| `async abort(namespace_id, request_id, reason) -> None` | 控制目标 Request | 排队中的直接结束为 `cancelled` / `stopped`；执行中的交给 handle |
| `recover(namespace_id) -> list[RequestState]` | 重新调度排队中的 Request，返回上次遗留的 `dispatched` Request | 无 |
| `async drain() -> None` | 等待当前所有执行结束（测试与关闭使用） | 无 |
| `async aclose() -> None` | 停止受理，以 `stop` 中断全部执行并等待结束 | 无 |

`AgentManager(service, sessions, windows, budgets, *, execute=..., abort=..., limits=..., reservation_tokens=..., archive_retention=timedelta(days=90), purge_interval=timedelta(hours=1), clock=...)`：`async start()`、`async aclose()`、`async delete_colleague(namespace_id, agent_id)`，以及只读属性 `scheduler`。

`BudgetRepository.settle_unreported(namespace_id, execution_id, *, now) -> int`：把该 Execution 下仍为“已预留”的调用按用量未知结算并标记待对账，返回结算条数。

### 5.8 异常、中断与重试处理

## 6. 影响面与实施设计

| 实施项 | 文件 | 修改内容 | 验证产物 |
| --- | --- | --- | --- |
| I-01 | [`execution_driver.py`](../../../../../../jiuwenswarm/server/jiuwenmate/execution_driver.py) | `ExecutionDriver`、`ExecutionHandle` | JM-07-V-01、V-02、V-04 |
| I-02 | [`session_scheduler.py`](../../../../../../jiuwenswarm/server/jiuwenmate/session_scheduler.py) | `SessionScheduler`、`SchedulerLimits` | JM-07-V-01～V-03 |
| I-03 | [`agent_manager.py`](../../../../../../jiuwenswarm/server/jiuwenmate/agent_manager.py) | `AgentManager` | JM-07-V-04 |
| I-04 | [`budget_repository.py`](../../../../../../jiuwenswarm/server/jiuwenmate/budget_repository.py) | `settle_unreported` | JM-07-V-04 |
| I-05 | `test_session_scheduler.py`、`test_execution_driver.py` | 测试 | — |
| I-06（未实施） | `jiuwenswarm/server/agent_ws_server.py` | 在 `start()` 与 `_stop_main_services()` 中调用 `AgentManager.start` / `aclose` | 推迟到 S1 联调 |

兼容核对：不修改 AgentServer 与个人版代码；新增表与方法均位于新版专用数据库。

开发计划：JM-07 的“证据”列链接本文。

### 8.1 验证设计与通过条件

| 验证 ID | 场景 | 验证入口 | 预期结果 | 层级 |
| --- | --- | --- | --- | --- |
| JM-07-V-01 | 串行与并发 | 见第 8.2 节实际用例 | 同一 Session 串行；不同 Session 并发且各用独立实例 | 单测，core 入口替身 |
| JM-07-V-02 | 控制与释放 | 同上 | 控制只作用于目标；流结束后才派发下一条 | 单测 |
| JM-07-V-03 | 统一入口与上限 | 同上 | 全局、同事并发上限与排队上限生效；续做入口当前拒绝 | 单测 |
| JM-07-V-04 | 生命周期与收尾 | 同上 | 队列随管理器启停；收尾释放候选副本与悬挂预留；删除同事结束其 Request；窗口后端绑定本 Session；定时清理归档 | 单测 |

