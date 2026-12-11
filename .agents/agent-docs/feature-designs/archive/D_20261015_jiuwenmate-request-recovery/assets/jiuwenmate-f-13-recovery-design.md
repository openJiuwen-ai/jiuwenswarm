---
title: JiuwenMate F_13 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_13_recovery
---

# JiuwenMate F_13 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 遗留请求结清与恢复调度。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_13_recovery](../../../../implementation-records/F_20261015_jiuwenmate-request-dispatch-and-control_settle-and-requeue.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

JM-07 的 `SessionScheduler.recover` 在重启后重新调度排队中的 Request，但只返回上一进程遗留为 `dispatched` 的 Request，不作处理。`_pump` 随后跳过这些 Session，因此同一会话的后续消息一直排队，页面持续显示“服务重启，处理已中断”。终止事件已经保存、但写入 Request 结果失败的情况，表现相同。

core 在 `9eb336b4` 对带 `recovery_ref` 的执行仍然拒绝（PA-18 未接入），续做本身暂时无法执行。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 重启前 final 或 paused 已保存，Request 结果未写入 | Session 阻塞 | 按已保存的终止事件结束，不重跑（JM-13-V-01、V-03） |
| 重启前用户已停止或取消，core 未写出终止事件 | Session 阻塞 | 按控制原因结束为“已停止”或“已取消”，不进入续做（JM-13-V-02） |
| 执行中途进程退出，日志中无终止事件、无控制 | Session 阻塞 | Request 结束为“已暂停”，记为待续做；同一会话的后续消息继续执行 |
| 中断前已写出工具意图，但没有保存工具完成事件 | 不适用 | 记为“结果未确认”的工具调用，不推断为未执行（JM-13-V-03） |
| 再次重启 | 不适用 | 已结束的 Request 不再判断，也不再执行 |

### 2.3 本次范围与非目标

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
sequenceDiagram
    participant Adapter as JiuwenMateWebAdapter
    participant Mgr as AgentManager
    participant Rec as RecoveryService
    participant Sch as SessionScheduler
    participant Repo as ExecutionRepository
    participant Store as RecoveryStore
    Adapter->>Mgr: Web 首次调用时 start()，并只恢复 web 与未路由 Request
    Mgr->>Rec: recover
    Rec->>Sch: recover（排队消息重新调度，返回遗留 Request）
    loop 每个遗留 Request
        Rec->>Repo: 最近一次 Execution 的日志
        Rec->>Rec: 终止事件 → 控制事实 → 中断
        Rec->>Store: claim（每个 Execution 只判断一次）
        Rec->>Repo: finish_request(outcome)
        Rec->>Sch: wake(session)
    end
```

### 4.2 关键决策

#### D-01 只依据最近一次 Execution 的日志判断，从不重跑

- 选择与依据：日志中有 final 或 paused 时，按 `outcome_of` 得到结果；即使后续写入 Request 结果或清理失败，也不重新执行（JM-13-V-03）。没有终止事件时，再看控制事实；两者都没有才视为中断。
- 实现体现：`RecoveryService._judge`。

#### D-02 中断的 Request 结束为 `paused` 并记为待续做

- 选择与依据：core 暂不接受续做。保持 `dispatched` 会使 Session 一直阻塞；按新请求重新执行则可能重复已经发生的工具副作用。结束为 `paused` 与“停止后可继续”的语义一致，恢复判断表记录被中断的 `execution_id`，供 PA-18 接通后作为 `recovery_ref`。
- 代价与成立条件：同一会话中排在后面的消息先于续做执行。
- 实现体现：`RecoveryService._judge`、`RecoveryStore`。

#### D-03 缺少工具完成事件记为“结果未确认”

- 选择与依据：`tool.completed` 后台写入，可能在中断时丢失。已有 `tool.intent`、没有对应 `tool.completed` 的调用，记入 `unverified_tool_calls`；页面提示结果未确认，不推断为未执行。
- 实现体现：`unverified_tool_calls`。

#### D-04 每个 Execution 只判断一次

- 选择与依据：`request_recoveries` 以 `(namespace_id, request_id, execution_id)` 为主键，`claim` 使用 `INSERT OR IGNORE`，之后沿用第一次的判断。写入 Request 结果失败而再次扫描时，结果与第一次一致。
- 实现体现：`RecoveryStore.claim`。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 关键差异 | 拒绝原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-02 保持中断状态，Session 阻塞到 PA-18 | 保留续做顺序 | 会话长期不可用，只能逐条手动停止 | PA-18 接通后的顺序语义确定时 |
| R-02 / D-02 以新 Execution 重新执行 | 立即得到回复 | 可能重复工具副作用，违反“不重跑” | 无 |
| R-03 / D-03 缺少完成事件视为未执行 | 判断简单 | 普通事件可能缺失，会误判 | 无 |

## 5. 详细设计

### 5.1 模块责任

- `RecoveryStore`：`request_recoveries(namespace_id, request_id, execution_id, decision, outcome, unverified_tool_calls, decided_at)`；`claim`、`latest`。
- `RecoveryService.recover`：调用 `scheduler.recover`，逐个关闭遗留 Request 并 `wake` 其 Session；单个 Request 失败只写日志，不影响其他 Request。
- `SessionScheduler.wake`：把 Session 重新放入调度队列并派发。
- `AgentManager.recover`；`RequestView.recovery`。
- `JiuwenMateWebAdapter._runtime`：运行时启动后调用 `manager.recover`。
- 前端：`toChatRequest` 解析 `recovery`；会话页对待续做的 Request 显示“服务重启时中断，待续做”，有未确认的工具调用时附数量。

### 5.2 接口

`RequestView.recovery`：无判断时为 `null`，否则为 `{request_id, execution_id, decision, outcome, unverified_tool_calls, decided_at}`。

| `decision` | 含义 | `outcome` |
| --- | --- | --- |
| `closed_from_log` | 日志中已有终止事件 | 由终止事件决定 |
| `closed_by_control` | 发送者已停止或取消 | `stopped` / `cancelled` |
| `awaiting_continuation` | 中断，待续做 | `paused` |

## 6. 影响面与实施设计

| 实施项 | 文件 | 修改内容 | 验证产物 |
| --- | --- | --- | --- |
| I-01 | `recovery_service.py`（新增） | `RecoveryStore`、`RecoveryService`、`RequestRecovery`、`unverified_tool_calls` | JM-13-V-01～V-03 |
| I-02 | `session_scheduler.py` | 新增 `wake` | JM-13-V-01 |
| I-03 | `agent_manager.py`、`web_adapter.py` | 创建恢复服务；`recover`；`RequestView.recovery`；运行时启动改为调用 `manager.recover` | JM-13-V-01 |
| I-04 | 前端 `jiuwenmateApi.ts`、`pages/ColleagueWorkspacePage.tsx`、中英文文案 | 显示待续做与未确认的工具调用 | — |
| I-05 | [`test_recovery_service.py`](../../../../../../tests/unit_tests/server/jiuwenmate/test_recovery_service.py)（新增）、前端 `tests/jiuwenmateApi.test.mjs` | 单测与前端解析测试 | — |

兼容核对：既有表结构不变；JM-12 的控制处理不变；个人版方法与事件不变。

### 8.1 验证设计与通过条件

| 验证 ID | 场景 | 验证入口 | 预期结果 | 层级 |
| --- | --- | --- | --- | --- |
| JM-13-V-01（重启扫描部分） | 按最近一次 Execution 的终止事件结束；中断时记为待续做 | `test_recovery_service.py` | final 记为 `completed`，stopped 记为 `stopped`，均不重跑；中断记为 `paused` 与 `awaiting_continuation`，`execution_id` 为原执行；同一会话的排队消息随后执行 | 单测（真实 SQLite 与调度器，core 入口替身，日志按上一进程写入） |
| JM-13-V-02（控制与幂等部分） | 有控制时不续做；每个 Execution 只判断一次 | 同上 | 控制取消记为 `cancelled`；终止事件优先于控制；再次重启不再判断、不再执行；同一 Execution 的第二次判断沿用第一次 | 单测 |
| JM-13-V-03 | 工具结果缺失时先查证 | 同上 | 有意图无完成的调用记为未确认，已完成的不列入；Request 不重跑 | 单测 |

