---
id: RECHECK_20261209_live-stack-bugs
title: 真实栈复核 Bug 清单（2026-12-09）
type: B
author: douran
author_email: douran1@huawei.com
author_note: 本仓首次新增此文档的提交为 47c558fdc，作者为 douran。
modules: [agent-server, session-management, web-ui]
files:
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/wire_truncate.py
  - jiuwenswarm/channels/web/frontend/src/services/sessionLive.ts
designs: null
design_note: 本清单汇总多个历史问题及跨仓复验结果，未明确指定整份清单归属的设计。
related: [F_20261207_1601_session_state_demolition, D_gateway-tenant-scoped-push-routing]
---

# 真实栈复核 Bug 清单（2026-12-09）

> 环境与方法：`jiuwenswarm-start debug --skip-build` 真实起栈（Web :6173 / AgentServer :19092 /
> Gateway :20001 / WebChannel :20000），模型 GLM-5.3-Flash。WS 直连脚本
> `scripts/recheck_issues.py`（19 场景）+ Playwright 真浏览器 `scripts/ui_recheck.py`（5 检查），
> 共 24 场景逐条驱动历史 issue 的用户可见症状。逐条判定：FIXED（不再复现）/ REPRO（仍复现）/ SKIP。
> 前置：本分支已合入 M0-M3 拆除（版本化契约、状态帧双点发布、回放窗口、recovery_pending 跳过回放）。

## 修复状态总览（2026-12-09 第二轮）

> **状态口径**：以下修复均已提交代码，但 issue **不标记"已解决"**——维持待复验/
> 观察状态，以复验或回归采样结果为准。验证证据见各 bug 小节。

| Bug | 提交状态 | 修复内容 |
|---|---|---|
| BUG-3 | 已提交修复，待复验 | 原 REPRO 判定撤销（清算链实证），S6 脚本判定机制修正 |
| BUG-7 | 已提交修复，待复验 | record_id 内容哈希唯一化（4 单测） |
| BUG-6 | 已提交修复，待复验 | 前端 requestId 去重（4 前端测试 + tsc） |
| BUG-5 | 已提交修复，待复验 | Gateway 空壳 handler intent 白名单（S5 实测通过） |
| BUG-4 | 已提交修复，待复验 | Gateway 状态帧 session 桶广播（双连接脚本通过） |
| BUG-1 | 部分（级联已修；泄漏观察中） | 级联 shield + 排队取消终止项补投；泄漏假设待桩下定案 |
| BUG-2 | 已修复（team 组） | team_helpers 收敛事实提交接入版本契约（commit 91d7aa7e13，S13 实测通过） |

**Gateway 仓同步**：BUG-4/5 的 Gateway 侧修复已同步到本地克隆
`E:/Projects/agent-gateway`（commit `7c2081184` 补丁 A、`4e1099027` 补丁 B，
基于 HEAD `05adde12c` 适配；仓内 web 通道测试 83 passed）。运行栈当前使用
本仓 venv 打补丁的旧 wheel（33f27d7），**重装会丢失补丁**——以仓内提交与
`specs/gateway/D_gateway-tenant-scoped-push-routing.md` 的"修复交付"节为准。
详细 diff 与适配说明见该文档。

## 确认仍复现的 Bug（7 项）

### BUG-1 ｜ cancel 不杀 producer，旧输出串入新轮（R-088）｜ 本仓 runtime ｜ 危害最高

> **2026-12-09 补日志复验与修复（部分落地）**：
> - **级联切断已修复**：`coordinator._run_stream` 的兜底级联改为 shield 独立任务——
>   消费者二次取消时级联转后台继续并完成终态登记（确定性回归
>   `test_producer_cascade_survives_consumer_double_cancel`，测试日志精确复现
>   历史切断点 "producer cascade detached under cancellation"）。
> - **复验发现定性升级**：插桩后的实测串轮轮次里 cancel 链**完全健康**
>   （`cancel_execution matched=1 timed_out=()`、producer 同毫秒终结），但新轮
>   final 仍是旧轮答案全文（数到15）——泄漏点**不在 coordinator 级联**，而在
>   **deep adapter 共享交互流的 run 窗口**（interface_deep.py:19091 `attach_output()`
>   后的 `async for`：新 run 的 `run_answer_deltas` 吃到了旧 run 在共享流上的
>   尾巴，`_assemble_run_answer` 把它合成进新 final）。台账原"级联被 CancelledError
>   切断"只是共因之一。
> - **取证状态（2026-12-09 补桩后）**：adapter 侧 4 桩（interaction attach /
>   run delta append(own_llm_started) / llm_call_start / input_received）已就位；
>   delta 门控后的 S4 ×3 全部干净（零 own_llm_started=False），run 窗口泄漏
>   **未获直接实证**，维持假设——桩在位，后续任何一次串轮将被直接证实/证伪。
>   另发现新变体（已修复）：**cancel 落在启动窗口（send 后 ~18ms）时 chat.send
>   dispatch 变僵尸**——事实已 cancelled 但 dispatch 永不终结（keepalive 每 10s
>   持续 5 分钟+，无终帧），cancel 时 adapter "no cached session adapter"。
>   根因：排队取消窗口里 produce 永不启动、终止项无人投递。修复
>   （commit `2c2e35104c`）：cancel_execution 终态化后对 produce 未启动的执行
>   经登记的消费者队列补投 CancelledError 终止项；回归测试在旧代码下 FAILED、
>   修复后 PASSED，coordinator 全套件 61 passed。
> - **方案补丁 3（待实现）**：attach 后按"本请求 run 边界"做 skip-fence——
>   本输入的 run 起点之前的共享流块一律丢弃（需 core 侧 run 边界标记契约）；
>   或取消路径排干旧 run 窗口后再放行新轮受理。
> - **验证口径不变**：cancel 后旧轮 delta 停止、新轮 final 只含新问题答案、无空 final。

- **用户可见**：轮中点停止后马上提问，新回答里拼接着被取消任务的旧输出。实测：
  发"数到5"→ cancel → 发"3+3等于几"→ 最终 chat.final 内容为
  `"1、2、3、4、5。  3+3等于6。"`（两轮内容同帧拼接），且尾随一个**空 chat.final**。
- **复现率**：3 次运行 3 次复现。
- **根因**（台账已有记载，仍存活）：cancel 的兜底级联被 `CancelledError` 切断，
  旧 producer 未被终止，其流继续产出并被计入新一轮消息。
- **层**：`runtime` cancel 级联（`runtime/service.py` cancel 路径 / 协调器取消）。
- **修复方向**：cancel 必须真正终止 producer（级联取消吞 CancelledError 的分支修复）；
  旧轮 final 与新轮内容按 request_id 严格隔离。
- **验证口径**：cancel 后旧轮 delta 停止、新轮 final 只含新问题答案、无空 final。

### BUG-2 ｜ team 首轮卡死：收敛事实不提交（R-206/R-111/R-172 家族）｜ team_helpers ｜ 已修复

> **2026-12-09 定案（team 组复核推翻原假设）**：真因不在 core 拆队竞态，而是
> **team_helpers 轮次收敛时未把 waiting_for_input 事实经 registry 提交**——
> 无事实可对账、终帧无版本被契约忽略。已修复并接入版本契约
> （commit `91d7aa7e13`）；原"core idle 标记丢失"定性作废，取证过程见
> `de7ec289ce` / `ae5d3e1658`。


- **用户可见**：team 模式发一条消息，轮次 busy 后**永久转圈**（实测 5+ 分钟 rev3 无任何进展、无终态）。
- **复现步骤**：`session.create {mode:'team', is_swarm:true}` → `chat.send` 任意短消息。
- **证据时间线**（session `web_1a25881dfca_48e8a686175b`）：
  - 09:54:01 leader 输出 4 帧 reasoning（stream_queue 存活）；
  - ~09:54:02 leader 本轮输出结束 → `finalize_round`（openjiuwen
    `agent/coordination/kernel.py:889`）把 `stream_queue = None`；
  - 09:54:04 idle 去抖触发，core 打日志 `[team-leader] team went idle: {'team-leader': 'ready'}`
    （`stream_controller.py:629`，**日志在队列检查之前**）→ `emit_team_idle()` 首行
    `if self.stream_queue is None: return`（`stream_controller.py:671`）→ **标记静默丢弃**；
  - AgentServer 消费端 `team_helpers.py:7110` 的 `team.idle` 分支 **0 次命中**
    （整份日志 `[TeamHelpers] team went idle` = 0），hold 分支（workflow running）也 0 次；
  - 执行事实停留在 running，从未 park/终态 → 投影永久 busy。
- **层**：**core（openjiuwen agent_teams）主因**——idle 去抖边沿（~3s）与
  `finalize_round` 拆队存在设计竞态，快轮必踩；`emit_team_idle` 静默 no-op 无日志。
  **AgentServer 次因**——leader 流 EOF 时若轮次无终态事实，无兜底 park/终态。
- **修复方向**：core 侧拆队前 flush 待发标记（或 idle 窗口内保持 queue 存活）+ no-op 打日志；
  本仓侧 leader 流 EOF/轮次结束检查执行事实，未终态则 park（`mark_session_waiting_for_input`）
  或提交终态——之后 dispatcher sink 自动发布版本化收敛帧。
- **验证口径**：team 首轮任意形态（含空 team）在 leader idle 后 ≤10s 内收到版本化终帧。

### BUG-3 ｜ 强杀 worker 后客户端零帧静默（R-117 家族）｜ 本仓 supervisor/front

> **2026-12-09 补日志复验：不复现（REPRO 判定撤销）**。11 处诊断日志
> （Supervisor EOF 清算链 4 处 + Front 受理结算链 4 处 + store skip 原因 +
> worker 事实提交 + 退出实例号）+ 决定性脚本
> `scripts/verify_bug3_worker_kill.py` 真实栈复测：
> - **A 变体**（kill 落在受理帧后）：kill 后 **0.5s** 客户端收到版本化
>   `interrupted(worker_exited)` rev4 帧，metadata converged
>   （is_processing=False, recovery_pending=False）。
> - **B 变体**（kill 前等待 runtime 注册）：轮已 succeeded，kill 后 0.5s idle rev4。
> - 清算链路全程可追踪：`worker_eof_settle(pending=1,exited=True)` →
>   `exited_owner_reconcile(recovered=1)` → `fail_pending` →
>   `dispatch_future_failed` → `dispatch_future_settled(code=WORKER_CLOSED)` →
>   `settle_unclaimed(skip admission=claimed)` →
>   `committed_projection_publish(rev4 interrupted)` → `committed_state_push`。
> - **检测延迟勘误**：两次真实 kill 均在 ~1s 内确认退出并完成清算，
>   原"诊断周期 ~25s"不成立。
> - **无事实窗口实测 ~50ms**（受理 rev1 12:06:12.610 → worker queued rev2
>   12:06:12.662），真实栈 kill 打不进去；用两条确定性单测钉死：
>   `test_front_phase1.py::test_worker_kill_without_execution_facts_settles_admission_interrupted`
>   （Front dispatch finally 结算 interrupted(execution_not_started) + 3 帧 +
>   回放窗口）与
>   `test_supervisor_forwarding.py::test_worker_exit_without_worker_owned_facts_fails_pending_and_leaves_admission_to_front`
>   （Supervisor 只终结 dispatch future，不代写 front-owned 事实、不推状态帧）。
>   受影响面回归 161 passed。
> - **原 REPRO 判定机制**：S6 的 FIXED 条件要求 `runtime.revision` 为 int 且
>   收到新 idle 帧；当 metadata `recovery_pending=True` 时顶层 `is_processing`
>   被服务端移除（None），FIXED 条件永不成立 → 机制性误判。S6 已修
>   （`recovery_pending is not True and processing is False` 即收敛）。
>   复核日志中仅有的两次 kill（09:48:05 无在途 dispatch、10:25:36 清算链完整
>   走通）均与本 BUG-3 症状对不上。

- **用户可见**：轮中 worker 被杀，纯帧消费方永久转圈（客户端直到主动查 metadata 才知道 idle）。
- **实测**：kill 后 90s 客户端零版本化帧；metadata 最终 is_processing=False
  （来自 admission claimed 不计忙碌 + 新 worker 空快照，而非 interrupted 结算）。
- **根因**：被杀轮次的 runtime 执行**在注册/落事实前即死**——无 worker-owned 事实可对账；
  admission 属于存活 front（按设计不结算）；在途 dispatch 死亡时 `settle_unclaimed` 未触发。
  Supervisor 检测延迟 ~25s（诊断周期）放大了窗口。
- **层**：`supervisor/runtime_supervisor.py`（对账侧任务 2402 行对"无事实"轮次无能为力）
  + front 在途 dispatch 的死亡结算缺口。
- **修复方向**：worker 死亡时对在途 dispatch 强制结算（front 侧 settle_unclaimed 补触发，
  或 supervisor 对"已知在途但无事实"的请求发布版本化 interrupted 帧到会话通道）。
- **验证口径**：kill 后 ≤40s 客户端收到版本化 interrupted/idle 帧。
- 附带实证：worker 死亡后 owner 存活对账对**已有事实**的执行结算正常
  （team 会话后被杀时正确提交 `interrupted(worker_exited)` 并收敛）——缺口只在"无事实"轮次。

### BUG-4 ｜ 双连接同会话状态帧只投发起方（R-181）｜ 本仓/Gateway 发布路由

> **2026-12-09 补日志复验：实锤，机制定位于 Gateway web 通道路由决策。**
> 决定性脚本 `scripts/verify_bug4_two_connections.py`：c1 发送 → c2 连入并对同会话
> 发 metadata 查询（c2 收到 rev3 busy 的权威 metadata，证明 c2 已绑定会话）→
> 轮终收敛后 c1 收到 rev1 busy ×2 + rev4 idle，**c2 全程 0 帧**（verdict
> FAIL(c2-zero-frames)）。Gateway 日志佐证：全部状态帧以
> `id=req_vb4_c1_*`（发起请求 id）派发——帧沿 chat.send 的流元数据携带
> 发起连接 `metadata.ws_id`，`WebChannel._send_message` 优先按 ws_id 精确投递
> （web_connect.py:1747-1753），**发起连接仍在时永不落 session 桶**
> （桶兜底仅在发起连接消失时触发，1768-1789）。契约补丁 2 的"投递语义 =
> 该会话全部活跃连接"与此直接冲突，修复点：状态类帧跳过 ws_id 精确寻址
> 或改为桶广播 + ws_id 去重。

- **用户可见**：两个浏览器/标签页看同一会话，只有发起请求的那个收到状态帧，
  另一个完全不知道轮次开始/结束——双开必现状态不同步。
- **实测**：c1 发送 → c1 收 busy(rev1)；c2（已通过 metadata 查询建立归属）全程零帧。
- **层**：状态帧发布路由（Front `_push_committed_state`/Worker bridge 按发起连接投递，
  未广播同会话订阅连接）。
- **修复方向**：状态帧按会话订阅广播（同会话所有活跃连接），或 Front 回放窗口
  在恢复查询时补齐（当前窗口已具备，需让第二连接的查询触发）。

### BUG-5 ｜ 未知 interrupt intent 静默假成功（R-126/R-127）｜ Gateway 外部仓

> **2026-12-09 补日志复验：机制修正——AS 的 ok=False 从未参与，请求根本没到 AS。**
> S5 重跑：客户端得到 `ok=True {"accepted": true, "intent": "bogus_intent"}`，而
> AgentServer 日志**零条** interrupt 记录（连 chat.interrupt 到达日志都没有）。
> 机制（读 Gateway 安装包 + 实测路由判定 route=forward）：
> 1. web 通道 `chat.interrupt` 空壳 handler（app_web_handlers.py:4299-4304，
>    注册于 6150）**无条件先回** `{"accepted": true, "intent": ...}`——无任何
>    intent 校验；
> 2. 该请求虽在 `_FORWARD_REQ_METHODS`（538 行）里被转进 message_handler
>    的转发循环（ReqMethod.CHAT_CANCEL 枚举值就是 "chat.interrupt"），但
>    CHAT_CANCEL 分支（message_handler.py:5929 起）只处理
>    cancel / supplement(带 new_input) / pause / resume 四种 intent——
>    **未知 intent 落不进任何子分支，静默丢弃**（无日志、不转发）；
> 3. 因此 AgentServer 侧白名单（handlers/chat.py:70）根本没机会运行；
>    原"AS ok=False 被吞"定性不成立——只有 fire-and-forget 路径（断连清理等）
>    才会吞 ok=False。
> 附带影响：web UI 的停止/暂停/补充输入全部走 `chat.interrupt`
> （useWebSocket.ts:2942），合法 intent 的转发由 CHAT_CANCEL 分支完成；
> 修复点在 Gateway：本地 handler 校验 intent（或透传 AS 拒绝），未知 intent
> 不得回 accepted:true。

- **用户可见**：`chat.interrupt` 带非法 intent 返回 `ok=true {"accepted":true,"intent":...}`，
  **之后无任何 `chat.interrupt_result` 反馈**——调用方以为停止成功，实际什么都没发生。
- **实测**：两次复现；AgentServer 侧校验（`handlers/chat.py:70` 白名单）的 ok=False 被吞。
- **层**：**Gateway（agent_gateway）**——`_send_interrupt_to_agent` fire-and-forget 提前 ack
  （`message_handler.py:6933`，"不阻塞转发循环"），包内无 intent 白名单。
  台账当时注明"WS 部分待跑"——本次即补上了该半边的复现。
- **修复方向**：Gateway 转发前按同一份白名单（`interrupt_intent.py:20`）校验并拒绝，
  或把 AS 的 ok=False 拒绝透传给客户端。已并入 Gateway 跨仓契约交付物
  （`specs/gateway/D_gateway-tenant-scoped-push-routing.md`）。

### BUG-6 ｜ worker 死亡恢复后用户消息 ×2（R-147/R-076 族 UI 层）｜ 本仓前端

- **用户可见**：轮中 worker 被杀、恢复收敛后，聊天区**用户气泡出现两次**
  （活气泡 + 恢复重建各一份）。实测 DOM 计数：同文本用户消息出现 3 次
  （1 次为侧栏条目标题，聊天区 2 次）。
- **层**：前端历史重建与活气泡的去重（`historyRestore` / 消息合并逻辑）。
- **修复方向**：恢复合并按 message_id/request_id 幂等去重活气泡。

### BUG-7 ｜ 同请求多条超大 chat.final 的 record_id 碰撞（#7719）｜ 本仓 wire_truncate

- **用户可见**：历史恢复正文跨条交叉拼接或整段丢失。
- **证据**：台账"局部复现"已证明冲突键（同请求两条 final 分别切 13/14 片共用同一 record_id）；
  本轮代码核对确认 `wire_truncate.py:383` 的 `record_id = full.get("id") or full.get("request_id")`
  与历史记录 id（`{rid}:{role}`）叠加后，同请求第二条 final 必然碰撞。
- **修复方向**：record_id 加每记录唯一区分度（内容哈希或行序），前端重组按新键。

## 已验证修复 / 不再复现（12 项）

| 场景 | 覆盖 issue | 证据 |
| --- | --- | --- |
| S1 普通轮终态 | R-072/R-117 家族根因 | busy(rev1)→final→idle(rev4) 单调；跨轮 rev5/rev8 |
| S7 断线重连对账 | R-162/R-118 | 重连 metadata 权威 busy(rev3) → 收敛 idle(rev4) |
| S8 goal 终态 | R-169 | goal_stream_terminal 帧 + 版本化 idle(rev4) |
| S2 pause 挂起语义 | R-033/R-082 | 现行设计=挂起不终止；resume 后同轮收敛（历史期望的 false 帧已非契约） |
| W1 非法 source | R-093 | 有终帧不卡住 |
| W2 缺 mode | R-136 | 有终帧不卡住 |
| W4 并发 history.get | R-147 服务端面 | 双成功（渲染去重由前端套件覆盖） |
| W6 快速连发 | R-016/R-195 | 排队串行，两条都有回复 |
| W10 pause/resume 循环 | R-143 | 双轮挂起恢复后收敛 |
| W14 并发双 cancel | R-039 | 收敛 idle(rev4) |
| UI 白屏 | R-078/R-080 | pageerror=0，消息/计时器正常渲染 |
| UI 红叹号持久 | R-141 | 刷新+重开后 `conversation-list-item__status-error` 徽标与错误文本都在（R-129 修复有效） |

## 边界观察（4 项，未定性）

- 执行中 archive 后 metadata 返回错误 `"session is archived"` 而非归档态快照——前端是否优雅处理待 UI 专项。
- 三并发 90s 窗口 1 条未收敛、最终全部收敛——并发变慢，非卡死。
- 不存在的 session_id 发送被自动建会话跑完——auto-create 设计行为。
- 停止控件为 icon-only（`lucide-square`）且无 aria-label——可访问性瑕疵。

## 覆盖声明

- 已驱动：24 场景（19 WS + 5 UI），覆盖约 15 个 issue 族。
- 未覆盖 ~90 条维持 cohort-207 清点的环境阻塞判定：企业部署（~20）、真实技能流（~25）、
  桌面/IDE/TUI/语音（~10）、Gateway 内部（~9）、偶现/长稳（~15）、UI 深度场景（部分可后续 Playwright 补测）。
- 复核脚本：`scripts/recheck_issues.py`（场景可单独重跑）、`scripts/ui_recheck.py`。
