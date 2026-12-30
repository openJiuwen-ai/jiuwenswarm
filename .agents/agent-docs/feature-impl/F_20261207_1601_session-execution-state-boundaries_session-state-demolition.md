---
id: F_20261207_1601_session_state_demolition
title: 会话执行态旧代偿拆除与权威状态重建
type: F
author: douran
author_email: douran1@huawei.com
modules:
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/front
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/runtime/session
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/execution_state.py
  - jiuwenswarm/server/front/admission.py
  - jiuwenswarm/server/front/router.py
  - jiuwenswarm/runtime/session/execution_registry.py
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/worker/gateway_bridge.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/services/webClient.ts
  - jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts
  - jiuwenswarm/channels/web/frontend/src/features/cron/cronProcessingGuard.ts
  - jiuwenswarm/channels/web/frontend/src/features/teamRuntimeInterruption.ts
designs:
  - D-20261207-1057-session-execution-state-boundaries
path_time: '16:01'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261207_1601_session_state_demolition.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: session-execution-state-boundaries_session-state-demolition
path_date: '2026-12-07'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261207_1601_session_state_demolition.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: ab569bb2ebaf5a875f580d293dd6ce5a6accdeb7
  migration_sha256: 56e77d3a5849bcc22c2573c07ddffea5a95eada0b9eb7054962e7dcc3cdb7ff5
- migration_source: .agents/agent-docs/features/F_20261207_1601_session_state_demolition.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: ab569bb2ebaf5a875f580d293dd6ce5a6accdeb7
  migration_sha256: 56e77d3a5849bcc22c2573c07ddffea5a95eada0b9eb7054962e7dcc3cdb7ff5
migration_source: .agents/agent-docs/features/F_20261207_1601_session_state_demolition.md
migration_revision: c00546704a147e0364155407a446d2f5a50cdf01
migration_blob: ab569bb2ebaf5a875f580d293dd6ce5a6accdeb7
migration_sha256: 56e77d3a5849bcc22c2573c07ddffea5a95eada0b9eb7054962e7dcc3cdb7ff5
---

# 会话执行态旧代偿拆除与权威状态重建

## 依据与关系

本次按 [分层设计](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) 开工。先复核了 `docs/session-processing-state-regression-review.md`、SDD-0029 和现有 Worker、Web 代码。历史文档中关于 `chat.final` 只是输出段、Team persistent stream 不等于 execution、客户端不得自己判断会话终态的边界仍有效；本记录续写本次实施过程，不改写历史故障档案。

## 已实施的拆除

- WorkerEventStore 的 `append()` 不再因 `chat.final` 清除 `is_processing`、stream claim 或交互记录。明确的 `chat.processing_status(false)` 和执行终态仍走现有路径。
- Web 普通及 Heartbeat 的 `chat.final` 不再直接关闭会话处理态。输出气泡与思考段的展示收尾保留。
- WebClient 不再将 `session.get_metadata` 快照伪造成 `chat.processing_status`，也删除过期卡片触发的本地 idle 合成。
- App 不再通过本地轮次、Cron 宽限期、Team 强制灭灯和中断窗口改写 metadata 的 `is_processing`；删除 `processingEndRevision`。
- 删除归档/删除后的本地模拟终态和 Worker 不可用时 Web 自行灭灯；只保留不改写持久任务数据的展示冻结。
- 删除 Cron 两分钟乐观 processing 守卫。即时运行仍保留业务输入和 live 订阅，等待后端权威状态事件。

## 验证与当前限制

在独立工作树、基线 `094be3fa190f5827cfa82de623563decea969c5a` 上，`test_mailbox_push_and_execution_are_owned_by_target_session` 与 `test_stream_processing_claim_survives_empty_execution_ledger` 两条定向 Python 用例通过。最后一次 `npm run build` 通过。

拆除阶段的前端行为测试尚未通过：移除 `chat.final` 灭灯后，`sessionInput` 相关运行出现 16 条旧契约失败；移除 metadata 合成后，`test:web-client-runtime-ack` 为 57 条中 33 条失败。后续又删除了归档、Worker 丢失和 Cron 的客户端代偿，上述数字不代表最终失败总数。失败中既有旧断言，也有队列、重连和恢复路径仍需服务端权威状态承接，不能通过只改测试断言判绿。

## 第一、二条边界的实施进度

- WorkerEventStore 的回放游标、过期证据改为按授权会话作用域记录；其他会话的帧被驱逐，不再使当前会话误报 `history_required`。作用域元数据有界，遗忘的过期证据以保守缺口表示。新增跨会话驱逐用例。
- Front 的 `session.get_metadata` 在 Worker 快照待恢复或没有有效布尔状态时，不再把旧 metadata 的 `status` / `is_processing` 宣布为当前状态；同时移除了 `organization_owner_stopped` 强制覆盖会话忙碌位。已知状态沿用 Worker 快照，未知状态通过 `runtime.recovery_pending` 表达。
- 定向运行 `test_worker_residency.py` 与 `test_cron_session_runtime_snapshot.py`，122 条通过；真实 Worker 子进程断线重连和 2048 帧回放用例，两组通过。旧测试中把 `chat.final` 当执行终态的断言已改为显式 `chat.processing_status(false)`。

此时的 122 条验证只覆盖缓冲与未知态防误报，不能证明状态帧、快照和 Worker 崩溃恢复的完整契约。后续接线及剩余风险见下节；当前候选仍不可交付。

## 权威状态仓储基础

新增 `jiuwenswarm/server/execution_state.py` 的 `SessionExecutionStateStore` 作为会话生命周期资源的执行状态访问层，复用 `lifecycle.resource_lock()` 与 `save_locked()`，在同一原子文件写入中保存 execution 事实和会话投影，按会话分配独立 revision。它对并发执行聚合忙碌，重复生命周期变化不增版，拒绝与现有所有者不符的写入及终态回退。Front 受理记录由 Runtime 首个执行认领，避免受理记录与真实执行同时计为忙碌。此前尝试的独立 SQLite 文件已撤销，避免重复建设持久化机制。

Front 仅对会话执行请求在派发前提交受理事实；队列在未派发前取消、关闭或超时会提交对应终态。Runtime 的 `SessionExecutionRegistry.before_change` 在内存迁移前提交执行状态，失败即阻止迁移。Worker 状态帧必须与已提交投影一致，过早的 false 留在 Worker 出站桥，直到投影转空闲才进入 WorkerEventStore。Worker 订阅快照和 Front metadata 使用持久 revision；Front 即使没有 Backend 也读取持久投影，有更新的持久 revision 时覆盖旧 Worker 快照，Worker 声称的 revision 在持久存储中不可查时保持恢复中。Worker 不可用而终态已经提交时，Front 可返回终态及明确的历史重建要求。Web 对带 revision 的状态帧与快照只应用更高版本，旧版无 revision 的状态帧不能覆盖已应用的版本化状态。

对现有 `execution_requests.py` 的核查发现，Heartbeat 和跨会话消息会在 `finally` 兜底推送 `chat.processing_status(false)`，因此不能以该帧本身作为执行终态事实。现有历史写入虽在部分路径使用 `wait_for_write=True`，尚未逐路径证明所有成功终态都晚于可恢复结果。Front 在受理后立即推送版本化 busy，未派发取消及后端返回但 Runtime 尚未认领的执行会提交终态并推送同版本状态。Front 自身生成的受理和取消帧走 Front 出站连接；WorkerEventStore 仍只缓冲 Worker 出站帧。Front 状态帧若投递失败，持久快照可在重连后恢复，但目前尚无统一的 Front 帧回放窗口。

Supervisor 在观察到原 Worker 进程退出或 IPC 断开时确认其已经退出后，按 owner_instance 扫描持久执行事实；仅把该所有者尚未终结的执行原子提交为 interrupted，保留其他所有者和既有终态。仓储写入退休所有者 fence，拒绝该实例后续新执行写入；重复盘点不再增加投影 revision。个人版空闲会话推送带 revision 的 `chat.processing_status(false)`；同会话仍有其他执行忙碌时推送 `runtime.snapshot`，不会用死执行的 request_id 抢占活执行。Web 对故障中断帧不自动排空队列。企业版不同租户可能有同名 session；现有 Gateway 普通 server push 按裸 session_id 回退路由，因此企业版仅提交并由租户绑定的 Front metadata 查询恢复，暂不从 Supervisor 直接广播中断帧。租户限定的即时推送需要补路由契约，Gateway 只负责路由而不判断业务状态。

Front 重启后若持久记录仍有其他 Worker 所有的未终结执行，而当前 Worker 只返回空或相反快照，metadata 明确返回 `recovery_pending: true`，不把它报成正常 busy 或 idle。尚未覆盖 Front 已经退出、因而未观察到原 Worker 死亡后的自动中断；这需要跨进程存活证明或租约及接管规则，不能把新 Worker 空内存当死亡证明。企业共享卷条件写入和跨实例扫描仍须在部署环境验证。

接线后的 Python 组合回归 265 条通过、2 条未运行（1 条环境缺失 fixture、1 条真实 Worker 慢速用例）；后者隔离重跑通过。最新的恢复定向组合 82 条通过、1 条真实 Worker 用例未运行。新增条件恢复、重复盘点幂等、旧所有者写入拒绝、同会话其他执行继续 busy 及企业租户同名 session 扫描的定向用例。Web 的版本化状态路径会继续执行流收尾、错误保留和队列处理，状态快照也可关闭残留流；`recovery_pending` 快照不会把旧执行重新点亮。服务端持续返回恢复中时，即使本地忙碌位已丢失，Web 仍按原游标做退避查询直到取得确定快照；新增对应回归用例通过。`chat.error` 只记录错误及收口展示，不自行修改会话忙碌位；失败后队列是否排空仍依据正式状态帧及错误类型。更新后的 `sessionInput` 全套通过，前端构建通过。

`test:web-client-runtime-ack` 最新为 58 条中 34 条通过、23 条失败、1 条取消。两条原先直接等待 metadata 合成 `chat.processing_status` 的用例已改为订阅 `runtime.snapshot` 并通过；其余集中在旧恢复启发式、无 revision 的快照和旧 `processingEndRevision` 假设。其中一条等待已删除的 metadata 合成终态直至超时，另有测试依赖恢复查询的旧请求数量与顺序。此套件尚须按新快照与 revision 契约逐条核查，不以修改断言替代跨层恢复验证。

## 下一阶段入口

下一步补足 Front 重启期间旧 Worker 死亡后的所有者存活判断，核实成功终态晚于可恢复结果写入，然后让 WorkerEventStore 只保留有界事件回放。Gateway/Web 依同版本快照和事件处理缺口，再按本地台账复跑 207 条验收用例（`cohort-207.md`，存放位置及验收条件见[分层设计第 6 节](../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md#6-验收条件与交接)）。当前候选尚不满足可交付条件，不提交或部署。

仍待替换后移除的旧逻辑包括 Worker 的 `stream_processing_claim` 与 `_reconcile_execution_state` 多源聚合、Web 的 `ProcessingRoundGuard`/中断窗口、Goal 特殊终态、Gateway 的兄弟流终态暂缓，以及 Team stop monkey patch。这些路径还承担当前的订阅、恢复、任务取消或乱序隔离职责；删除前须让新状态存储和协议接管相同输入，否则本轮已观察到的队列与恢复失败会进一步扩大。

## 2026-12-08 接续实施

- **Web 恢复套件清零**：`test:web-client-runtime-ack` 58 条全部通过（原 34 通过、23 失败、1 取消）。首个用例原等待已删除的 metadata 合成 `chat.processing_status` 直至超时，且超时不还原 `FakeWebSocket.send` 补丁毒化后续用例；重写为等待带 revision 的 `runtime.snapshot`。`completed Team` 组补齐 revision 契约（旧 busy 快照 revision 4 竞速失败于已提交 idle revision 5，恢复查询返回权威 idle；新一轮 busy 以更高 revision 正常点亮）；`cursor recovery distinguishes` 组的区分依据从多源聚合改为已提交投影——旧执行场景权威 idle 获胜、新执行场景高版本 busy 获胜并按 `runtime.execution_id` 归属恢复轮次。fixture 的 `applyCommittedProcessingState` 从恒真 stub 换成编译后的生产实现；`restoreForegroundFromSnapshot` 版本化分支补执行身份归属（`execution_id`/`executions` → `activeExecutionId` 与 request 归属），保证恢复轮的 steer/stop 目标正确。`chatTerminalReasoningClose` 中"chat.error 复位 processing"的旧代偿断言按设计边界二/四反转：忙碌位只由已提交状态帧推进，错误路径只收口展示。`sessionInput` 138 条、`npm run build` 均通过。
- **Front 重启存活对账（M1）**：执行事实记录 owner 进程身份（`owner_processes{pid, identity}`，PID 防复用）；`reconcile_front_restart(live_owners)` 在每次 bring-up 由 Supervisor 侧任务运行——外部 owner 仅在记录的进程身份证实退出（NoSuchProcess 或 PID 复用）时 interrupted+围栏，存活或不可观测保持 `recovery_pending`，无身份记录的旧事实不推断死亡。受理事实钉住 Front 进程身份（`owner_boot`），重启扫描只结算其他 Front 进程遗留的未派发受理（`execution_not_started`），当前进程在途受理与无标记旧格式受理不动；无法读取本进程身份时跳过受理结算。死亡 owner 与遗留受理的中断经 `_publish_recovered` 与观察退出路径共用同一推送；企业租户逐租户扫描（候选收集移入租户作用域）。新增 store 4 条、supervisor 1 条用例。
- **验证**：Python agentserver+runtime 全套 1332 passed（permissions 的 `test_reviewer_path_targets...` 失败为既有环境问题，基线以来权限模块零改动）；定向 272 条含真实 Worker 用例通过；前端三套件全绿。pyright 错误集与基线一致（5，均既有）。
- **剩余**：按"下一阶段入口"执行——成功终态晚于可恢复结果写入的逐路径证明、WorkerEventStore 收敛有界回放、Front 自产帧回放窗口、Gateway 租户限定路由、逐项拆除旧聚合（每删一条旧路径须有新协议用例证明接管）、207 条台账逐条执行。

## 2026-12-08 M2 拆除进行中（工作树未提交）

生产代码已改（dispatcher.py 净 −94、event_store.py 净 −5）：
`_reconcile_execution_state` 多源聚合删除，替换为纯账本读取器
`_runtime_session_state`（仅服务交互匹配/pending question 交付簿记）；
快照的两处内存聚合、`team_running` 兜底、派发入口 reconcile 调用、
`_execution_is_processing`、`stream_processing_claim` 字段及全部读写
（event_store 5 处）一并删除。快照 `is_processing` 唯一来源=已提交投影，
无投影会话 idle（spec §6 已冻结提交）。

**待办：48 条旧契约测试重写**（接管证明矩阵，每条把数据源从内存换成
`SessionExecutionStateStore` 事实提交，模式：隔离 lifecycle 目录夹具 +
`store.apply(session_id, execution_id, request_id, owner_instance="worker-test", state=...)`）：

| 失败测试 | 投影接管方式 |
| --- | --- |
| test_team_recovery_uses_execution_activity[7 状态×2] | 提交同状态事实;busy 断言不变;record.active 断言删除（回放窗口簿记不再由聚合驱动） |
| test_stream_processing_claim_survives_empty_execution_ledger | 提交 running 事实,账本/内存清空仍 busy |
| test_admitted_continuations_and_goal_work_remain_busy_before_runtime_entry[6] | 受理事实 accepted → busy |
| test_child_execution_keeps_returned_parent_busy_after_evicted | child 事实 running → busy |
| test_settled_team_round_is_idle_while_handler_drains[4] | 终态事实 → idle（账本残留 RUNNING 不复活,投影终态胜） |
| test_nonterminal_team_false_does_not_retire[4] / test_truthy_processing_claim[4] / test_complete_without_processing_claim | 提交 waiting_for_control/running 事实 → busy;帧簿记断言保留 |
| test_returned_output_segment_stays_busy_while_control_waiting | waiting_for_control 事实 → busy |
| test_web_observes_cron_activity[6] | cron 状态事实 → busy |
| test_restored_session_queries_and_observers_do_not_create_work[3] / test_resume_does_not_treat_attach[2] | 无事实 → idle（新口径正向断言） |
| test_missing_runtime_snapshot_preserves_unresolved / test_empty_execution_snapshot_does_not_hide_accepted_warming | accepted/running 事实 → busy |
| test_completed_team_submission_clears_busy_after_no_longer_retained / test_actual_team_activity_is_visible_when_only_passive_owner / test_persistent_team_owner_can_resume / test_quiet_round_preserves_questions[3] | 提交/终态事实按场景 |

event_store 帧簿记（round_settled、terminal、interactions 保留/清理、
finish）保留原语义,这些是回放窗口自身的交付状态,不属业务执行状态。

**重写进度（team 文件 35→12 失败,夹具 fact_store/commit_fact 已就位）**。
剩余 12 条的精确修法：
1. test_settled_team_round[全部 4 参数]：末尾"新一轮"busy 断言（L119）前补
   `commit_fact(fact_store, request, "running")`——新一轮由新事实点亮。
2. test_quiet_round[chat.final]：**既有失败**（stash 对照 HEAD 同样失败）。
   依据设计"chat.final 只是分段",chat.final 不应清交互;改断言：
   chat.error/runtime.completed 清空,chat.final 保留 question。
3. test_completed_team_submission L331：删除 `record.is_processing is False`
   断言（簿记不再被聚合复位）,快照/observer/caplog 断言保留。
4. test_completed_team_question_round L517（6 参数）：答案控制流结束后
   owner 事实停在 waiting_for_control → busy;生产语义是恢复流继续 →
   owner 终态。修法：答案流结束后提交 owner 的 succeeded 事实（或断言
   busy 直至 owner 终态提交,与生产恢复衔接一致）,再断言 idle。
cron 文件 6 条与 residency 7 条未动,沿用同一矩阵。

## 2026-12-08 成功终态时序逐路径核实（M1 收尾）

对照设计边界三"成功若承诺答案刷新后可见，成功提交前必须收到可恢复结果的持久化确认"，逐路径核对结果写入与终态提交的先后：

| 路径 | 结果写入确认 | 终态提交点 | 结论 |
| --- | --- | --- | --- |
| 流式回答（单 Agent/Leader） | `write_stream_history` → `run_history_io(append_history_record, wait_for_write=True)`，receipt 由写线程在 `write()` 返回后结算（session_history.py:1699/1702），`accepted()` 才清 pending；流生成器 finally 再 await `persist_team_member_pending`/proactive/Goal 正文（stream_projection.py:237-268） | `mark_terminal(SUCCEEDED)` 在 `operation()` 返回时同步触发 before_change 投影提交（coordinator.py:254→execution_registry.py:99） | ✅ 终态严格晚于确认 |
| 写入失败 | `_commit_record` 保留 `_pending_write` 重试；写失败异常沿流传播 | `operation()` 失败 → `mark_terminal(FAILED)`（FAILED 经 before_change 提交） | ✅ 写失败不宣布成功 |
| 半截回答 | 非 Goal 异常结束只补落 reasoning，final 显式不落盘（stream_projection.py:262-266 注释） | FAILED | ✅ 半截回答不当成功答案 |
| Team 成员输出 | 成员 final 经 `persist_team_member_pending` 在流 finally await；失败保留重试 | 同上 | ✅ |
| 辅助记录（Goal 卡片、cancelled tool_result、交互事件） | 不承担成功承诺，`wait_for_write` 缺省；goal.completed 卡片按 message_id 幂等 | — | ✅ 无承诺语义 |
| 等待输入/控制 | 非终态，不承诺 | WAITING_* 经 before_change 提交，会话保持 unfinished | ✅ |
| 取消/超时/Worker 死亡 | CANCELLED/FAILED/INTERRUPTED 不承诺答案；已 append 记录由写线程继续落盘，恢复可见 | before_change / reconcile | ✅ |
| Front 受理/结算、Supervisor 盘点 | 无结果 | — | ✅ |

**锁级保障**：历史写线程的 `write()` 与执行状态 `apply()` 使用同一把 `resource_lock("session", sid)`（session_history.py:1683），receipt 结算先于终态提交，两段在同锁内天然串行。

**发现的缺口（新，待修）**：`_append_record_unfenced` 的 jsonl 追加只有 `fh.write` 无 fsync（session_history.py:1026-1032）。receipt 确认强度 = 写线程完成 + 对其他进程可见（进程崩溃后 OS 缓存仍持有），**不含断电耐久**；而终态投影走 `atomic_json`（fsync + os.replace）。断电窗口内可能出现"终态已提交、答案丢失"，违反设计的持久化确认强度。修法：对 `wait_for_write=True`（或全部）jsonl 追加补 `fh.flush()+os.fsync()`；或设计降级声明确认强度。二者择一写入 spec（M0）。另有一个已接受的边角：流生成器 finally 的 flush 依赖消费方耗尽流；主路径（agent adapter 全量消费到流尾）成立，提前 break 的情形无强保证，建议后续用测试钉住。


## 2026-12-08 M3 拆除计划（开始执行）

度量基准：每删一条旧路径，净减生产代码 + 一条新协议接管用例。

1. **Goal 特殊终态**（useWebSocket.ts:5603 附近 isGoalStreamTerminal 分支）：
   Goal 流的 goal_stream_terminal 帧被拦在普通生命周期之外（TC-16 补偿）。
   拆法：删除该分支，Goal 会话忙碌由投影事实决定（COMMAND_GOAL set/resume
   已是 work request，before_change 落投影）；goal.updated 的 Goal 面板
   UI 状态机（settleGoalStreamTerminal、goal store）**保留**——那是 Goal
   自有 UI 状态，不是会话执行状态。接管用例：Goal set → 事实 running →
   版本化 idle 点亮/熄灭，无 goal 分支。
   **2026-12-09 已拆除**：服务端 Goal 终帧恒带 is_complete=true（interface.py
   terminal_payload），前端 `completedLiveRound` 判据天然覆盖加载期收敛——
   加载守卫中的 isGoalStreamTerminal 豁免项删除；接管测试
   （goal terminal during history loading）豁免移除前后均通过；Goal 面板
   簿记 settleGoalStreamTerminal 保留。ack 60/60、sessionInput 138/138、
   tsc 干净。
2. **ProcessingRoundGuard + interruptSettledEpoch 中断窗口**：
   仅作用于无 revision 帧（已应用 revision 后 5572 直接忽略）。删除即
   宣布"服务器/前端同仓同版本交付，迁移窗口关闭"。接管用例：无 revision
   busy 帧在已应用 revision 后被忽略（已存在）。风险：混合部署旧服务器。
3. **Team stop monkey patch / Gateway 兄弟流终态暂缓**：定位后再评
   （remote_member_bootstrap 的包装不是 stop patch；gateway 仓内搜索）。
   **2026-12-08 定位结论：本仓不可执行，转跨仓清单。**本仓全量搜索无
   monkey patch（setattr/MethodType/_orig/prototype 赋值均无命中）：
   runtime 侧 team_session_lifecycle.stop_session 是干净适配器，
   前端 stopTeam 是普通 RPC。两个半边都指向外部 agent_gateway 仓
   （jiuwenswarm/gateway/ 只是 channel_manager，agent_gateway.common.*
   为外部包）——team.stop 的兄弟流终态暂缓是 Gateway 路由侧行为，
   应并入「Gateway 租户限定路由契约」同一份跨仓交付物，与本仓 M3 无关。

## 2026-12-08 M3 盘点尾：Heartbeat/AG-UI/archive 旧推断审计（完成，零拆除项）

全仓 is_processing 使用点逐一核查，未发现旧推断残留：
- 出站推送（无版本，web 已忽略，CLI 等其他渠道消费）：execution_requests.py
  1925/2031/2228/2375（跨会话/Heartbeat 兜底帧——M0 已定性不可作事实源）、
  stream_utils.py:595 与 interface_deep.py:21959（thinking 块提示帧，
  current_task 无 web 消费者）、interface.py:845（goal terminal 载荷，
  web 端仅剩 Goal 面板状态机消费）、interface.py:906（team preflight
  失败兜底 idle——接管依赖 admission settle_unclaimed 版本化收口，
  归 M4 台账证明）、organization.py:256、teams.py:655/880（org/team
  管理面合成帧）。
- 诊断日志：interface_deep.py:19931、dispatcher.py:907。
- 投影读取（新契约）：dispatcher snapshot（is_processing 仅来自
  SessionExecutionStateStore）、gateway_bridge.py:127-137/230（投影
  与状态帧比对）。
- Goal 执行无 worker/coordinator 特殊分支——经普通执行机制落事实，
  与拆除意图一致。
结论：M3 本仓可拆项全部清零；剩余为跨仓（agent_gateway）与 M4 证明工作。

## 2026-12-08 M4 纸面项：成功终态晚于可恢复结果写入（逐路径证明完成）

不变量：chat.final/chat.error 等可恢复结果的持久化（wait_for_write=True
→ writer 线程同锁落盘 + flush + fsync）必须先于成功终态事实提交
（mark_terminal → before_change → SessionExecutionStateStore.apply 原子写）。
逐路径核查：
- 普通流/Team leader 流/cron（scheduler 包裹同机制）：stream_projection.py
  最终段记录在生成器内 await run_history_io(append_history_record,
  wait_for_write=True)（:385/:737/:1001/:1056），生成器耗尽后协调器
  tracked() 回调才返回 → mark_terminal(SUCCEEDED)（coordinator.py:254/
  422/592）。历史 fsync 完成先于终态原子写。✓
- 控制输入续跑（answered question）：control_input_execution.py:90
  durable write_record 注入 HistoryCommitter，最终记录同为流内 await。✓
- AG-UI：history_io.py:30 强制 wait_for_write=True。✓
- 子代理：subagent_projection.py:274 durable，且不拥有轮终态。✓
- 残余（已在 M0 定性）：Heartbeat/跨会话 finally 兜底 processing_status(false)
  帧不是终态事实（投影唯一权威），不受本不变量约束。
审计期间未发现违反路径。运行时证明（真实多进程故障注入）归 M4 cohort-207。

## 2026-12-08 真实启动服务冒烟（发现并修复 1 个契约缺口）

`jiuwenswarm-start debug --skip-build` 真实起栈（Web :6173 / AgentServer
:19092 / Gateway :20001 / WebChannel :20000），WS 直连 smoke 脚本
（scripts/smoke_session_state.py）走 session.create → chat.send 全轮。

**缺口**：普通轮收尾在 wire 上只有 Gateway 的无版本兜底 idle——
spec §4 的「状态帧发布」对已认领执行没有实现者（Front 只在
受理/未认领结算时推版本化帧；runtime 不发终态帧；Worker 出站桥
只装饰既有帧）。Web 靠 completedLiveRound 的 metadata 快照兜底
才收敛，纯帧消费方会永久 busy。

**修复**（三处，同协议两道门）：
1. front/admission.py：dispatch 返回后读最新投影并
   `_publish_committed_projection` → 复用 `_push_committed_state`
   （其 wire 形状实测可用），普通轮收尾 idle 从此带版本
   （实测 rev4 > busy rev1，第二轮 busy rev5 > 4、idle rev8 > 5）。
2. worker/dispatcher.py：commit_execution sink 落事实后
   `_publish_committed_state`（revision 去重）——Worker 侧状态帧
   发布点，覆盖非派发流。
3. worker/execution_host.py：AgentServer robot 通道 `send_push` 对
   processing_status 帧加与 Worker 出站桥同款投影门（一致补
   revision、不一致丢弃、无投影放行）——Heartbeat/跨会话提示帧
   从此版本化。

worker 直发原始 JSON 的桥接形状 Gateway 不识别（实测 event_type 空），
故 1 采用 Front 侧发布而非 Worker 直发。

## 2026-12-08 Front 自产帧回放窗口（设计与实现）

**设计**
- 载体：`server/front/state_replay.py` 的 `FrontStateReplay`——每会话
  有界 deque（maxlen=64，每轮 Front 自产帧约 2-3 条，覆盖 20+ 轮，
  老帧自动淘汰），全部操作在 event loop 内无锁。
- 窗口边界：仅收 Front 自产**版本化状态帧**（受理 busy、未转发/
  未认领结算、派发返回投影发布——全部收敛到 `_push_committed_state`
  单一入口）。拒绝帧走请求-响应路径有重试，不入窗；Worker 帧、
  HTTP hub 帧不在本窗口。
- 触发条件：**先入窗后发送**（`_push_committed_state` 先 record 再
  send，投递失败帧留窗）；**恢复查询统一回放**——router 的
  SESSION_GET_METADATA 分支在响应发送后对同会话回放窗口
  （`replay_committed_state`）。Gateway 重连不主动全量回放（避免
  连接风暴），由重连后的首个 metadata 查询覆盖。
- 与 revision 单调门的关系：回放帧携带原 revision，客户端只应用
  更高 revision——重复回放幂等，故窗口不做过期过滤（宁可多放，
  单调门兜底）。回放不与 WorkerEventStore 的 after 游标混淆
  （两个独立序列空间：worker 帧 sequence、front 帧 revision）。

**实现**：state_replay.py（新）、admission.py（窗口实例 +
_push_committed_state 先入窗后发送 + replay_committed_state）、
router.py（metadata 响应后回放钩子）。

**验证**：test_front_state_replay.py 5 条——窗口边界/隔离/保序、
推送失败留窗+回放补发、成功推送亦入窗（重连后查询回放幂等）、
metadata dispatch 响应后回放（先响应后回放、帧带原 revision）、
空窗口只发响应。front 系列 + regressions 回归 67+16 全绿。
E2A wire 形状实测：状态帧在 `body.delta`（`_processing_body` 同款
读取路径），测试断言按实测形状。

## 2026-12-08 跨层边界核对（Web 消费 vs 服务端发布）

对三个新发布点（Front dispatch 返回投影发布、Worker commit sink 发布、
回放窗口）逐边界核对字段与语义：

| 边界 | 结论 |
| --- | --- |
| recovery_pending | **发现并修复矛盾**：回放钩子原在恢复未决时仍回放窗口帧，与快照「当前状态不可信」语义矛盾。已改为 recovery_pending 期间跳过回放（router 捕获快照标志），待快照确定后的下一次查询自然补齐。Web 侧证据：restoreForegroundFromSnapshot 对 recovery_pending 不改状态（useWebSocket.ts:3458）。新用例 test_metadata_recovery_pending_skips_replay。 |
| history_required | 回放帧与 metadata 响应同 ws 有序到达，先于客户端开始历史加载——首载无交互；加载中的二次查询回放的 completedLiveRound idle 按 HEAD 契约应 settlement（ack 1452 用例钉住）——无矛盾。 |
| 断连重连 | Front 重启清空窗口（内存态），持久快照接管——正确；Gateway 重连后首个 metadata 查询触发回放；不查询的订阅方与旧契约行为一致（无回归）。 |
| 双发布点同状态 | Worker sink（提交时）与 Front dispatch 返回发布同一投影状态：revision 相同或 Front 更新，客户端单调门幂等；两者 request_id 不同（execution_id vs request_id）→ 去重键不同 → 各自进入 revision 门，无害。 |
| Worker sink + 延迟帧冲刷 | sink publish 后 notify_state_commit 冲刷出站桥延迟帧——两帧均版本化且一致，幂等（residency 77/77 含 sink 激活）。 |
| execution_host 投影门 | 丢弃与投影矛盾的 robot 通道状态帧；heartbeat 的 processing_finished 仅在推送成功时置位——被丢弃的 idle 不再被 finally 兜底误标；无事实会话（纯 CLI）原样放行，旧行为保留。 |
| Web 去重键 | wsEventDedup 的 processing_status 键= rid+proc 标志+（有 marker 时）frame:worker:sequence——回放帧与 worker 帧不同 rid → 各自处理；同帧重放被去重或单调门幂等，两者皆安全。 |
| 暂停窗口 | sink 对 parked team 发布投影 idle（waiting_for_input 非忙碌集）——真实状态；web 暂停窗口容忍 ack 前的 idle（pauseSettleGuard 既有语义）——无矛盾。 |
| 停机/排空 | sink publish 任务登记 _tasks，drain 取消由 _forget_task 静默；bridge 无连接时 wire_retained 入日志，重连后回放——不丢。 |

验证：test_front_state_replay 6/6（新增 recovery_pending 跳过用例）；
front 三套件 + regressions 69/69 同批全绿（早前批跑失败为 coverage
并行负载下的 Front 子进程 60s 启动超时抖动，单跑与复跑均通过）。

## 2026-12-09 真实栈全量 issue 复核（19 场景，脚本 scripts/recheck_issues.py）

服务真实起栈 + WS 直连逐场景驱动。**确认仍复现 5 项**：

| # | issue | 症状 | 层 |
| --- | --- | --- | --- |
| 1 | R-126/R-127 | 未知 intent：ack accepted:true 且无 interrupt_result 反馈——静默假成功 | Gateway 外部仓（fire-and-forget 提前 ack，包内无 intent 白名单；AS 侧校验 handlers/chat.py:70 被吞） |
| 2 | R-088 | cancel 不杀 producer：旧轮 delta 串入新轮，final 内容拼接（实测"数到5"+"3+3等于6"同帧）+ 尾随空 final | 本仓 runtime（cancel 级联缺口，台账根因"CancelledError 切断兜底级联"仍活） |
| 3 | R-117 家族 | 强杀 worker：客户端 90s 零帧（被杀轮次在 runtime 注册前即死——无事实可对账；admission 属活 front 按设计不结算；settle_unclaimed 未触发）→ 纯帧客户端永久转圈 | 本仓 supervisor/front（检测 ~25s + 在途 dispatch 死亡结算缺口） |
| 4 | R-206/R-111/R-172 | 空 team 首轮 busy(rev3) 后 5+ 分钟无终态——失败路径缺终态提交，永久转圈 | 本仓 runtime/team |
| 5 | R-181 | 双连接同会话：状态帧只投发起连接，第二个连接零帧——双开必现状态不同步 | 本仓/Gateway 发布路由 |

**确认已修复/不再复现（10 场景）**：S1 普通轮终态、S2 pause 挂起语义（设计变更：
挂起不终止，resume 收敛）、S7 断线重连对账、S8 goal 终态、W1 非法 source
（R-093）、W2 缺 mode（R-136）、W4 并发 history.get（R-147 服务端面）、
W6 快速连发排队、W10 pause/resume 循环、W14 并发双 cancel。

**边界观察**：W15 不存在 session_id 的 chat.send 被自动建会话跑完（auto-create
设计行为，非假 ack）；W5 三并发 90s 窗口 1 条未收敛但最终全部收敛（并发变慢，
非卡死）；W13 执行中 archive 后 metadata 报错"session is archived"而非返回归档
态快照（前端处理待 UI 层验证）；S3 双 pause 字段单 agent 不适用（team 形态）。

**未覆盖**：UI 渲染层（需 Playwright）、企业部署、真实技能流、偶现/长稳——
与 cohort-207 清点的 96 条环境阻塞一致。

## 2026-12-09 UI 层复核（Playwright 真浏览器，scripts/ui_recheck.py）

| 检查 | 判定 | 证据 |
| --- | --- | --- |
| R-078/R-080 白屏 | **不复现** | pageerror=0，消息/计时器正常渲染 |
| R-141 红叹号刷新消失 | **不复现** | 刷新+重开会话后错误文本在、`conversation-list-item__status-error` 徽标持久存在（R-129 修复有效） |
| 停止控件 | **存在** | 轮中输入框工具栏切为 `lucide-square` 图标停止按钮（无 aria-label，可访问性小瑕疵） |
| 恢复后用户消息重复 | **仍复现（新增）** | worker 死亡恢复后聊天区用户消息 ×2（活气泡+历史重建各一份）——R-147/R-076 族 UI 层实锤 |
| pageerror 噪音 | 观察 | dev 端点 405×N（/​__dev/ws-log POST），非缺陷 |

累计：19+5=24 场景；确认复现 **6 项**（原 5 + UI 消息重复）；已修复/不再复现 12 项；
边界观察 4 项；其余维持环境阻塞。

**验证**：smoke 两轮 PASS（版本化 busy/final/idle、revision 单调、
metadata 收敛一致）；test_worker_residency 77/77、
test_execution_state_store 14/14、front detach/control-prep 6/6、
agentserver_regressions + team_completion 129/129、cron snapshot
54/54；live 日志无本次改动相关 Traceback（8 条 ERROR 均为环境探测：
HEARTBEAT.md/todo.json 不存在、图像模态 LLM probe 400）。

Gateway 跨仓契约文档产出：specs/gateway/D_gateway-tenant-scoped-push-routing.md
（租户限定路由键、禁裸 session_id 回退、禁兄弟流终态暂缓与 team.stop 补丁）。

## 2026-12-09 Gateway 契约补丁 2：投递语义锚定 session 桶（含勘误）

针对 BUG-4（多标签页第二连接零帧），核对 agent_gateway 安装包
（commit `33f27d7`）后，契约文档 `D_gateway-tenant-scoped-push-routing.md`
新增"投递语义与边界澄清"一节：

- **投递语义（广播）**：状态帧必须到达该会话**全部活跃订阅连接**——承载是
  WebChannel session 桶 `_peers_for_session`（web_connect.py:659；发起连接
  不在时 1768-1789 落桶），不是 SessionSharingRegistry。
- **连接进桶契约复用**：握手占位 sid 注册（:2283 注释"首条 chat.send 携带真实
  session_id 时会 re-register 覆盖"）→ 带显式 session_id 的请求 re-register
  （:2725-2741）；状态帧路由不得新建平行"会话→连接"映射。
- **边界澄清（路由表 ≠ 会话状态）**：session 桶与 SessionSharingRegistry 均为
  传输寻址表（后者只服务 team/robot fan-out），不违反"Gateway 不处理会话状态"。
- **勘误入档**：此前以 `[Registry] register ... member=GodView` 日志作为状态帧
  广播证据不准确（GodView 注册只证明 registry 在运行）。BUG-5"假成功"与
  BUG-4 的归属定位据此修正：第二连接不在桶内（未 re-register）或 Gateway
  状态帧路由未走 session 桶，二者之一。

验收新增：同一 session 多标签页/刷新重连，第二连接与发起连接收到同一
`runtime_state_revision` 帧；第二连接零帧即失败。

## 2026-12-09 BUG-3 补日志复验：清算链路成立，REPRO 判定撤销（补丁 1）

对 BUG-3（强杀 worker 零帧静默）补 11 处诊断日志后真实栈决定性复验，
M1 覆盖矩阵补如下条目与前提声明：

**M1 矩阵补充（worker 进程死亡清算）**：worker 进程死亡时，Supervisor 必须清算
该 worker 的**全部在途 dispatch**——`_fail_pending` 以 `WORKER_CLOSED` 终结每个
pending future，dispatch future 终结后 Front 的 dispatch finally 链
（`_settle_unclaimed` → `_publish_committed_projection`）必然执行，把"无事实"
受理结算为 `interrupted(execution_not_started)` 并推版本化 idle 帧。

**前提声明（原方案缺陷所在）**：dispatch future 的终结由 Supervisor 清算保证
（EOF 块无条件 `_fail_pending`），不依赖 IPC 自然断开——pipe 句柄被子进程持有、
EOF 迟到时由 watchdog（30s 心跳超时）兜底关闭连接触发同一 EOF 块；两条路径
都先于任何"无限等待"。Front 结算只依赖 future 终结，不依赖进程退出确认
（`exited` 只决定是否额外跑 `reconcile_exited_owner`）。

**复验证据**（`scripts/verify_bug3_worker_kill.py` + 11 处日志）：
- A 变体 kill 后 **0.5s** 版本化 `interrupted(worker_exited)` rev4 到客户端；
  B 变体轮已完成（succeeded rev4）kill 后同样收敛。
- 无事实窗口实测 **~50ms**（受理 rev1 12:06:12.610 → worker queued rev2
  12:06:12.662），真实栈 kill 无法命中；两条确定性单测钉死该窗口：
  - `test_front_phase1::test_worker_kill_without_execution_facts_settles_admission_interrupted`：
    Front finally 结算 interrupted(execution_not_started)，busy/idle/幂等重发 3 帧
    全部入回放窗口；
  - `test_supervisor_forwarding::test_worker_exit_without_worker_owned_facts_fails_pending_and_leaves_admission_to_front`：
    Supervisor 只终结 future，不代写 front-owned 事实、不推状态帧。
  受影响面回归 161 passed。
- 原"Supervisor 检测延迟 ~25s"勘误：两次真实 kill 均 ~1s 内清算完成。
- 原 S6 REPRO 为判定机制误判：`recovery_pending=True` 时服务端移除顶层
  `is_processing`，S6 的 FIXED 条件（要求 `runtime.revision` int）永不成立；
  已修（快照可信且 idle 即 FIXED）。

**新增诊断日志**（复核用，全部 WARNING）：Supervisor
`worker_eof_settle`/`fail_pending`/`dispatch_future_failed`/
`dispatch_future_settled`/`exited_owner_reconcile`；Front
`admission_persisted`/`settle_unclaimed enter|settled|skipped`/
`committed_projection_publish|none`/`committed_state_push`；store
`settle_unclaimed skip(admission=...)`；worker
`execution_fact_committed`（worker 日志在独立 stderr 文件，
`C:\Users\Administrator\.jiuwenswarm\run\worker-logs\runtime-worker-*.stderr.log`）。

## 2026-12-09 第二轮修复落地：5 项修复 + BUG-1 泄漏点改判

按"补日志→定位→修复→验证"完成五项（team 项外包）：

- **BUG-7 FIXED**：`wire_truncate.py` record_id 改 `request_id:<内容哈希前12位>`
  （无 id 兜底 `hist-<哈希>`，显式 id 保持原键）；4 条回归单测（含显式 id 兼容、
  相同内容键可互换）。
- **BUG-6 FIXED**：前端 `sessionLive.ts retainBubblesArrivedDuringHistory` 按
  `inputRequestId` / `outputOrder.requestId` 与历史互斥去重（活气泡本地 id 与
  历史重建 id 永不相等的根因）；4 条前端测试 + tsc 干净（`test:session-live-retain`）。
- **BUG-5 FIXED**：Gateway 空壳 `_chat_interrupt` 加 intent 白名单（未知 intent
  ok=False 拒绝，payload 与 AS 同形）；S5 实测 REPRO→FIXED。权威 diff 交付
  Gateway 契约文档补丁 A。
- **BUG-4 FIXED**：Gateway `_send_message` 对 metadata 带
  `runtime_state_revision` 的状态帧改 session 桶广播（ws_id 精确寻址仅状态帧
  跳过）；双连接脚本 REPRO→PASS。权威 diff 交付补丁 B。
- **BUG-1 部分**：coordinator 兜底级联改 shield 独立任务（二次取消不再切断，
  确定性回归 `test_producer_cascade_survives_consumer_double_cancel` 复现历史
  切断点）。**泄漏点改判**：插桩实测串轮轮次 cancel 链完全健康
  （timed_out 空、producer 同毫秒终结），新轮 final 仍为旧轮答案——泄漏在
  deep adapter 共享交互流的 run 窗口（`attach_output()` 后新 run 的
  run_answer_deltas 吃到旧 run 尾巴）。方案补丁 3（attach 后按本请求 run 边界
  skip-fence，需 core run 边界契约）待实现。

**验证**：后端回归 104 passed（coordinator 全套含新测试、wire_truncate、
supervisor、store、front replay）；前端 tsc + 4/4；真实栈 S4/S5/S6/S13 +
双连接脚本：S5/S6/S13 FIXED、BUG-4 PASS；S4 维持 REPRO（泄漏点已改判，
待补丁 3）。Gateway 补丁打在本仓 venv 安装包，权威 diff 在契约文档；
venv 重装会覆盖。

## 2026-12-08 M3 目标 2：迁移窗口关闭（生产拆除完成，测试待重写）

用户确认无混合部署（全新交付）。useWebSocket.ts 生产拆除已生效：
handler 入口无版本帧一律 `ignored_unversioned_frame` 忽略；尾部全部
`!committedState` 守卫分支删除（loading history/org stopped/team cancel/
switching mode/restored replay/round guard accepts/observe/claim/
relight/completed resume/paused/newTurn 非版本 setProcessing）；
restoreForegroundFromSnapshot 收敛为仅版本化应用（legacy relight 块删除）；
`mayProcessingTrueFrameRelight` 与 `ProcessingRoundGuard` 生产引用清零
（import/ref 删除，interruptSettleGuard.ts 类体待下轮删除）；
`finish` 的 claim 幂等由投影 revision 单调性替代。
tsc 干净；chat-terminal 4/4、ws-event-dedup 22/22 保持绿。

**进度**：loadProductionCallback.mjs 的源码锚定不变量已更新
（`setProcessing(sessionId, isProcessingNow)` →
`applyCommittedProcessingState(sessionId, committedRevision, payload.is_processing)`），
加载失败全清。****session-input 136/138**（自动注入方案）：mount 的 receive helper 自动
为 processing 帧注入递增 revision（显式/legacy_frame 除外），一处改动
覆盖全部用例。发现并修复：loading-history 守卫是真实语义（误删已恢复，
入口前置 + Goal 终态豁免 + isGoalStreamTerminal 重复声明清理）。

**剩余 2 条真缺口已解决**（starting label ×2）：根因不是 turn 时钟收尾
缺失，而是测试帧 revision 硬编码撞车——mount 自身注入 busy(original)
（auto rev 1），测试中途 idle(original) 消费 auto rev 2，末帧硬编码
`runtime_state_revision: 2` 不高于已提交 revision 2，被判
`ignored_stale_committed_revision` 丢弃（日志实锤）。修法：去掉硬编码，
交给 receive helper 自动注入（rev 3 > 2）。taskClock 假说作废——帧
应用后 variant 'finished'、elapsed '2.50s' 直接成立。session-input
**138/138 全绿**。提交前全量回归暴露 ack 套件 2 条回归
（idle-during-history / completion-effects）：loading-history 入口守卫
不能拦**已完成轮**——HEAD 契约本就带 `!completedLiveRound` 豁免
（版本化 idle + is_complete + 非回放），恢复守卫时漏掉了它。已补回：
普通 idle（无 is_complete）加载期仍忽略（Goal 终态豁免、回放帧走
revision 门），completedLiveRound 直接落 revision 门，效果由
`isLoadingHistory → return` 推迟到加载结束（revision 单调性保证只跑
一次）。ack 86/86、session-input 138/138、tsc 干净。原 ack 已全绿 59/59**（重写方案验证完毕）：帧补
`runtime_state_revision`（=帧序号），跨轮旧帧/重传帧用**更低或相同**
revision（旧轮终态提交更早、重传幂等由 revision 单调性取代 claim），
陈旧帧不得高于新轮 busy。session-input 剩 23 条（队列排空/steering/
MoA/重放引导等场景各异）沿用同一配方。原 ack 44/59、session-input 115/138——剩 38 条需要给帧补
`runtime_state_revision` 并按场景调整（含 2 条"任务用时"正则、
"old Goal final cannot close the ordinary turn" 等语义断言）。
原 **待重写 51 条旧契约测试**（均为喂无版本帧的旧守卫场景）：
webClientRuntimeAck 28 条 + sessionInput 23 条。重写模式：帧 payload 补
`runtime_state_revision`（沿用已建立的事实提交/版本化帧模式）；
guard 专属断言（round guard 拒绝、settle 窗口、claim 一次）改为投影
revision 断言或删除。**Phase B 已完成**：interruptSettleGuard.ts 整体
拆除（仅保留 shouldReportWorkerInterruption，webClient.ts 仍在用）——
ProcessingRoundGuard 类 + mayProcessingTrueFrameRelight + 全部私有
helper（processingRoundIdentity/executionIdentityNode/
snapshotExecutionLinks/expandExecutionIdentities）删除，生产引用零；
其语义由 revision 单调性接管（陈旧 busy 快照 revision 必低于收尾提交，
restoreForegroundFromSnapshot 单门拒绝；合成无版本帧被
ignored_unversioned_frame 拦截）。guard 专属测试文件 335 行仅保留
shouldReportWorkerInterruption 4 断言（新协议接管由 ack 套件的
cursor-recovery 8 场景 + idle-during-history 覆盖）。
ack 87/87、session-input 138/138、tsc 干净。净删 669 行。

## 2026-12-09 三处检视发现收口

- 个人版保留原 PID 与进程启动身份对账。企业共享 profile 下停用 Front 启动时的本地 PID 扫描，也不按其他 Front 的进程标记直接结算受理。Supervisor 仍可按直接确认的 Worker 退出对账。企业 Front 离线期间产生的孤儿执行需要跨 Pod 所有权失效证明才能自动收敛。
- Team 常驻轮次在明确的收敛分支经 Runtime registry 停驻。通用 _deliver 不再从出站帧触发持久状态迁移；无人订阅时，成功轮次先收到待写正文的持久化回执。带订阅者的历史仍由其现有投影流水线写入，本次未新增该流水线到轮次停驻点的持久化回执。
- Worker 桥与服务端主动推送不再查询当前投影并为旧帧补写 revision。版本由状态生产者在提交后赋值，旧传输帧保留原有字段。Worker 桥同时移除了旧 false 的延迟重发队列。
