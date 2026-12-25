# error 终态后 final 出站守卫——错误终止被 final 覆盖为正常结束

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-03 |
| 严重程度 | 高——线上事故中用户可见的错误被覆盖丢失（23a3d8a4 / 15660738 家族） |
| 范围 | `interface_deep.py`、`interface.py`、`jiuwenswarm/resources/config.yaml`、`uv.lock` |
| 测试基线 | `tests/unit_tests/agentserver/test_error_terminal_outbound_guard.py` 9 用例（6 adapter 级 + 3 门面级）；agentserver + server 全量 9786 passed（45 failed 为预先存在的环境/既有缺陷，逐项核实与本次路径无关） |
| 关联 spec | 暂无（终态出站契约此前无 spec 覆盖） |

## 现象

- 错误终止的请求先出站终态错误帧（`chat.error` 或 `execution.error`），随后同一请求
  仍有 `chat.final` 出站——前端以 final 为准渲染为"正常完成"，错误可见性丢失。
- 事故样本：思考循环软停耗尽家族（23a3d8a4 Excel 枚举误杀、15660738 判官竞态误杀），
  用户侧表现即"错误被正常结束覆盖 + 全部工作成果丢失"。
- 第二条通道：框架执行错误 / goal 控制错误经 `execution.error`（`ERROR_EVENT_TYPE`，
  `common/schema/message.py` 的 `InteractionEventType.EXECUTION_ERROR`）出站，前端
  `useWebSocket` 同样按本轮终态错误消费（结束 processing 并生成可见错误消息），因此
  只守 `chat.error` 时换个错误通道即可复现同一现象。

## 根因

（证据链：事故日志中 `chat.error` 与 `chat.final` 双写出站，error 在前。）

`interface_deep.py` 终态出站路径三处均不感知"本请求已发终态错误帧"：

1. `note_chat_payload`（~L18233）记录 chat payload 时不追踪 error 终态，
   其后的 final 照常放行出站；首版守卫只识别 `chat.error`，漏掉同为本轮终态的
   `execution.error`（同函数 `record_stream_metric` 的既有口径是
   `event_type in ("chat.error", ERROR_EVENT_TYPE)`，守卫未对齐）；
2. held chunks flush 与累积文本收尾（~L19306 / ~L19329）只看 hold/suppress 条件，
   不看 error 状态；
3. 流末合成 final 的判定 `_should_emit_stream_end_chat_final`（L13821-13842）
   无 error 判定，流末仍合成 final。

错误帧来源：`deep/stream_parse.py` 把 `chunk_type == ERROR_EVENT_TYPE` 的子流帧映射为
`event_type = "execution.error"` 的 payload，经 `note_chat_payload(parsed)` 出站；
goal 控制失败（`interface_deep.py` 的 `result_type == "goal_error"` 分支）同样产出该帧。

复现条件：同一请求内先出终态错误帧（`chat.error` 或 `execution.error`），此后任何触发
final 出站的路径（held flush、流末合成）执行，final 即覆盖 error 终态。已在单测中实证：
仅守 `chat.error` 时，`execution.error` 后续接产出 `chat.final`。

## 决策

- `note_chat_payload` 追踪 `emitted_chat_error`，错误帧口径与该函数内既有
  `record_stream_metric` 对齐为 `event_type in ("chat.error", ERROR_EVENT_TYPE)`；
  置位后任何 `chat.final` 降级为 `chat.system_notice` 出站（保底可见，不伪装终态）；
- `_should_emit_stream_end_chat_final` 增加 `emitted_chat_error` 参数（L13846），
  流末不再合成 final——以上两处为主守卫，覆盖全部 final 出站来源（模型残余
  final、host 合成、流末合成）；
- held chunks flush 无需独立守卫：held 缓冲只缓存 `chat.delta` 帧，本就不会从中
  产出 `chat.final`，主守卫 1 的降级已兜住其出站路径；
- host accumulated_text 收尾保留 `not emitted_chat_error` 条件作为防御性守卫
  （该变量在流式收尾路径恒为空串，当前为惰性分支，防未来复用时绕过终态契约）；
- 门面配套（检视补充）：降级后不再有 `chat.final` 出站，而门面侧只有
  `chat.final` 才会把 durable 缓冲正文合并落库，error 轮已流出的正文将无处
  持久化——刷新、历史恢复、IM 代回都只剩 error 与空 notice。因此 `interface.py`
  两处流循环（chunk 路 / dict 路）在收到 `chat.error` / `execution.error` 终态帧
  时，先把 `durable_pending_final_chunks` 以 assistant `chat.final` 记录落库
  （复用 tool_call 边界既有的 `_persist_pending_final_text` 机制），子流镜像
  （foreign）帧除外；出站行为不变，历史顺序为正文记录先于 error 记录；
- 连带行为：`execution.error` 终止的请求，perf 汇总状态由 `ok` 记为 `error`
  （与 `chat.error` 口径统一，属语义修正）。
- 降级点留痕（检视补充）：`chat.final` 降级为 `chat.system_notice` 时打 info
  日志（request_id + 本轮降级计数）——终态双写类线上异常可凭此取证，不做静默改写。
- 状态不跨轮残留（检视补充）：终态 error 置位同时复位
  `_stream_content_run_kind`——流末合成与 accumulated flush 的常规复位在
  error 轮均被守卫跳过，session-scoped adapter 不把旧值泄漏到下一轮
  （否则下一轮首个 delta 之前先出的 attempt-boundary final 可能被误降级）。
- 配套（⑧）：`resources/config.yaml` 的 `agent_ras.recovery` 段新增
  `max_recovery_attempts: 1` 部署默认值（恢复续跑预算可经配置落地），一并合入
  overthinking 进度豁免的 4 个键。该键依赖 agent-core !4142 新增的
  `RecoveryConfig.max_recovery_attempts` 字段（pin 包 `extra="forbid"` 会拒绝
  未知键）。!4142 已合入 openJiuwen/agent-core dev-stable，本 commit 同步把
  uv.lock 的 openjiuwen pin 从开发基线 97ca9bc 升至 dev-stable tip f8fa86555
  （含 !4142；两 pin 间 agent-core 运行时依赖未变，仅补字段），键与字段同批
  合入，无单独合入窗口（否则 deep/code 会话创建将全量失败）。

## 拒绝的方案

- relay-claw 前端可见性修复（展示层兜底）：不做——终态契约应在服务端自身闭合，
  展示层兜底会掩盖双写事实。
- 断点状态落盘、支持"继续"续跑：二期——本次只堵终态双写，续跑能力另行设计。
- 门面在 error 后合成 final 出站 / 把 durable 正文重放上 wire：不做——终态契约
  应在服务端 adapter 层闭合；门面只补"历史落库"（error 帧到达时 flush），不新增
  任何 final 出站帧。

## 验证

- 新增 `tests/unit_tests/agentserver/test_error_terminal_outbound_guard.py`：
  ① `chat.error` 之后无 `chat.final` 出站；② `execution.error` 之后同样无
  `chat.final` 出站（检视补充用例，反证：守卫只认 `chat.error` 时该用例失败，
  实测产出 `execution.error → chat.delta → chat.final`）；
  ③ 先 final 后 error 的正常流不受影响；④ 无 error 的正常流 final 不被误伤；
  ⑤ 流末合成在 error 后被抑制；
  ⑥ 门面级：`delta → chat.error → 降级 notice` 流，durable 正文先于 error 记录
  落库为 assistant `chat.final`，出站无任何 `chat.final`；⑦ 门面级：
  `execution.error` 变体同样触发落库（该帧自身不落历史，口径不变）；
  ⑧ 门面级：子流镜像 error 帧不触发父轮正文落库（父轮尚未终结）。
- 全量回归 agentserver + server：9786 passed；45 failed 逐项归类为预先存在的
  环境类失败（flash_turbo / skill_turbo / symlink 特权 / 代理泄漏等），无一涉及
  本次改动路径。
- 线上 replay：两起事故原始场景重演通过——78 行 Excel 枚举任务两轮完整跑通
  （其中一轮真实死锁由判官复核 + 恢复链路救回，终态干净）；15660738 三条消息
  逐字 replay，判官先行门控、长篇评审完整交付，无终态双写。
- pin 升级验证（检视补充）：uv.lock 的 openjiuwen pin 97ca9bc → f8fa86555
  （dev-stable tip，含 !4142 的 `RecoveryConfig.max_recovery_attempts` 与 #4171
  的 `LlmThinkingLoopConfig.semantic_deadlock_missing_progress_observe_only`）；
  以出厂 config.yaml 的 `agent_ras` 段构造 `AgentRASConfig.model_validate` 通过，
  实测 `recovery.max_recovery_attempts == 1`，`extra="forbid"` 不再拒绝未知键。

## 已知遗留

- 检测降误判、判官复核、恢复注入、耗尽部分结果收尾在 agent-core 仓配套修复
  （`fix(agent_ras)` 提交），本仓只负责出站终态守卫与部署默认值。
- 恢复耗尽时 output 携带任务进度/产物的收尾逻辑在 agent-core 侧，线上未自然
  触发，由该仓单测覆盖。
- IM 代回（`reply_bridge`）只从历史筛选 `chat.final` 记录取回复：error 终态轮
  经门面 flush 落库正文后已可代回复原；纯 error-only 轮（全程无任何正文）代回
  仍为空串，poller 会释放轮次并在下一轮重新 claim 重跑——无重试上限、无用户
  失败提示，属既有行为，另案评估。
- `max_recovery_attempts` 键与 agent-core !4142 的绑定已闭环：!4142 合入
  dev-stable 后，本 MR 同步升级 uv.lock pin（97ca9bc → f8fa86555），
  键与字段同批合入，无先行落地窗口问题。
- 后续变更（2026-12-17）：上文“4 个键”中的 `overthinking_progress_min_novelty`
  已随 agent-core 思考循环整改删除（novelty 机制整体移除，部署模板同步删键）；
  其余 3 个键保留为兼容字段，`overthinking_progress_exempt` 与
  `semantic_deadlock_progress_exempt` 为 AND 门控。本归档其余结论不变。
