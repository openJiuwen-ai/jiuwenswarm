---
title: JiuwenMate F_12 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_12_execution-control
---

# JiuwenMate F_12 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 请求受理、会话调度与执行控制。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_12_execution-control](../../../../implementation-records/F_20261014_jiuwenmate-request-dispatch-and-control_execution-commands.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

JM-07 的 `SessionScheduler.abort` 能够中断本进程正在执行的 Request，也能结束排队中的 Request，但没有权限检查，也不保存控制事实；对上一进程遗留为 `dispatched` 的 Request 返回 `CONFLICT`，该 Session 的排队消息因此一直无法继续。Web 页面没有停止或取消入口。

### 2.2 目标与关键场景


### 2.3 本次范围与非目标

- 本次包含：控制服务与控制事实表；`jiuwenmate.request.abort` 接口；`RequestView.control` 字段；Web 页面的停止与取消入口；调度器对遗留 Request 的处理。
- 本次不包含：
  - 修改 agent-core；
  - 个人版停止与 `chat.*` 事件；
  - 确认卡片与 `resume_persistent_request`；
  - 管理者授权：须等 JM-08 提供 IM 身份后再接入；
  - 飞书入口：随 JM-08 接入，届时复用本服务；
  - 有控制事实的 Request 不续做的执行逻辑：由 JM-13 读取 `ControlStore` 实现。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
sequenceDiagram
    participant Page as 前端同事页
    participant Adapter as JiuwenMateWebAdapter
    participant Ctl as ExecutionControlService
    participant Store as ControlStore
    participant Sch as SessionScheduler
    participant Core as core abort_persistent_request
    Page->>Adapter: jiuwenmate.request.abort {request_id, reason}
    Adapter->>Ctl: control(local, request_id, reason, principal_ref="local")
    Ctl->>Ctl: 校验 Request 存在、发起人一致、尚未结束
    Ctl->>Store: claim（首次写入控制事实）
    alt 本进程正在执行
        Ctl->>Sch: abort
        Sch->>Core: abort(context, reason)
    else 排队中或上一进程遗留
        Sch->>Sch: finish_request(stopped / cancelled)，继续该 Session 的排队
    end
    Adapter-->>Page: {request: RequestView（含 control）}
```

### 4.2 关键决策

#### D-01 先写控制事实，再中断


#### D-02 每个 Request 只接受一次控制

- 选择与依据：`request_controls` 以 `(namespace_id, request_id)` 为主键，`claim` 使用 `INSERT OR IGNORE`。只有写入成功的调用才执行中断；重复或并发的调用直接返回已保存的事实，即使原因不同。这与 core “结果锁定后忽略控制”的语义一致。
- 实现体现：`ControlStore.claim`；验证见 JM-12-V-02。

#### D-03 按 Request 状态选择结束方式

| 状态 | 处理 |
| --- | --- |
| 本进程正在执行 | 经执行驱动调用 core 中止；结果由 core 终止事件决定 |
| `queued` | `finish_request` 直接结束为 `cancelled`（`cancel`）或 `stopped`（`stop`） |
| `dispatched` 但不在本进程（上一进程遗留） | 同 `queued`；该 Session 重新加入调度，排队消息继续执行 |
| `ended` 且无控制事实 | 返回 `CONFLICT`，不写入控制 |

- 选择与依据：调度器在锁内重新确认 Request 是否在执行，避免与派发并发时误判。遗留 Request 原本返回 `CONFLICT`，会话因此一直无法继续；改为直接结束，使用户的停止或取消产生实际效果。
- 实现体现：`SessionScheduler.abort`、`SessionScheduler._run_of`。

#### D-04 控制事实单独建表

- 选择与依据：JM-03 的 Request 表记录受理与结束，控制是另一类事实，且可能在结束前写入。单独建表不改动既有表结构，与 `web_conversations` 相同，存放在同一个 `agents.sqlite3` 中。
- 实现体现：`ControlStore`。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 关键差异 | 拒绝原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 中断成功后再记录 | 不会留下失败的事实 | 中断异常时丢失控制，JM-13 可能误续做 | 无 |
| R-02 / D-02 允许后一次控制覆盖前一次 | 可从停止改为取消 | core 已锁定结果，覆盖后事实与执行结果不一致 | core 支持修改结果时 |
| R-03 / D-03 遗留 Request 继续返回 `CONFLICT` | 不改调度器 | 会话无法继续，用户的停止没有效果 | JM-13 接管遗留 Request 后可复核 |

## 5. 详细设计

### 5.1 模块责任

- `ControlStore`：`request_controls(namespace_id, request_id, reason, principal_ref, status, detail, requested_at, updated_at)`；`claim`、`fail`、`get`。
- `ExecutionControlService.control`：校验 `request_id` 与 `reason`；Request 不存在返回 `NOT_FOUND`；发起人不一致返回 `FORBIDDEN`；已有控制则返回该控制；已结束返回 `CONFLICT`；写入控制后调用调度器。
- `SessionScheduler.abort`：见 D-03。
- `AgentManager.control_request`：以访问快照的 `principal_ref` 调用控制服务，返回最新的 `RequestView`；`RequestView` 增加 `control`。
- 前端：`jiuwenmateApi.abortRequest`；`usePrivateChat.abort`；`ConversationComposer` 的 `onStop`、`stopping`；会话页的“取消”按钮与控制状态文案。

### 5.2 接口

| 方法 | 参数 | 返回 `payload` |
| --- | --- | --- |
| `jiuwenmate.request.abort` | `request_id`、`reason`（`stop` / `cancel`） | `{request: RequestView}` |


错误码：`BAD_REQUEST`（参数不合法）、`NOT_FOUND`、`FORBIDDEN`、`CONFLICT`。

### 5.3 页面状态


停止期间按 Enter 仍可发送新消息，新消息进入排队。

## 6. 影响面与实施设计

| 实施项 | 文件 | 修改内容 | 验证产物 |
| --- | --- | --- | --- |
| I-01 | `execution_control_service.py`（新增） | `ControlStore`、`ExecutionControlService`、`RequestControl` | JM-12-V-01～V-04 |
| I-02 | `session_scheduler.py` | `abort` 按 D-03 处理遗留 Request；新增 `_run_of` | JM-12-V-03 |
| I-03 | `agent_manager.py` | 创建控制服务；`control_request`；`RequestView.control` | JM-12-V-01、V-05 |
| I-04 | `web_adapter.py`、`message.py`、`app_web_handlers.py` | `jiuwenmate.request.abort` 方法，加入运行时方法与两个转发集合 | JM-12-V-05 |
| I-05 | 前端 `jiuwenmateApi.ts`、`usePrivateChat.ts`、`components/ConversationComposer.tsx`、`pages/ColleagueWorkspacePage.tsx`、`jiuwenmate.css`、中英文文案 | 停止与取消入口 | JM-12-V-05 |
| I-06 | [`test_execution_control_service.py`](../../../../../../tests/unit_tests/server/jiuwenmate/test_execution_control_service.py)（新增）、`test_web_private_chat.py`、`test_web_real_core.py`、前端 `tests/jiuwenmateApi.test.mjs` | 单测、集成测试与前端接口测试 | — |

兼容核对：个人版方法与事件不变；新方法以 `jiuwenmate.` 开头；既有表结构不变。

