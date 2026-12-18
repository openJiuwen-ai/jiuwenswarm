---
id: D-20261207-1057-session-execution-state-boundaries
title: 会话执行状态、事件缓冲与故障恢复分层设计
slug: session-execution-state-boundaries
type: D
status: in-development
stage: active
approved-date: 2026-12-07
author: douran
author_email: douran1@huawei.com
reviewers: []
created: 2026-12-07
updated: 2026-12-07
domain: core
modules:
  - jiuwenswarm/runtime/session
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/front
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/channels/web
tags: [session, execution, recovery, gateway]
scope: AgentServer 会话执行状态及其向 Gateway 和 Web Channel 的交付契约
related: [SDD-0029]
files: []
legacy_path: .agents/agent-docs/designs/active/D-20261207-1057-session-execution-state-boundaries/design.md
legacy_revision: ca01afe2c372265d281a207d7fdd547d909a7daa
legacy_blob: 61fe8e1a5b4ae635f93f2275e2f779489f3226f6
---

# 会话执行状态、事件缓冲与故障恢复分层设计

## 1. 基线与范围

基线为 2026-12-07 拉取的 upstream/develop，提交 094be3fa190f5827cfa82de623563decea969c5a。基线中的 [WorkerEventStore](../../../../../jiuwenswarm/server/worker/event_store.py) 会根据普通 chat.final 清除派发处理标记。[WorkerDispatcher](../../../../../jiuwenswarm/server/worker/dispatcher.py) 在订阅时重新聚合运行态，[Web](../../../../../jiuwenswarm/channels/web/frontend/src/services/webClient.ts) 则存在从快照合成状态帧的路径。这些入口使同一轮执行的状态可以由多个地方更新。

本设计固定四条跨层约束，覆盖单 Agent 和 Team 的统一出口。TeamManager、Runner 和单 Agent 的执行内部由现有模块负责。沿用 [SDD-0029](../../proposals/D_20260917_team-session-runtime-integration/design.md) 的 Runtime 生命周期边界，在 AgentServer 增补持久化、故障恢复与交付契约。保留旧集群接口的语义，chat.processing_status(false) 表示本会话当前执行已收尾，可以仍保留 Team 持久流以接收后续输入。

### 1.1 端到端数据流与提交顺序

Gateway 将请求交给 AgentServer Front；Front 先把执行受理记录和会话忙碌投影提交到权威状态存储，再确认受理并派发 Worker。Worker 内的 Team 或单 Agent 产生正文、工具结果及 Runtime 生命周期变化；AgentServer 将可恢复的结果写入会话历史，将执行变化和会话投影原子提交到状态存储。已提交的结果事件及状态帧进入 WorkerEventStore 的内存回放窗口，由 Front 以一致快照和订阅切点交付，经 Gateway 传给 Web Channel。Web 只按 revision 应用状态，以事件游标衔接内容。普通 metadata.json 存会话配置，history.jsonl 存可恢复的会话内容；二者都不代替执行状态存储。

成功收尾的顺序为：可恢复结果持久化确认 → 执行终态及会话投影提交 → `chat.processing_status(false)` 等状态帧发布。若仍有其他忙碌执行，会话投影保持 busy，不发布本会话的 false。`chat.final` 可先于收尾出现，只表示一个输出段结束。

## 2. 边界一　WorkerEventStore 统一缓冲会话结果

- 所有会话的出站流式事件统一经 WorkerEventStore 发布，包括消息、工具结果以及已提交的状态变化。按已授权的会话作用域建立有界回放，含租户或工作空间隔离。游标绑定流作用域及 worker_instance；同一作用域内必须能识别交付缺口。未订阅其他会话产生的序号跳跃不能被当作本会话丢帧。
- WorkerEventStore 负责顺序、回放和过期检测。缓冲追加、驱逐、IPC ACK 与响应协程退出均不得改变业务执行状态。chat.final 只交付结果或分段，独立于执行完成和传输关闭。
- Runtime 生命周期入口提供执行受理、开始、等待、续跑及结束变化，使用稳定的 execution_id 和 request_id。AgentServer 将这些变化提交到会话执行状态存储。并发执行各自退场，只有会话级忙碌判据变化时才更新 is_processing；状态变更可以独立于有无订阅者发生。
- 排队和运行的执行计入忙碌。停驻等待用户输入、暂停和终态的执行单独表达，停驻本身不计入忙碌。等待控制期间若执行仍被 Runtime 判定为运行，则仍计入忙碌。适配层必须显式报告相关生命周期变化。持久在线的 observer、响应 handler 和传输流均不计数。

## 3. 边界二　Front 交付同一个状态视图

- 会话状态存储是权威来源。每次对外可见的执行状态变化按会话原子提交会话投影并分配递增 revision，投影包含 is_processing、生命周期信息和结果原因。Worker 发出的状态帧与 Front 上送的查询快照使用这个已提交投影，禁止根据活跃请求、流收尾或本地缓存重新计算。若最后一条执行结束且会话转空闲，兼容状态帧为 chat.processing_status(false)。
- 事件游标用于回放和去重，revision 用于比较同一会话的状态新旧，两者独立。revision 跨 Worker 更替保持单调。同一 revision 的帧与快照必须一致，重复应用幂等，低版本不得覆盖已应用的高版本。
- 建立订阅时由 AgentServer 给出一致的快照与订阅切点。切点之后的有序事件先追平再接实时流，建立期间的新帧必须排队或通过回放补齐。如果需要重建历史，则同时提供可衔接的历史位置或等效去重语义。回放不可用或窗口过期时显式返回缺口，由客户端走服务端提供的重建路径。
- IPC 暂断且 Worker 生死未确认时，Front 报恢复中，最后一次已提交的状态可供展示。连接错误、快照超时和查不到内存记录都不能直接变成 idle、成功或失败。若有序帧无法投递，必须显式暴露缺口或结束连接以触发重订阅。

## 4. 边界三　Worker 故障按已提交状态恢复

执行记录至少包含会话作用域、execution_id、request_id、所有权代次、生命周期状态、终态原因和关联的会话状态版本。会话投影与执行状态变化必须具有同一原子提交边界。业务受理确认和终态发布都晚于对应提交，重复请求通过已有业务标识查已受理记录，恢复过程不得自动重发原输入。成功若承诺答案刷新后可见，成功提交前必须收到可恢复结果的持久化确认，并用执行或请求标识关联该结果。

| 故障情形 | AgentServer 的恢复结果 |
| --- | --- |
| 投递断链，原 Worker 仍健康 | Supervisor 校验身份并重连原 Worker，按原游标补送，实际执行继续。 |
| 已提交终态，推送前 Worker 退出 | 保持原终态。Front 可从持久状态恢复并发布同版本状态或返回权威快照。 |
| 原 Worker 确认退出，执行尚无终态 | 以持久化记录盘点受影响执行。有明确 checkpoint 和可验证续跑契约时才能接管，其余提交 interrupted，再发布新版本。部分结果保留已持久化部分。 |
| 旧 Worker 回连、恢复重试或新执行并发到达 | 所有权交接必须使用可校验的代次与条件写入。旧所有者的写入和发布必须被拒绝。恢复仅处理失效代次且仍未终结的执行，重复恢复幂等。 |
| 持久化失败、结果写入和终态提交之间崩溃 | 无法提交时不得确认受理或宣布终态成功。已写入的结果可恢复展示，是否算成功由已提交终态决定。没有终态的执行走上述对账路径。 |

WorkerEventStore 的完整帧窗口保留在内存。执行状态与其终态在持久介质上可恢复，发布异常可用同版本状态重建。跨 Worker 保证已持久化历史和执行事实的恢复，逐条重放所有旧正文增量需要另行定义产品契约。禁止仅凭历史中出现 chat.final 或仅凭新 Worker 的空注册表推断上一轮状态。

Worker 崩溃后，不得为了补齐输出而自动重新执行可能已有外部副作用的工具调用。只有 checkpoint 明确记录可续跑位置、外部副作用的幂等或去重边界可验证，且新所有者取得有效代次时，才允许继续；否则提交 interrupted，保留已持久化结果，由用户决定是否发起新请求。

## 5. 边界四　AgentServer 拥有持久化及恢复，渠道按协议工作

- AgentServer 负责写入和查询执行状态。Runtime 负责产生正常生命周期变化，Supervisor 在确认所有者退出后发起对账。会话业务数据按 workspace 和租户隔离，文件实现从仓库的工作空间路径函数派生并置于可在 Worker 和容器更替后访问的持久区域。具体存储选型须证明原子提交、崩溃持久性和跨实例条件更新，企业共享卷上的实现须通过实际部署语义验证。普通 metadata.json 与对话历史继续承载各自业务数据。
- Gateway 负责鉴权作用域、路由、重连和协议转换，保留 session、revision、stream identity、cursor 和缺口信息。任何因兄弟流、订阅切换或发送队列而产生的延迟，均不能静默丢弃已提交的终态或额外构造终态。
- Web Channel 按权威快照初始化并按序应用后续状态。历史加载与模式切换过程中暂存或独立应用状态事件，禁止吞掉结束帧。Web 使用官方恢复结果，禁止将 metadata 快照合成为实时处理帧，禁止以 chat.final、控制 ACK、轮询超时或本地守卫判定本轮是否结束。短暂的用户操作反馈可以独立于权威 is_processing 呈现。
- 迁移时通过协议能力区分新旧消费者。新契约打通后，在同一受控切换中停止该路径的 Gateway 状态合成与 Web 推断。旧历史和会话配置仍可读。无权威执行记录的旧会话在切换时等待显式迁移或服务端恢复判定，不能将记录缺失解释成旧执行成功或直接重发请求。

## 6. 验收条件与交接

| 验收场景 | 通过条件 |
| --- | --- |
| 单 Agent 和 Team 各完成一轮，Team 先发多条 chat.final | 两者共用缓冲与状态入口。结果正常展示，分段不清会话忙碌，最后一项忙碌执行结束后才出 false。 |
| 同会话并发两条执行，结束其中一条 | 快照与实时状态均继续 busy。结束第二条后状态只推进一次到 idle，重复结束无额外副作用。 |
| 新旧帧、快照乱序，或在历史加载和切换模式期间收到终态 | 最新状态生效。旧 true 无法重新点亮，旧 false 无法压灭新执行，最新终态不被页面流程吞掉。 |
| IPC 短断、同一 Worker 回放、缓冲过期各一次 | 原执行仍继续，无重复请求，能补的事件按序补齐。窗口过期有显式缺口，能由快照和历史重建。 |
| 注入终态已提交但未推送的 Worker 崩溃 | Web 恢复为已结束，成功答案仍可见，原请求未重发。 |
| 在终态提交前杀 Worker，随后重启 Front 并注入迟到的旧代次事件 | 有明确续跑契约才接管，否则上报中断。已提交历史可见，旧代次不能写回，新执行不受影响。 |
| Gateway 有兄弟流或发送超时 | 终态保持可交付。遇到缺口显式恢复，没有由 Gateway 或 Web 推断出的相反状态。 |
| 注入状态写入失败与重复恢复 | 未提交的状态不会被宣布为成功。对账只推进一次，不覆盖其他执行。 |

2026-12-07 用户明确确定四条边界，并要求收口文档后开始改代码。四条边界及本节验收条件作为开发依据；未确认具体存储实现、协议字段的最终落名、等待态在各入口的映射和迁移启用方式。这些选择在实现时须保留本设计的不变量，若改变目标边界则返回设计阶段确认。

开发交接以本设计标识 `D-20261207-1057-session-execution-state-boundaries` 为准。[本地转测文档](../../testing/D-20261207-1057-session-execution-state-boundaries/testing.md)定义场景与证据层级；其中[207 条验收 Issue 台账](../../testing/D-20261207-1057-session-execution-state-boundaries/cohort-207.md)冻结了 10 月 69 条、11 月 114 条和 12 月 24 条。历史复现并非新实现验收通过；开发时应按本节跨层契约补充自动化，再逐条更新台账的候选版本验证状态。

## 关联导航（文档迁移补充）

- [F_20261207_1601_session_state_demolition](../../../feature-impl/F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md)
