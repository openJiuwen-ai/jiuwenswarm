# 被新 chat.send 接管 output lease 的轮次以空 chat.final 静默收尾

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-22 |
| 严重程度 | 高——用户可见：被接管的轮次只收到一帧空气泡，表现为"发出消息没有回复 / 连接中断"，且系统内无任何告警信号 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`、`docs/zh/AgentServer-WebSocket接口.md`、`tests/unit_tests/agentserver/test_output_stolen_final_notice.py` |
| 测试基线 | 见「验证」 |
| Refs | #8775 |
| 关联 spec | 暂无（流末合成终态契约此前无 spec 覆盖；wire 字段登记于 `docs/zh/AgentServer-WebSocket接口.md`） |
| 关联 bugfix | `B_13_error-terminal-outbound-guard.md`、`B_15_empty-response-degrade-to-notice.md` |

## 现象

同一会话上，前一条 `chat.send` 尚未产生任何可见输出时又到达一条普通 `chat.send`，前一条请求的流以一帧 `content` 为空的 `chat.final` 结束，没有任何说明。

2026-12-21 云端日志中的一次复现：前一条请求 `run_stream_task started` 后约 0.5 秒，依次出现 `stealing output lease from current consumer`、`cancelling user round: output_stolen`、`round cancelled`；随后该请求只出一帧 `chat.final`（`content=""`），门面层记录 `skipped reasoning-only empty chat.final fill: has_reasoning=False had_visible_streamed_text=False`。 WebSocket 全程未断开。

## 根因

1. 普通 `chat.send` 对 output lease 的接管语义在 agent-core 的 `attach_output(steal=True)` 内部生效：取消正在跑的轮次、强制重启转发器并丢弃残余帧，再把 lease 交给新请求。旧请求的流随之以 `StopAsyncIteration` 结束，不会有模型的 `chat.final`。
2. adapter 的流末合成（`process_message_stream_impl`）只判断"是否已有终态 final"和"是否已出 error"，不感知"本轮是被接管取消的"，于是合成一帧空 `chat.final`。reasoning-only 补白要求本轮输出过思考，这里不成立，门面层因此也不再补文案。
3. 对旧流对象而言，被接管与正常结束无法区分：`OutputLeaseManager.attach(steal=True)` 置位 lease 的 `closed`，正常收尾经 `_OUTPUT_END` 后同样置位 `closed`。adapter 侧此前没有任何状态记录"lease 已被接管"。

复现条件：同一个 DeepAgent 实例上，请求 A 持有 output lease 且尚无可见输出，请求 B 以 `steal=True` attach。单测 `test_blank_turn_interrupted_by_newer_message_gets_notice` 在同一个 adapter 上并发驱动两条真实请求复现，修复前产出 `{'event_type': 'chat.final', 'content': ''}`。

## 决策

1. **代际计数** `_output_steal_generation`。以 `steal=True` attach 的请求在调用 attach 之前自增；每条流在拿到 lease 之前记录当时的代际，流末发现代际不一致即判定"持有期间被接管"。
   - 自增放在 attach 之前：接管在 attach 内部生效，被接管的流可能先于接管协程恢复并执行流末合成，届时必须已经能看到这次接管。
   - 接管方以自己自增后的值作为基线，attach 之后不重读：并发两次接管时，后一次的自增不会被误当成前一次的基线。
   - 同一时刻只有一条流持有 lease（`attach_output()` 在 lease 被占用时返回 `None`），所以"持有期间代际变化"与"被接管"等价。
   - 代际声明为类级默认值：单测与重建路径会绕过 `__init__` 构造实例，而每个请求的流末都会读取它。
   - 作用域与 lease 一致：计数挂在 adapter 实例上，lease 挂在该实例的 DeepAgent 上。共享同一实例的多个会话之间也会互相接管（既有行为），被打断的流同样需要提示，因此不按 session 分键。
   - 只在运行时支持 `steal` 时自增：dest-stable 的 `DeepAgent.attach_output` 没有 `steal` 形参，`call_attach_output` 会丢弃它，attach 退化为"租约被占即返回 `None`"，不会打断任何流；此时若仍自增，现持有者会在流末被误判。attach 没有拿到 lease 时撤销本次自增，撤销只抵消本次尝试，不会抵消并发的真实接管。非流式路径的接管同样遵守这两条。
2. **流末合成**。判定被接管时：
   - 本轮没有任何可见正文：下发固定提示"本轮已被新消息打断，请以新任务的回复为准。"（英文运行语言为对应英文），并跳过 reasoning-only 补白，避免把"被打断"说成"模型未回复"。提示经 `chat.delta` 送出，`chat.final` 的 `content` 保持为空，与既有兜底的下发方式一致。
   - 本轮已有可见正文：正文保留，不追加提示。
   - 两种情况下 `chat.final` 都带 `cancelled: true` 与 `cancel_reason: "output_stolen"`，沿用既有的取消语义字段对（同被取消的工具结果帧）。不识别这两个字段的消费者行为不变。
3. **可观测**。被接管的流在流末打 WARNING `[output-stolen]`（含 `request_id`、`session_id`、是否已有正文）；未被接管但合成为空 `chat.final` 的收尾（如 goal pause→clear）打 INFO `[empty-final-observability]`。前者即"用户看到空白"的告警口径。
4. **接口文档**。`docs/zh/AgentServer-WebSocket接口.md` 的 `chat.final` 条目登记上述两个可选字段。

## 拒绝的方案

- **改发 `chat.error`（如 `code=OUTPUT_STOLEN`）**：error 是本轮的失败终态，需进入 S_03 的结构化错误码表；按 B_13 的终态契约，error 之后不得再出 final，前端会将其渲染为失败卡片。被新消息打断不是失败。
- **在接管前用 `get_active_steering_request_id()` 取受害方并按 `request_id` 记录**：轮次在 `_execute_round` 任务体里才登记为 active，`send_input` 返回到该任务首次被调度之间读不到；只持有 consumer、没有 active round 的接管同样读不到。此外还需要维护按 `request_id` 索引的字典及其过期清理。
- **自增放在 attach 之后**：被接管的流往往先于接管协程恢复并完成流末合成，此时计数尚未自增，会漏判。
- **在 attach 之上加 adapter 级互斥锁并跟踪 lease 持有者**：可以覆盖同样的场景，但需要锁、持有者、受害槽位三份状态；代际计数只用一份状态。
- **收紧 `steal` 语义（新消息默认排队或转为 steer）**：改变"发新消息即接管当前任务"的既有行为，涉及多副本 Gateway 的接管与上游协议约定，需要产品决策，不在本修复范围。
- **修改 agent-core，让流对象暴露"lease 被夺走"**：需要同步升级 openjiuwen pin，发布窗口更长；本修复不改动 agent-core。

## 验证

```powershell
# 新增用例（先红后绿）
.venv\Scripts\python.exe -m pytest tests/unit_tests/agentserver/test_output_stolen_final_notice.py -o addopts="--asyncio-mode=auto" -q
# 定向回归：流末出站与 steering 相关既有用例
.venv\Scripts\python.exe -m pytest tests/unit_tests/agentserver/test_error_terminal_outbound_guard.py tests/unit_tests/agentserver/test_turn_complete_outbound.py tests/unit_tests/agentserver/test_reasoning_only_empty_reply_fallback.py tests/unit_tests/agentserver/test_interface_deep_stream_outbound.py tests/unit_tests/agentserver/test_openjiuwen_rail_compat.py tests/unit_tests/agentserver/test_chat_steering.py tests/unit_tests/agentserver/test_chat_steering_core_integration.py tests/unit_tests/agentserver/test_steering_consumed_stream.py tests/unit_tests/server/test_stream_utils_error_code.py -o addopts="--asyncio-mode=auto" -q
# 扩大回归
.venv\Scripts\python.exe -m pytest tests/unit_tests/agentserver tests/unit_tests/server --ignore=tests/unit_tests/server/runtime/skill_turbo -o addopts="--asyncio-mode=auto" -q
```

新增 8 个用例，修复前 6 个失败、修复后全部通过：

- 被接管时尚无输出：下发打断提示，`chat.final` 带 `cancelled` / `cancel_reason`，并打出 `[output-stolen]` WARNING；接管方自己的回合不带标记；
- 被接管前已有可见正文：正文保留、不追加提示，仍带取消标记；
- 只输出过思考就被接管：提示被打断，不出现 reasoning-only 补白；
- 旧轮已正常收尾后新消息才到达：不带取消标记（修复前后均通过）；
- 未被接管的空收尾：保持空 `chat.final`，不带取消标记，打 `[empty-final-observability]` INFO；
- 外层门面：透传取消标记，并把打断提示记为本轮回复正文、取消标记记入历史 `extra`；
- 文案随运行语言切换；代际对绕过 `__init__` 的实例有安全默认值；
- 共享同一实例的另一个会话发来 `chat.send`：同样是真实接管，旧流得到提示与取消标记；
- 运行时不支持 `steal`（dest-stable 形态的 `attach_output`）：新请求只得到 `runtime.accepted`，现持有者正常收尾、不带标记，代际计数不变（修复前该用例失败）；
- 非流式请求作为接管方（一元 E2A / IM / cron 的 `chat.send`）：真实接管时推进代际，使流式受害轮的流末判定可见（修复前该用例失败）；没有拿到租约时撤销自增。

结果（Windows）：

- 新增用例：12 passed（检视补充的 4 个用例中，"运行时不支持 steal"与"非流式请求作为接管方"在修复前失败）；
- 定向回归：270 passed（流末出站、steering、汇总行、SDK 兼容层与非流式入口相关 10 个测试文件）；
- 扩大回归（`tests/unit_tests/agentserver` + `tests/unit_tests/server`，排除 `runtime/skill_turbo`）：9916 passed、38 failed、85 skipped、1 xfailed。该数字为补充 steal 支持判定与撤销逻辑之前的结果，补充后只重跑了上述定向回归。

扩大回归的 38 个失败均不在本次改动的路径上，逐项核实如下：

- 33 个在未改动的 HEAD 上同样失败（把 `interface_deep.py` 还原到 HEAD 后单独运行同样的文件，结果同为 33 failed）。它们属于本机环境类问题：Windows 符号链接权限（`test_file_skill_grant_store`）、本机代理环境变量（`test_deepresearch_materials`）、工作区未跟踪的 `skill_codes` 目录（`test_flash_turbo_discovery`）、Windows 文件语义（`test_deepresearch_*`）。
- 其余 5 个（`test_subagent_ttse_consult` 2 个、`test_w3_callback_fail_closed` 与 `test_w3_published_scopes` 各 1 个、`test_event_loop_monitor_watchdog` 1 个）单独运行时通过，仅在全量运行时失败，涉及子代理提示词、技能授权会话与事件循环看门狗，与流末合成无关。未对这 5 个做全量基线对照。

## 已知遗留

- 检测存在残余缺口：非接管的 attach 与接管请求同时排队、且前者先拿到 lease 时，前者可能读不到这次自增。后果是退回修复前的行为（空 `chat.final`、无标记），不会误标为被打断。
- 非流式 `chat.send`（`is_stream=false`）作为被接管方时按已收集到的内容返回，不经过流末合成，本修复未覆盖；作为接管方时会推进代际，流式受害轮可以得到提示（见「决策」）。
- 团队类模式不走接管语义（`_should_steal_output_lease` 对 `team`、`team.plan`、`code.team` 返回 False），不受影响。
- 本修复只让被打断可见、可告警，没有消除打断本身。触发接管的上游行为（目标轮尚未 active 时 `chat.steer` 被拒、上游回退为普通 `chat.send`）需另行处理。
