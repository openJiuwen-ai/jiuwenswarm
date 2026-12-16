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
  - jiuwenswarm/runtime
files:
  - jiuwenswarm/server/execution_state.py
  - jiuwenswarm/server/runtime/session/lifecycle.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/worker/gateway_bridge.py
  - jiuwenswarm/server/front/router.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/execution_registry.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
created: 2026-12-08
updated: 2026-12-16
design-id: D-20261207-1057-session-execution-state-boundaries
related: [F_20261207_1601_session_state_demolition]
---

# 会话执行状态权威契约

决策依据与跨层检视见 [AgentServer 架构](../../../../../architecture/agent-server/architecture.md)。

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 关联模块 | `jiuwenswarm/server`、`jiuwenswarm/server/runtime/session`、`jiuwenswarm/server/worker`、`jiuwenswarm/server/supervisor`、`jiuwenswarm/channels/web/frontend`、`jiuwenswarm/runtime` |
| 最近一次修订日期 | 2026-12-16 |
| 关联 feature | [F_20261207_1601_session_state_demolition](../../../../../features/F_20261207_1601_session_state_demolition.md) |
| 关联设计 | [D-20261207-1057](../../../../../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |

## 1. 权威存储（M0 冻结）

执行状态的唯一权威是会话 lifecycle 资源文件内的 `execution_state` 键，经
`SessionExecutionStateStore` 读写；复用 `lifecycle.resource_lock()` 与
`save_locked()`（tmp+fsync+os.replace 原子替换）。路径：
`{profile}/agent/lifecycle/resources/session_{session_id}.json`（企业版
`{profile}/profile_{tenant}/agent/lifecycle/resources/...`）。

`metadata.json`（会话配置）与 `history.jsonl`（可恢复对话内容）不承载执行
状态；历史记录与执行事实经同一把 session 资源锁串行。

## 2. 状态集合与聚合规则（M0 冻结）

忙碌事实包括 `accepted`、`queued`、`running` 和未明确让出处理权的 `waiting_for_control`。
`waiting_for_input`、`paused` 和仅等待用户的控制执行为空闲且未完结。
终态为 `claimed`、`succeeded`、`failed`、`cancelled`、`interrupted`。

2026-12-16 增补：单 Agent 对话流（含流式回答）实际挂起且所有待答项均为明确的计划审批时，
保留 `waiting_for_control`、控制 ID 和取消能力，执行事实提交 `wait_kind=user_input`。
出卡时仍在执行则保持忙碌。其他控制等待、混合等待及无此字段的旧记录沿用忙碌语义。
恢复运行或结束时清除等待类型。快照读取已提交版本，正常提交和故障对账使用相同的聚合规则。

`is_processing = 任一事实处于忙碌状态`；`has_unfinished = 任一事实非终态`。
重复提交同状态、同原因、同等待类型不增 revision；终态不可改写；非当前 owner 写入被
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

## 7. 轮次所有权和运行检查（AS-02、AS-04、AS-07）

第 7–9 节记录 [#12556](https://gitcode.com/openJiuwen/jiuwenswarm/pull/12556) 的契约要求。核对实现时需确认目标分支已包含相应修复。

- 开始新轮次时，Coordinator 仅选择当前 session 和 generation 中活跃的常驻团队执行（PERSISTENT 且非 observation_only）。Registry 仅将 WAITING_FOR_INPUT 恢复为 RUNNING。提交成功后再修改 handle，提交失败不得发布新版本。
- attach-only 可以持有正在运行的交付任务，但不产生业务执行事实。接入、发现暂无 stream task、断开均不得调用轮次结束逻辑。收敛提交点见第 4 节。
- 删除和归档使用的内部运行检查 `is_session_running` 排除纯观察者，仍须检查真实 RUNNING 执行及团队实际工作。心跳按调用方规则处理。该检查不能用于生成 Worker 的对外投影。
- 成功提交等待输入只收敛对应执行。第 4 节所述 idle 发布以聚合后没有其他忙碌事实为前提。若还有 queued 或 running，发布的 is_processing 仍为 true。

## 8. 取消与资源退出（AS-06、AS-08、AS-11）

Runtime 处理 cancel 时，若等待执行退出超时且仍未收敛，控制响应必须同时表达 `success=false`、`cancellation_pending=true`、`has_active_task=true`。pending 是控制响应字段，不新增执行状态。保留执行跟踪，等待真实退出后再按实际结果提交并重新聚合。Gateway 和 Web 不得据此响应生成空闲事实。

单 Agent 退出不应同步等待其他空闲会话回收。父 Adapter 合并尚未结束的重复回收请求，关闭时取消并等待后台任务。回收失败记录日志，不据此裁定业务执行结果。

## 9. 回归入口

下列用例以 [#12556](https://gitcode.com/openJiuwen/jiuwenswarm/pull/12556) 的修复版本 `9ec7d71042` 为准，路径相对 tests/unit_tests。状态变更须覆盖实际受影响的入口及失败路径。

| 用例 | 必须保留的断言 |
| --- | --- |
| agentserver/test_team_helpers.py · test_attach_only_stream_does_not_settle_a_starting_round | 准备阶段接入不会提前结束轮次 |
| agentserver/test_team_helpers.py · test_team_round_restart_commits_running_before_mutation | 续轮提交先于内存变化 |
| runtime/test_runtime_service.py · test_team_observer_alone_does_not_keep_session_running | 纯观察者不占用业务忙碌，真实工作仍受保护 |
| runtime/test_runtime_service.py · test_single_agent_cancel_timeout_reports_pending_not_success | 停止超时不返回停止成功 |
| runtime/test_runtime_session_coordinator.py · test_cancel_timeout_keeps_resistant_execution_tracked | 超时后仍跟踪未退出的执行 |
| agentserver/test_deep_adapter_session_teardown.py · test_schedule_idle_session_eviction_coalesces_requests | 重复调度不并发回收同一批空闲会话 |

## 10. 执行结果、团队准入与取消追踪

以下为架构要求与待验证场景。第 9 节的已有用例不能证明这些路径全部满足要求。

### AS-13 执行结果与消息交付

执行者按本次执行承担的工作报告结果。终止性失败必须传递到生命周期提交点，已接管且因该失败无法完成的执行提交 failed。交付 chat.error 后正常返回不得触发默认成功。局部错误若可恢复，由执行者继续工作并报告最终结果，通用消息层不得见到 chat.error 就终止整个会话。

验收时用 request_id 关联受理记录，再按 execution_id 和 owner 核对终态。分别验证终止性错误后流正常关闭、局部错误恢复后成功、同会话另一执行仍忙。成功仍须满足第 4 节的持久化要求。

### AS-14 团队资源与下一轮准入

上一轮按真实业务进度收敛。新请求由团队入口判断资源能否复用、是否需要等待清理或安全重建。等待期间按新请求自身事实聚合忙闲。旧资源未释放前不得让新旧执行并发占用同一独占资源。

若等待超时导致本次准入失败，未接管时由准入方结算受理记录，已接管时按 AS-13 传播失败。验证清理及时完成、清理超时和迟到清理回调，确保新请求只启动一次，旧回调不改写新一代执行。

### AS-15 取消后的最终收敛

Runtime 将取消传递到实际运行的 Adapter、SDK 及其可取消子任务。第 8 节的 pending 响应发出后仍由原执行归属方跟踪。按控制请求与目标执行关联记录受理、传播、实际生效或自然完成、终态提交和资源释放的时间及阶段耗时。长时间未退出时记录阻塞阶段、待退出任务和升级处理结果。具体时间阈值与升级策略另行设计。

验证取消成功、等待超时后退出、取消与自然完成竞争、owner 失效四种路径。只允许按真实结果提交一次终态，不能因超时伪造 cancelled，也不能因收到取消请求抹去已确认的自然完成。owner 失效后由恢复路径对账，迟到回写不得覆盖终态。
