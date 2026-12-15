---
title: 会话执行状态权威契约
author: douran
author_email: douran1@huawei.com
id: S_01_session-execution-state-contract
type: S
modules:
  - jiuwenswarm/server
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/work_scheduler.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/server/execution_state.py
  - jiuwenswarm/server/runtime/session/lifecycle.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/worker/gateway_bridge.py
  - jiuwenswarm/server/front/router.py
created: 2026-12-08
updated: 2026-12-15
design-id: D-20261207-1057-session-execution-state-boundaries
related: [F_20261207_1601_session_state_demolition]
---

# 会话执行状态权威契约

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 关联模块 | `jiuwenswarm/server`、`jiuwenswarm/server/runtime/session`、`jiuwenswarm/server/worker`、`jiuwenswarm/server/supervisor`、`jiuwenswarm/channels/web/frontend` |
| 最近一次修订日期 | 2026-12-08 |
| 关联 feature | [F_20261207_1601_session_state_demolition](../../../features/F_20261207_1601_session_state_demolition.md) |
| 关联设计 | [D-20261207-1057](../../designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |

## 1. 权威存储（M0 冻结）

执行状态的唯一权威是会话 lifecycle 资源文件内的 `execution_state` 键，经
`SessionExecutionStateStore` 读写；复用 `lifecycle.resource_lock()` 与
`save_locked()`（tmp+fsync+os.replace 原子替换）。路径：
`{profile}/agent/lifecycle/resources/session_{session_id}.json`（企业版
`{profile}/profile_{tenant}/agent/lifecycle/resources/...`）。

`metadata.json`（会话配置）与 `history.jsonl`（可恢复对话内容）不承载执行
状态；历史记录与执行事实经同一把 session 资源锁串行。

## 2. 状态集合与聚合规则（M0 冻结）

事实状态集合：忙碌 = `accepted` / `queued` / `running` /
`waiting_for_control`；非终态未完结 = 忙碌 ∪ `waiting_for_input` / `paused`；
终态 = `claimed` / `succeeded` / `failed` / `cancelled` / `interrupted`。

`is_processing = 任一事实处于忙碌状态`；`has_unfinished = 任一事实非终态`。
重复提交同状态同原因不增 revision；终态不可改写；非当前 owner 写入被
`retired_owners` 围栏拒绝（`StaleExecutionOwnerError`）。`claimed` 仅表示
受理已被运行时事实取代，不是会话忙碌信号。

## 3. 协议字段落名（M0 冻结）

| 字段 | 位置 | 语义 |
| --- | --- | --- |
| `revision` | 快照 `runtime` 内 / 恢复推送 | 已提交投影版本，按会话单调 |
| `runtime_state_revision` | `chat.processing_status` 帧顶层及 `metadata` 内 | 同上，帧消费者用 |
| `has_unfinished` / `execution_id` / `execution_state` / `execution_reason` | 快照 `runtime` 内 | 投影明细 |
| `recovery_pending` / `recovery_reason` | 快照 `runtime` 内 | 生死不明/状态不可用时置 true；此时快照**不得**携带顶层 `is_processing`/`status` |
| `history_required` | 状态帧/快照 | 回放窗口失效，客户端走历史重建 |
| `runtime_resume.worker_instance/after` | `session.get_metadata` 订阅参数 | 事件游标，与 revision 独立 |

Web 消费规则：带 revision 的帧/快照仅当 revision 高于已应用值时生效；
`recovery_pending` 不改状态；无 revision 帧在会话已应用过 revision 后忽略
（迁移窗口内未应用过 revision 的会话走旧守卫）。

`current_task`（集群接口文档的可选展示字段）为非权威 UI 元数据，按需由
渲染层补充，不进入本契约的权威投影。

## 4. 终态时序与持久化强度（M0 冻结，含 fsync 决策）

成功收尾顺序：可恢复结果写入确认 → 执行终态及投影提交（原子） →
状态帧发布。结果写入确认 = `append_history_record(wait_for_write=True)`
的 receipt，写线程在同一把 session 资源锁内完成 jsonl 追加并 fsync 后结算；
**确认强度为断电耐久，与投影 `atomic_json` 一致**。fire-and-forget 的后台
追加不 fsync（吞吐优先），此类记录不承担成功承诺。半截回答不得作为
`chat.final` 落盘。写失败必须使执行转为 FAILED，不得宣布成功。

**Team 常驻轮次收敛（2026-12-09 增补，方案 A）**：常驻 Team 轮的 leader 流
不随轮次结束而关闭，轮次收敛的持久化必须在明确的收敛分支（chat.final /
team.idle 产生点，即 `_settle_round`）作为合法状态生产者提交——经 Runtime
registry `mark_waiting_for_input`（commit-then-mutate，先落事实再改内存），
执行事实落盘（owner=执行创建者 Worker 实例，waiting_for_input）→
revision+1 → 状态生产者立即以 E2A server-push 形状发布版本化 idle
（request_id 必须为客户端轮请求 id，execution_id 会被 Gateway 按
"无目标队列"丢弃；wire 必须可被 `parse_agent_server_wire_chunk` 解析）。
attach-only 请求不产生事实；重复收敛幂等（同 state/reason 返回现投影）；
无订阅/断连由回放窗口＋metadata 查询兜底；不得在通用 `_deliver` 里挂
状态迁移（提交点必须在收敛分支本体）。

**单 agent pause 收敛（2026-12-09 增补，方案 A 同族）**：单 agent 的 pause
按设计只挂起 ReAct 循环不取消执行（`skip_coordinator_cancel=True`），因此
该分支没有任何状态生产者——若不补投收敛事实，投影停留在 running 直到
adapter abort 延迟生效，前端/Gateway 收不到版本化 idle（S2/R-033）。
要求：pause 请求成功生效后，收敛提交点必须出现在 pause 处理分支本体
（Runtime service pause 分支 → coordinator `pause_waiting_for_input`），
经 registry `mark_waiting_for_input`（commit-then-mutate，owner=执行创建者
Worker 实例，遵守 owner 围栏）对 active RUNNING 执行补投 waiting_for_input
事实 → revision+1 → 复用同一发布通道发布版本化 idle（request_id/wire
约束与 Team 条款相同）。幂等：投影已非 processing（已收敛/已终态）时
不重复提交；`mark_waiting_for_input` 对非 RUNNING handle 无操作。
团队 pause 不走此条款（由 lifecycle 发布 pause 终态）。

**单 Agent 停止**。普通会话取消时，如果协调器仍有执行超时未退出，
`chat.interrupt_result` 返回 `success=false`、`work_stopped=false`、
`has_active_task=true` 和 `outcome=cancel_timeout`。Web 保留现有忙闲状态，
由后续已提交的状态帧收尾。若超时执行能唯一定位到聊天请求，回执的
`target_request_id` 标识该请求，和停止操作自身的 `request_id` 分开。
空闲后或下一轮开始后，旧轮次的超时回执不得重新开启本轮或污染新轮提示。
再次停止同一条正在取消的单 Agent 聊天流时，调度器继续等待原执行退出，
不再次打断适配器清理，等待超时也不得提前宣布空闲。
已取消的聊天流不得继续投递缓存或迟到的输出。清理完成后，即使读端停读且
缓冲区已满，投递结束通知也不能占住会话执行通道。正常结束和失败仍按顺序
交付先前已缓冲的内容和终止结果。

## 5. 迁移规则（M0 冻结）

新消费者（带协议能力声明）按 §3 消费；旧消费者按原协议不变，新增字段被
忽略。无权威执行记录的旧会话：记录缺失不得解释为旧执行成功，不得据此
重发请求；Front 对此类会话按 Worker 快照/`recovery_pending` 口径应答。
旧 metadata 的 `status`/`is_processing` 永不宣布为当前执行状态。

## 6. Worker 快照口径（M0 冻结）

Worker 快照的 `is_processing` 只来自已提交投影；无投影事实的会话（未受理
过执行的会话、纯观察/attach-only 订阅）快照为 idle——"没有事实"与"记录
缺失不得解释为成功"不冲突：前者是确无受理，后者指旧执行对账。运行时账本
与内存 record 只参与交付簿记（交互匹配、pending question 保留），不再参与
忙碌判定；`stream_processing_claim` 及多源聚合随本条冻结一并拆除。
