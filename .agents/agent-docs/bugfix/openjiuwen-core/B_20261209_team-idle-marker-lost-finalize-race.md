---
id: B_20261209_team-idle-marker-lost-finalize-race
title: Team 轮次未提交带版本的空闲状态，客户端持续显示执行中
type: B
author: douran
author_email: douran1@huawei.com
author_note: 本仓首次新增此文档的提交为 47c558fdc，作者为 douran。
modules: [agent-server, session-management]
files:
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/execution_registry.py
designs: null
design_note: 原文关联的是实施记录中的复核场景和复核清单 BUG-2，未直接声明修复归属的设计。
related: [F_20261207_1601_session_state_demolition, RECHECK_20261209_live-stack-bugs]
---

# [Bug] team.idle 标记与 leader 答复双双未出站，team 轮次永久卡在「执行中」（根因待定）

- **组件**：jiuwenswarm agentserver（team 收敛路径 × 版本契约集成断层）；~~openjiuwen core~~（已排除）
- **安装版本**：openjiuwen_runtime 0.1.21（site-packages 实体安装，非 editable；下文行号均为部署版实测）
- **严重级**：高（team 快轮必现，用户侧会话永久「执行中」）
- **状态**：**根因已定位（2026-12-09 14:29 带全链路打点复现证实）**。原"finalize_round 拆队丢标记"的 core 缺陷假设**被证伪**：core 侧 armed → 入队 → 投递 → 消费分支全链路正常。真因是本仓 team 收敛路径不提交执行事实、终帧不带版本，被版本契约消费者忽略。
- **关联下游 issue**：jiuwenswarm R-206 / R-111 / R-172（team 轮不收敛族）

## 现象（用户可见，已证实）

team 模式会话发送短消息后：
1. 客户端收到版本化 busy 帧（带 revision）；
2. 答复文本正常产出并投递（`[LLM] content_len=7` → 消费端 `received=70 type=answer` → `chat.delta` 广播 `delivered=True`，14:29 复现证实）；
3. **事实侧永不提交 idle 终态、revision 永不推进 → 版本化 idle 帧不存在**，版本契约消费者（web 前端 / recheck）忽略无版本的 lamp 帧 → **永久「执行中」**；
4. 只有发生无关事件（如 worker 进程死亡触发对账 interrupted）会话才会被动收敛。

## 证据可信度分层（本次复核关键修正）

| 来源 | 可信度 | 说明 |
| --- | --- | --- |
| `team_logger`（loguru，core 侧） | ✅ 可信 | `team went idle` 等出现在 swarm 日志 |
| gateway `ChannelManager` dispatch / Supervisor / Front | ✅ 可信 | 出站帧的唯一权威记录 |
| **team_helpers 的 stdlib `logger`（INFO）** | ❌ **不可见** | worker 进程内该 logger 无 INFO 落点（worker 诊断 handler 仅收 ERROR，且包 logger 不向 root 传播）——`[TeamHelpers] team went idle: original_event=team.idle`、`stream ended/cancelled`、`stream progress` 等即使执行过也**不会出现在任何现有日志里** |

因此**不能**用"[TeamHelpers] 分支日志 0 命中"推断标记未到达消费分支；出站判定只能依赖 gateway dispatch 日志。

## 证据时间线（session web_1a25881dfca_48e8a686175b，仅 log 锚定事件）

| 时间 | 事件 | 证据 |
| --- | --- | --- |
| 09:53:56 | chat.send 受理；busy 帧 `chat.processing_status` 经 ChannelManager 正常出站（2 条 dispatch） | gateway dispatch 日志 |
| 09:53:57 | leader `TeamAgent.stream` 启动（全日志唯一一次 leader 流启动） | `[team-leader] stream start, role=leader` |
| 09:54:01 | agentserver 消费者收到 4 帧 chat.reasoning（`received=4`） | `[AgentServer] team runner first model output`（server_logger，可信） |
| 09:54:02 | 模型产出 7 字答复（content_len=7）；OuterLoop iteration=1 completed；checkpoint save（agent_finished）；**`[NativeHarness] phase running -> idle`** | log 锚定 |
| 09:54:04 | idle 去抖（部署版 `_TEAM_IDLE_DEBOUNCE_SECONDS = 2.0`，stream_controller.py:64）触发：core 打印 `[team-leader] team went idle: {'team-leader': 'ready'}`（stream_controller.py:628，**日志在入队之前，仅证明到达发送入口**） | team_logger |
| 09:54:04 之后 | **gateway 侧 0 条 chat.delta / chat.final / 终态 processing_status 出站**（对照会话 10:00:43 同类帧均有 dispatch 记录）；事实停留 running | gateway dispatch 日志缺席 |
| 10:07:59 / 10:09:29 | leader coordination 仍在轮询 mailbox（**运行时未被拆除**） | `[RailChain] coordination_poll_mailbox` |
| 10:25:36 | worker 被杀 → `execution_interrupted`（rev 4, is_processing=False）→ 收敛；悬挂的 chat.send 执行请求 `req_rc_93788eebf9` 返回，`duration_ms=1900537` ≈ 31.7 分钟 | supervisor / Front 日志 |

**原报告删除项**：原时间线中"~09:54:02 `finalize_round` 执行 `stream_queue = None`"一行的证据栏原本就标注"代码路径（无日志）"——它从未被日志证实，且与 09:54:04 计时器未被打断的事实矛盾（见下），已删除。

## 已证实的关键事实（含部署版代码定位）

1. `emit_team_idle` 守卫只有 `if self.stream_queue is None: return`（stream_controller.py:652-670），静默无日志。
2. 全代码库仅一处 `stream_queue = None`：`finalize_round`（coordination/kernel.py:889），而 finalize_round 只在
   `TeamAgent.stream()` 的 finally 执行——即只有消费生成器退出/被 aclose 才会跑（team_agent.py:1120-1141）。
3. 两条 teardown 路径（`stop()` :325、`close_stream()` :520）都会先 `cancel_team_idle()`。
   **09:54:04 计时器未被取消地触发了** ⇒ [09:54:02 武装, 09:54:04 触发] 区间内**没有发生过任何 teardown/finalize**。
4. 部署版 `_forward_outputs` 在 harness `outputs()` EOF 时**静默退出**：不放 None 哨兵、不关流、无日志（stream_controller.py:341-377）。
5. Runner 桥接层是纯透传：`async for chunk in agent_stream: yield chunk`（core/runner/team_runner.py:431-435），不过滤 team 标记。
6. 部署版 `TeamAgent.stream()` 对 marker 无过滤、全量 yield（team_agent.py:1170 `_consume_stream_queue`）。
7. agentserver 侧消费者 `_consume_stream_with_query` 以 `asyncio.create_task` 发射后不管方式运行（team_helpers.py:4059-4062），
   chat.send 请求方持有独立 `request_queue`；其 finally 有 EOF 兜底（非取消退出且无终态时补发 `processing_status(false)`），
   但该兜底日志走 `logger.info` —— **在本部署中不可见**，兜底是否触发过无法从日志判定。

## 根因（2026-12-09 14:29 带打点复现最终定位）

复现会话 `web_1a2597df4b3_8704d0307631`（S13，栈 14:24:08 起、补丁全部生效），`[DIAG]`/`[TRACE]` 全链路：

```
14:29:16 [Front] admission_persisted revision=1 is_processing=True（busy 事实提交，版本帧发布）
14:29:25 [LLM] content_len=7（答复产出）
14:29:25 [TRACE] consumer chunk received=70 type=answer（答复帧到达消费端）
14:29:25 [DIAG] idle marker armed: debounce=2.0s
14:29:27 [DIAG] team.idle marker ENQUEUED (qsize=1)      ← 无 DROPPED warning：队列活着
14:29:27 [TRACE] consumer chunk received=71 event=team.idle ← 消费端收到标记
14:29:27 [TRACE] team.idle branch entered                 ← 分支执行
14:29:27 [TRACE] _deliver broadcast done delivered=True   ← 终态 lamp 帧广播成功
（此后事实侧 0 条提交，revision 停在 busy 值，客户端 idle=None → REPRO）
```

**结论：三层都通，断在第四层。**

1. **core 侧正常**（H1 证伪）：idle 标记 armed → ENQUEUED → 消费端 received → 分支进入，全链路无丢失。
   core 的 `emit_team_idle` queue-None 分支本次未触发。
2. **帧投递正常**（H2/H3 证伪）：answer 帧（received=70）与 team.idle 帧（received=71）都到达消费端；
   终态 lamp 帧广播 `delivered=True`。上午"消费链停转/投递失败"的推断是日志不可见造成的误读。
3. **真因（本仓缺陷）**：team 常驻流的收敛路径**不提交执行事实**——
   - 事实停在 busy（`revision=3` 之类），没有任何 idle 终态提交，revision 永不推进；
   - `team.idle` 分支广播的 `_quiet_round_status_payload`（team_helpers.py:3525）**不含 `runtime_state_revision`**；
   - 按本仓 M3 版本契约，无版本帧被消费者忽略（web 前端与 recheck 的 `collect_state` 均只认带整数 revision 的帧）；
   - 结果：版本化 idle 帧永远不存在 → 客户端永久「执行中」。
   - "31.7 分钟卡死"完全由此解释：事实无终态 + 无版本化终帧，与标记是否丢失无关。

## 修复方向（最小改动，待确认后实施）

在 `team.idle` 分支（team_helpers.py:7110ff）广播 lamp 帧的同时**提交 idle 终态事实**
（走既有事实提交管线，revision 推进后由 worker commit sink `_publish_committed_state` 发布版本化 idle 帧）。
leader 流 EOF 兜底（finally 路径）同理需要补事实提交。仅给 lamp 帧手工附加当前 revision 不成立——
事实不提交就没有新 revision，会违反版本单调门。

## 修复记录（2026-12-09 14:53 已实施并真栈验证）

- `execution_registry.py`：新增 `mark_waiting_for_input(handle)`——走 `_commit_before_change`
  提交事实后再改内存态（与 mark_running/mark_waiting 同款模式）。
- `coordinator.py` `mark_session_waiting_for_input`：直接赋值改为经 registry park（事实随 park 提交）。
- `team_helpers.py` `_deliver`：终态 lamp 帧（`is_processing=False and is_complete=True`）出口统一
  调用 `report_round_state(running=False)`——team.idle / team.completed / goal.blocked / EOF 兜底 /
  resume 失败等所有收敛路径都经过这一出口，单一接入点覆盖全部收敛形态。
- 幂等：registry 层 RUNNING→WAITING_FOR_INPUT 单向守卫 + store.apply 对相同 (state, reason) 不重复 bump。
- 验证：
  - 单测 `test_team_round_park_commits_waiting_for_input_fact`（park 必须提交事实 + 重复 park 零提交），59 passed；
  - 真栈 S13：**FIXED — busy rev3 → idle rev4**（worker stderr：`queued rev2 → running rev3 → waiting_for_input rev4`）；
  - 回归 S1 baseline：FIXED（非 team 路径无影响）；
  - 持久流 park 后按设计保持存活（keepalive 继续），下一轮 resume 正常。

## 修复方向废弃记录

原三个 core 侧修复建议（flush 标记 / no-op 告警 / 事件总线旁路）中，仅 **no-op 告警**仍有价值
（可观测性，1 行，本次复现已顺手加上并保留在部署版）；前两项针对的 core 缺陷不存在，废弃。

## core 侧确定成立的次级缺陷（无论根因落在哪层都应修）

1. **`emit_team_idle` 的 queue-None 分支静默**（stream_controller.py:653）：打一条 warning 即可让本类问题可观测。
2. **forwarder EOF 无哨兵**（stream_controller.py:341-377）：harness 输出流结束后既不放 None 也不留痕，
   消费者只能永远等待——与 idle 标记"流保持打开"的设计叠加后，任何消费端停转都会变成无限挂起。
3. 防抖计时器与 teardown 的耦合缺口：`stop()` 只取消转发器、不解绑 harness 的 on_state 订阅
   （stream_controller.py:209 订阅后无解绑），teardown 后到达的 IDLE 边沿可重新武装计时器、写入已死队列。

## agentserver 侧伴生缺陷（本次复核新发现）

- worker 进程内 team_helpers 的 INFO 日志完全无落点（`jiuwenswarm` 包 logger 不向 root 传播，
  诊断 handler 仅 ERROR）：EOF 兜底、idle 分支、stream ended/cancelled 全部不可观测。
  这是"卡死无任何日志"的直接原因之一，先修可观测性再谈定位。

## 设计确认（开发，2026-12-09）

开发确认：**空 team + leader 直接回复，收敛就看 team.idle**——无任务场景的收敛信号就是 idle（只看成员是否全部空闲）。
因此本场景是设计明确支持的主路径，标记丢失即设计承诺的收敛路径失效，不存在"输入形态不合法"的豁免。

## 取证计划执行记录（2026-12-09 14:29）

原计划（core emit 插桩 + 消费链逐帧打点 + 复现判别）已全部执行，判别结果见上文"根因"：
core 插桩（部署版 stream_controller/kernel 加 `[DIAG]`）+ team_helpers 逐帧 `[TRACE]`（server_logger，可信落点）
+ S13 复现 → 三层（core 标记链 / 帧投递 / 广播）全通，断点定位在事实提交与版本契约断层。
打点保留在部署版与工作区（core 备份：/tmp/core-backup-20261209），修复验证期间不动。

## 修复建议（待根因判别后收敛；core 侧两条无论如何成立）

1. `emit_team_idle` queue-None 分支打显式 warning（可观测性，成本 1 行）。
2. forwarder EOF 时写一条 debug/放哨兵的策略需要与"流保持打开"语义一起重新设计——
   当前"EOF 静默 + 永不关流"组合把所有消费端故障都放大成无限挂起。

## 关联

- jiuwenswarm 侧复核记录：[F_20261207_1601_session_state_demolition](../../feature-impl/F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md)
  「2026-12-09 真实栈全量 issue 复核」与 [真实栈复核 Bug 清单](../RECHECK_20261209_live-stack-bugs.md) BUG-2
- 复跑脚本：`scripts/recheck_issues.py S13_team_two_rounds`
- 复核修订记录：2026-12-09 第二轮复核推翻原"finalize 先拆队"因果链（证据：计时器未被打断地触发、
  coordination 存活至 10:07、gateway 出站判定为权威、team_helpers INFO 日志在本部署不可见）
