# 错误终态帧出站后 run 未终止、会话 MCP 生命周期锁不释放，新消息撞锁被拒

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-14 |
| 严重程度 | 高——错误后整个会话不可用直至进程重启（事故会话 `officeclaw_1c2bea5fb067b30a342c14d6`，jiuwenclaw 1.11.0，2026-12-11） |
| 范围 | `server/runtime/agent_adapter/interface_deep.py` |
| 测试基线 | `test_error_terminal_outbound_guard.py`（16 用例：⑨ 停流 + HITL 豁免口径，含检视轮新增 4 例）+ `test_turn_complete_outbound.py`（⑨-2 排空窗口回归，8 用例） |
| 关联 spec | 暂无（终态停流契约此前无 spec 覆盖；口径承接 B_13） |
| Refs | #8387 |
| 定位报告 | 内部问题定位文档（2026-12-11 事故日志包分析：事故时间线 / 三仓演进 / 证据索引） |

## 现象

1. 任务执行中出 OA.05000061（思考循环恢复失败 / soft_stop 恢复耗尽）错误卡；
2. 用户点重试再次同错；之后**新消息**被 OA.05000050「上一个任务可能还没结束」拒绝
   （会话 MCP 生命周期锁 5s 获取超时）；
3. 任务面板显示「暂无任务」——与 busy 文案自相矛盾（面板显示的是被拒请求的空
   todo 快照，与占锁的旧 run 不是同一对象）；
4. 直到 09:39:51 AgentServer 进程重启，会话才恢复可用。

事故时间线（sidecar 本地 UTC+8）：

| 时刻 | 事件 |
|---|---|
| 09:36:21 | 请求 `9a7963b6` OA.05000061 错误帧出站；**28ms 后**出现新 pre_llm——错误帧出站后 run 继续续跑 |
| 09:38:42 | 第二帧 chat.error 被 relay 按 late delivery 丢弃（同一请求已终结） |
| 09:39:51 | 进程重启，run 才 cancelled，锁才释放 |

对照组 `40b364f7`：同错误码但锁正常释放——差异在于该轮无 follow-up 续跑。

## 复现条件（事故会话实证）

场景：obs-wiki 技能驱动的 Obsidian 知识库「L2 薄页补全」批任务——单条用户消息
驱动 6 步长流水线（入链重建 → 素材检索 top12 → dry-run 写盘 → validate R1-R10 →
bench 复算 → 6 领域 MOC 回填），预计多轮长执行（事故首轮 707s / 8 轮 LLM /
13 次工具调用，模型 openpangu-2.1-pro）。

用户 prompt（原文摘录；错误卡「重试」时同文原样重发，第三条消息加前缀
「先核查一遍下面的指令有没有问题，如果有问题修改后执行：」）：

> L2 batch15 薄页补全完整6步流水线：①全文差法重建入链，候选集限定概念/
> 目录，inbound 5-9，排除 batch1（l2-batch1-final-2026-11-26.json）与
> batch2（l2-batch2-final-2026-11-27.json）与 batch3（l2-batch3-final-2026-11-27.json）
> 与 batch4（l2-batch4-final-2026-11-30.json）与 batch5（l2-batch5-final-2026-12-01.json）
> 与 batch6（l2-batch6-final-2026-12-02.json）与 batch7（l2-batch7-final-2026-12-03.json）
> 与 batch8（l2-batch8-final-2026-12-04.json）与 batch9（l2-batch9-final-2026-12-05.json）
> 与 batch10（l2-batch10-final-2026-12-06.json）与 batch11（l2-batch11-final-2026-12-07.json）
> 与 batch12（l2-batch12-final-2026-12-08.json）与 batch13（l2-batch13-final-2026-12-09.json）
> 与 batch14（l2-batch14-final-2026-12-10.json）已修 560 页，入链降序页名升序
> 取 40 页，落 l2-batch15-final-2026-12-11.json；②检索库内素材句每页 top12
> hits，落 l2-batch15-material-2026-12-11.json；③dry-run 验证字符数≥600 后
> 备份写盘（每批 ≤5 页拆分防 write_file 截断）+ 全量回验 40 页 PASS；
> ④validate R1-R10 限定 40 文件全通过；⑤bench 统一口径 <150 thin +
> [150,180) 准薄 复算落 l2-bench-refresh-result-2026-12-11.json；⑥按 domains
> 归属回填 6 领域 MOC + 刷新 updated 2026-12-11 + backup 6 个 MOC。收尾给出
> batch16 提示词。

复现链（与事故时间线一致，四步缺一不可）：

1. 长流水线批任务执行中，模型思考循环失败、soft_stop 恢复耗尽 →
   OA.05000061 错误帧出站（用户看到错误卡）；
2. 用户点错误卡「重试」→ 同 prompt 再次起跑 → 再次 soft_stop 耗尽出第二张
   错误卡——此刻 run 已被 agent-core 续轮复活并持续持有会话 MCP 生命周期锁；
3. 用户再发新消息 → 5s 撞锁超时 → OA.05000050 拒绝，任务面板「暂无任务」
   （显示的是被拒请求的空 todo 快照）；
4. 仅重启 AgentServer 进程可恢复（run 随进程消亡，锁随之释放）。

## 根因

**一句话：soft_stop 的错误帧对用户 / relay / 前端是「终态」，对 sidecar 的 run
不是——错误帧出站后 run 仍被 follow-up 续轮复活并持有会话 MCP 生命周期锁。**

传导链（证据链见定位报告）：

1. agent-core `react_agent` invoke 耗尽路径构造 `result_type="error"` result 并
   break——**run 本身已收口**；
2. 但 `DeepAgent._build_interaction_next_work`（`deep_agent.py`）只把
   `result_type == "interrupt"` 当请求终态（返回 None 停续轮）；error result 掉进
   follow-up 续轮判定：`should_continue()` / `pending_follow_ups` /
   `_has_remaining_tasks` 任一为真 → push next_work → run 复活占锁；
3. 同构缺口第二处：`_run_task_loop`（invoke/stream 路径）的循环终止判定同样只
   break `interrupt`，error result 后有 follow-up / 剩余 task 即 `continue`；
4. adapter 侧 `interface_deep.py` 流 / 非流式消费循环对 `chat.error` /
   `execution.error` 只置位 `emitted_chat_error`（B_13 的出站守卫），**不停止
   消费**——继续等 run 自然结束，但 run 已被 agent-core 复活，永远等不到。

前端 / relay 生态已把错误帧钉死为请求级终态：前端 useWebSocket 收 chat.error 即
清 activeRequestIdRef；skill_turbo 注释链刻意绕开 chat.error 发 plan.finished。
「run 终态」与「请求终态」的错位是本缺陷的根。

## 决策

**错误终态 = run 终态**（用户拍板方案 A，治本；默认停而非白名单），仅落本仓
adapter 侧（评审结论：A-1 单修即闭环）：

- **A-1（本仓 adapter 侧，8 处）** `interface_deep.py`：
  - 新增模块级 helper `_is_request_terminal_error_frame(parsed, raw_payload=None)`：
    判定口径与 B_13 对齐（`chat.error` **或** `execution.error`）；
    foreign 豁免必须查**原始 chunk payload**——解析层错误分支
    `build_chat_error_event` 不透传 `stream_source_id`，parsed 自身标记只是兜底；
  - 流式消费循环 4 个 site（非类型化 chunk / answer-with-content /
    answer-streamed / 主类型化路径）：错误终态帧出站后
    `error_terminal_stop = True` + 留痕日志 + `break`；
  - **⑨-2 turn.complete 排空窗口**（break 的唯一例外）：`break` 后主循环
    与 `run_failure` 兜底之间补一段有界排空（`asyncio.timeout(1.0s)`）——
    只捞 `TurnFinalizerRail` 的 turn.complete 钩子帧捞到后交由既有
    流末补发段排在错误终态之后出站（S3 §5.2 / J12 帧序契约：失败回合
    turn.complete(outcome=failed) 须在错误帧之后出站，turn.complete 是
    终态配套帧不是残余垃圾帧）；其余残余帧照旧丢弃。窗口大小取
    「钩子帧紧跟错误帧到达（毫秒级）」与「复活续轮新 chunk 到达（秒级，
    含首 token 延迟）」之间——超时即放弃钩子帧直接走 abort 关流，finally
    的 `close(abort_active_round=True)` 语义与锁释放路径不受影响。
    生产流对象 `InteractionOutputStream.__aiter__` 返回 self（queue 续流
    不重放），排空即继续消费同一队列；`next_item` 的取消清理完备，
    `asyncio.timeout` 中断不留残余 waiter；
  - 非流式消费循环 1 个 site：同口径置位 + break；
  - 流式 / 非流式复位点条件化：`if not error_terminal_stop` 才复位
    `interaction_stream_abort`——错误终态保持 abort=True，让 finally 的
    `close(abort_active_round=True)` 终止错误帧后仍续跑的 run；
  - 豁免（break 前必须满足）：`not awaiting_hitl_answer`（ask_user 卡在飞
    等作答 = 合法暂停，轮次由用户作答续跑；该标志随 resume 确认复位，口径
    见下方 CR-12413-002）；子流镜像帧（helper 内排除）。
- **A-2 确认无需新增**（已复核证据链，非沿用定位报告结论）：
  - **finally 化早已存在且无条件**：非流式 `process_message_impl` 委托段与
    流式 `process_message_stream_impl` 委托段两条路径的 try/finally 无条件包住
    「注册 → 委托消费」全链，finally 调 `cleanup_request_scoped_office_claw_mcp`；
    cleanup 本体（revoke / 工具摘除 / ability 清理 / worker 退役 / session
    释放）各段 best-effort，取消 / 报错 / 审批中断路径不中断；注册自身的失败
    分支（CancelledError / McpRegistryChatError / 未知 server）另有就地回滚
    cleanup。git 历史：2026-08-17 引入、2026-12-09 重构，事故版本（12-11）已包含。
  - **定位报告的 A-2 前提与现行代码不符**：「锁释放只在正常收尾到达」不成立。
    事故泄漏真因是消费循环永不退出（run 被 recovery 复活）→ finally **不可达**，
    而非 finally 缺失或带条件。对照组 `40b364f7`（同错误码、错误路径、锁正常
    释放）证明错误路径的 teardown 链本身是通的；A-1 的 break 补的正是
    「到达」这一环：break → 子实现 finally `close(abort=True)` 杀 run（先于
    外层 cleanup，不阻塞清理）→ 委托消费结束 → 外层 finally 可达 → 锁释放。
  - **锁本体不在本仓**：`_acquire_mcp_lifecycle`（5s 超时）/
    `_release_mcp_lifecycle` / `cleanup_profile` 与 OA.05000050 文案均在
    relay-claw 仓（`extensions/pptx_session_scope/tool_profile.py`、
    `packages/shared/src/agent-error-transform.ts`）——本仓无锁对象可
    finally 化；relay 侧 `cleanup_profile` 错误路径若要补强，属 relay-claw
    仓改动（与方案 C 同仓跟进范畴）。
  - finally 块已有 HITL 豁免（`abort_active_round = bool(interaction_stream_abort)
    and not bool(awaiting_hitl_answer)`，口径见 CR-12413-002），与 A-1 的
    豁免规则自洽。
- **A-3（agent-core 侧续轮判定修复）评审后不做**：本仓单修即闭环——A-1 的
  `close(abort_active_round=True)` 在 agent-core 侧经 `detach_output` →
  `_cancel_active_round("output_detached")` 取消**整个 round task**，
  `_build_interaction_next_work` 产出的 next_work 续轮与 run 一并被掐断，
  错误帧后 run 无论是否被上游复活都会被终止。不动 agent-core 还规避了
  跨仓部署顺序（agent-core 须先于 jiuwenswarm）与 uv.lock 版本偏差问题。

### MR #12413 检视轮补充（2026-12-14，Should Fix ×2 + N2H ×1 顺手修）

openJiuwen-bot 最终报告 0 Must Fix / 2 Should Fix / 2 N2H（CI 全绿基础上），
两条 Should Fix 本轮修复：

- **CR-12413-001：非流式 `answer` 分支补错误终态判定**。检视指出非流式
  消费循环的 `llm_output`/`answer` content 收集分支没有 ⑨ 停流——
  `answer + result_type="error"`（事故根因形态）不带 `content` 键，旧实现
  只收 content 取到空串，静默吞错且流不停，锁泄漏在非流式子场景原样残留。
  修复：content 分支内对 `answer` 类型补 `_parse_stream_chunk` 判定
  （answer 是该分支唯一能解析出错误终态的类型——`llm_output` 恒为 delta），
  命中错误终态置 `error_text` + `perf_summary_status="error"` +
  `error_terminal_stop` + break，日志与 type="error" 分支同文。
- **CR-12413-002：HITL 豁免口径从粘性标志换成 `awaiting_hitl_answer`**。
  检视指出豁免用 `hitl_pending_stream`（粘性：本轮出过卡就不复位）会把
  「作答复跑后的错误终态帧」也豁免掉——续跑后错误帧不停流 + finally
  abort 被同一标记抑制，#8387 锁泄漏在 HITL 续跑路径原样重现。修复：
  新增请求级 `awaiting_hitl_answer`（ask_user 卡片 yield **前**置位；
  `_apply_hitl_suppress_clear` 的 suppress True→False 跳变点复位 = resume
  确认），4 个流式停流豁免 + finally abort 抑制改用它；
  `hitl_pending_stream` 粘性语义（invocation_paused 收尾帧、
  CancelledError 暂停保留）刻意保留不动。
  - **不采用检视建议的 `suppress_stream_after_hitl`**：卡片 yield 在其
    置位之前——GeneratorExit 打在卡片 yield 点时该标志尚未置位，finally
    会误 abort 清掉中断、破坏 HITL 暂停保留（回归用例
    `test_generator_exit_at_card_yield_keeps_round_alive` 钉死此陷阱）。
- **N-12413-002（N2H，顺手修）**：guard 测试两个 caplog 用例改为自定义
  Handler 断言（`_LogCapture` + `_capture_interface_deep_logs`，先例
  `test_extra_tools_env.py`）——caplog 依赖 root 传播链，本仓 root
  propagate=False 时检视环境偶发收不到记录。
- **N-12413-001（usage 帧透传）不修**：llm_usage 帧在停流后不透传属
  wire 契约疑问（帧序契约未定义 usage 位置），且 finally 的
  `snapshot_perf_summary_usage` 已兜底采集请求级 usage——记入已知遗留。

修复后闭环：错误帧出站 → 消费循环 break → finally `close(abort=True)` →
agent-core 杀 run（含续轮）→ 外层 finally 释放请求级 MCP 生命周期锁 →
下一条消息正常起跑。

## 拒绝的方案

- **白名单停流（只停 soft_stop 恢复耗尽家族）**：错误码口径要跨仓维护，新错误
  码会绕过守卫回到原缺陷。生态（前端 / skill_turbo）已把全部错误帧当请求终态，
  「默认停」与生态一致——白名单是更弱的不变量。
- **方案 C（relay busy 文案 / 任务面板对齐，显示占锁请求 ID + 时长）**：治标，
  relay-claw 仓改动，本 PR 不做；作为后续体验兜底保留。
- **A-3（agent-core 侧续轮判定修复：`_build_interaction_next_work` /
  `_run_task_loop` 把 error result 与 interrupt 同判请求终态）**：评审结论
  不做——A-1 的 abort 关流经 `detach_output` → `_cancel_active_round` 取消
  整个 round task（含 next_work 续轮），上游复活路径已被掐断，单仓即闭环；
  不动 agent-core 规避跨仓部署顺序与 uv.lock 版本偏差问题。上游缺口记入
  已知遗留（agent-core 侧若后续修复，本仓 abort 成为幂等双保险）。
- **只在 agent-core 修 A-3（不停 adapter 消费）**：错误帧后 run 若因其它路径
  不收口（如超时前的慢工具），adapter 仍会无限等下去。必须从 adapter 停流。
- **HITL 暂停也停流**：ask_user 卡在飞是合法暂停不是终态——轮次由用户作答
  续跑，停流会杀死等待中的卡片流程。

## 验证

- `test_error_terminal_outbound_guard.py` 新增 ⑨ 组 6 用例——
  helper 判定口径（含 foreign raw_payload 豁免 / main 哨兵）、chat.error 停流
  （残余 final 不消费 + close abort=True + 留痕日志）、execution.error 同口径、
  foreign 错误帧不停父轮（后续帧继续消费 + close abort=False）、正常流不误伤
  （close abort=False）、非流式停流（response.ok=False + close abort=True）；
  既有 ⑦ 用例中依赖「错误后残余 final 被消费并降级」的 2 例改写为停流契约
  （残余帧不再消费；⑦ 降级守卫保留为防御纵深）。
- 回归面：`test_chat_interrupt_*`（HITL 暂停 / 续跑语义不受豁免影响）、
  门面级 3 用例（error 终态正文落库 / foreign 不触发父轮 flush）不受 A-1 影响。
- ⑨-2 排空窗口回归：`test_turn_complete_outbound.py` 全量 8 用例——重点
  `test_turn_complete_after_error_frame_is_still_emitted`（错误帧先于钩子帧
  出站：break 后排空窗口捞到 turn.complete，流末补发仍在错误终态之后，
  修复前该用例失败：break 不分帧类型，钩子帧被当残余帧丢弃不再转发）；
  其余 7 用例锁定既有契约（钩子帧先到暂存 / answer 后到直发 / 流末合成
  final 之后 / 失败回合 outcome=failed 紧跟 chat.error / 无钩子帧流不变）。
- 检视轮回归（CR-001 / CR-002 落地后）：
  - `test_error_terminal_outbound_guard.py` 16 passed（12 旧 + 4 新）——
    新增 4 用例：`test_non_stream_consumer_stops_after_answer_error_frame`
    （CR-001：answer 形态错误帧非流式不吞、错误文本进 response、停流 +
    abort）、`test_stream_stops_after_error_frame_following_hitl_resume`
    （CR-002：ask_user 卡 → resume 信号 → 错误帧——停流 + abort，尾部
    只允许 invocation_paused 收尾帧 / None）、
    `test_stream_pause_without_resume_keeps_round_alive`（反向不误伤：
    卡在飞未作答时 abort 抑制、收尾帧为 invocation_paused）、
    `test_generator_exit_at_card_yield_keeps_round_alive`（修法陷阱回归：
    GeneratorExit 打在卡片 yield 点不误 abort）；
  - 四文件回归 40 passed（guard 16 + turn_complete 8 +
    chat_interrupt_tenant_pool 6 + chat_interrupt_team_cancel 10，
    collect 数核对吻合）；
  - HITL 相邻套件 51 passed（repro_hitl_double_resume /
    hitl_resume_signal_protocol / stream_mcp_completion_boundary /
    repro_seq_ask_user_cards / subagent_approval_stream_resume——
    suppress / resume / invocation_paused 契约不受 CR-002 影响）。

## 已知遗留

- ⑨-2 排空窗口是有界等待：钩子帧迟到超过 1s（TurnFinalizerRail 极端
  慢收尾）会被放弃——前端拿不到该失败回合的 turn.complete 终态配套帧。
  这是帧序契约与锁释放时效之间的显式取舍（错误帧已出站、终态已对用户
  可见，锁释放优先）；留痕日志可观测（"drain window timed out"）。
- agent-core `_build_interaction_next_work` / `_run_task_loop` 对 error result
  的续轮判定缺口仍在（上游仓，缺口分析见定位报告附录）：本仓 A-1 的
  abort 关流为唯一兜底；上游若后续修复，abort 变为幂等双保险。
- 非流式消费循环的**裸 dict error chunk**（无 type/payload 属性的 dict
  chunk）仍不识别错误终态（既有行为，B_13 之前即如此）——dict 分支只收集
  content。typed chunk 路径已覆盖（含 `answer` 形态，CR-12413-001 已补）；
  裸 dict error 帧到达非流式消费的场景未在实际链路中观察到。
- 停流后残余 `llm_usage` 帧不透传（N-12413-001 取舍，检视轮确认不修）：
  usage 帧在停流契约下的出站位置无帧序定义（wire 契约疑问，需前端 /
  relay 侧确认消费语义），且 finally 的 `snapshot_perf_summary_usage`
  兜底采集请求级 usage——错误终态轮的 usage 统计不丢失，仅流式
  llm_usage 帧本身不再出站。
- ⑦ demote 守卫（chat.error 后 chat.final 降级 system_notice）在 ⑨ 停流后
  经由公共流循环不再可达（4 site 全 break），保留为防御纵深
  （`_should_emit_stream_end_chat_final` 直测仍在）。
- relay 侧 busy 文案 / 任务面板对齐（方案 C）未做，后续 relay-claw 仓跟进。
