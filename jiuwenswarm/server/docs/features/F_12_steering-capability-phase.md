# 能力查询返回目标轮所处阶段

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-22 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/steering.py`、`jiuwenswarm/server/handlers/steering.py`、`docs/zh/AgentServer-WebSocket接口.md`、`tests/unit_tests/agentserver/test_chat_steering.py` |
| 测试基线 | 见「验证」 |
| Refs | #8775 |
| 关联 bugfix | `B_23_output-lease-takeover-blank-final.md`、`B_24_steering-rejection-invisible-in-summary.md` |

## 背景

不带 `input_id` 的 `chat.steer.status` 是能力查询：前端用它判断此刻能否向目标轮追加内容。此前结果只有 `supported` 和拒绝原因，而 `RUN_NOT_ACTIVE` 同时覆盖两种截然不同的情况：

- 请求已经受理，只是还没有开始执行，稍后就可以追加；
- 请求已经结束、被新请求取代，或者根本不存在，不会再有可以追加的时刻。

前端为了决定"继续等待还是收起追加入口"而轮询时，无法区分这两种情况：把前者当成后者会过早收起入口，把后者当成前者则会一直轮询。

## 决策

1. **能力查询结果新增 `phase` 字段**，说明目标轮所处的阶段：

   | `phase` | 含义 | 对应的判定位置 |
   |---|---|---|
   | `running` | 正在执行，包括正在等待用户确认 | 运行时报告可以追加，或报告正在等待确认 |
   | `preparing` | 请求已受理，但还没有开始执行 | 请求仍是当前在途的请求，运行时报告轮次未 active |
   | `finished` | 已结束，或已被同一会话上的新请求取代 | 请求的 binding 已结束，或已不是当前在途的请求 |
   | `unknown` | 服务端无法判断 | 请求不存在、`invocation_id` 不匹配、模式不支持追加、运行时不可用 |

2. **`phase` 在 jiuwenswarm 的 `SteeringSession` 中计算**，不依赖 agent-core。只有 `SteeringSession` 知道一个请求是否已被受理、是否仍是在途的最新请求；agent-core 在请求开始执行之前对该请求一无所知。
3. **只在能力查询上返回 `phase`**。`chat.steer` 的受理回执形状不变；被拒绝后重新做一次能力查询即可得到阶段。
4. **没有 adapter 认领请求时**（wire handler 找不到 owner），`phase` 为 `unknown`。
5. **接口文档**登记 `phase` 的取值与建议的处理方式，并修正 `supported` 字段的描述：此前写作"仅在没有在跑的调用时出现，值为 `false`"，与实际返回不符。

## 拒绝的方案

- **在 agent-core 中按 `InteractionPhase` 推导阶段**（初版方案）：该方案假设"交互循环空闲即 preparing"。但已经执行过一轮的会话，交互循环始终处于 RUNNING，新请求从受理到开始执行这段时间，在 agent-core 看来与"已结束"完全一样。按此实现会把最常见的准备阶段误报为 `finished`。此外该方案需要同步升级 openjiuwen 的 pin。
- **用 adapter 是否已经调用 `send_input` 来区分"尚未开始"与"已结束"**：这样会把误差移到轮次刚登记的那一瞬。在那里误报 `finished` 会让前端过早收起追加入口，后果比多等一会儿更重。
- **只设三个取值，不设 `unknown`**：请求不存在时只能归入 `finished` 或 `preparing`。归入 `preparing` 会让前端一直轮询，归入 `finished` 则与事实不符。
- **同时给 `chat.steer` 的拒绝回执加上 `phase`**：回执已带受理状态和拒绝原因，前端被拒后重新做能力查询即可得到阶段。本次不扩大回执的形状。
- **在轮次开始执行时主动推送 `chat.steering_status` 帧**：relay-claw 只对带有 segment 的流跳过该帧，其余流会走到默认分支并记录"协议漂移"警告，需要 relay-claw 同步修改跳过名单。目前也还没有消费方，暂不提供。

## 验证

```powershell
# 新增用例与更新过的断言（先红后绿）
.venv\Scripts\python.exe -m pytest tests/unit_tests/agentserver/test_chat_steering.py -k "capability_phase or carry_phase or carries_phase" -o addopts="--asyncio-mode=auto" -q
# 定向回归
.venv\Scripts\python.exe -m pytest tests/unit_tests/agentserver/test_chat_steering.py tests/unit_tests/agentserver/test_chat_steering_core_integration.py tests/unit_tests/agentserver/test_steering_consumed_stream.py tests/unit_tests/server/test_request_summary_log.py tests/unit_tests/agentserver/test_output_stolen_final_notice.py tests/unit_tests/server/test_request_summary_no_block.py tests/unit_tests/test_request_ext.py -o addopts="--asyncio-mode=auto" -q
```

新增 7 个用例，实现前 6 个失败，实现后全部通过。另一个用例用于确认 `chat.steer` 的受理回执不带 `phase`，实现前后都通过：

- 请求已受理、轮次尚未开始：`phase=preparing`；
- 轮次正在执行，以及正在等待用户确认：`phase=running`；
- 请求结束后，以及被同一会话上的新请求取代后：`phase=finished`，且不再询问运行时；
- 请求不存在、`invocation_id` 不匹配、模式不支持追加、运行时不可用：`phase=unknown`；
- `chat.steer` 的受理回执不带 `phase`；
- 能力查询的 wire 结果带有 `phase`；没有 adapter 认领请求时为 `unknown`。

另有 5 个既有用例对能力查询结果做整体相等断言，已把 `phase` 补入期望值。它们的期望值同时印证了阶段划分：原流结束后为 `finished`，等待授权时为 `running`，未绑定的调用为 `unknown`。

结果（Windows）：

- 新增用例：7 passed；
- 定向回归：155 passed；
- 传输层分发矩阵 `tests/transport/test_dispatch_matrix.py`：492 passed、2 failed。两个失败与本次改动无关：分发表中的 RSI、PPT、WORKSPACE、SWARMFLOW 等方法没有登记在该测试的预期集合里，另有一个 handler 既不在分发表也未登记为非分发。本次没有改动分发表。

## 已知遗留

- 轮次刚结束、流还在收尾时，请求仍是当前在途的请求，运行时报告轮次未 active，此时能力查询会短暂返回 `preparing`；请求的 binding 结束后即变为 `finished`。误差的方向是多等一会儿。
- 会话 adapter 没有 steering 控制器时，`interface_deep.process_steering` 对能力查询返回 `{"status": "unknown"}`，不带 `supported` 和 `phase`。这是既有行为，本次未改动。
- 就绪推送帧未提供，前端仍以轮询能力查询的 `phase` 为准；原因与实施前提见「后续事项」。
- 不识别 `phase` 的消费者行为不变。

## 后续事项

### 就绪推送帧（未实施）

目标：目标轮开始执行时，由服务端主动推送一帧不带 `input_id` 的 `chat.steering_status`，前端收到后再放开追加入口，以此替代轮询能力查询。

本次没有提供，原因是 relay-claw 侧尚不能干净地消费这一帧：

- relay-claw 只在带有 segment 的流（`agent.plan`、`flash` 两种模式）上跳过 `chat.steering_status`。其余模式（team、code、deepresearch 等）的流会进入事件转换的默认分支，每一帧都记录一条"协议漂移"警告，真正的协议漂移会被淹没在噪音里。
- 默认分支对带有 `content` 的事件会渲染可见消息：非 team 模式当作文本消息进入对话气泡，team 模式渲染为"未知事件"警告气泡。
- 每一帧都会计入 relay-claw 的帧计数，该计数参与"空会话回弹"判定。推送若在流被回弹之前到达，本应提示"会话繁忙，请重试"的回弹会被当作正常完成。
- relay-claw 现有的 `chat.steering_status` 消费逻辑只处理带有 `input_id` 且对应在途输入的帧，就绪推送目前没有消费方。

实施前提（relay-claw 先合入，之后才能升级 sidecar）：

1. relay-claw 对所有模式跳过该事件：加入 `GAP_SKIP_EVENT_TYPES`，或去掉跳过条件中对 segment 的限制；
2. 推送帧不带 `content`；
3. 前端有明确的消费方之后，再引入生产者。
