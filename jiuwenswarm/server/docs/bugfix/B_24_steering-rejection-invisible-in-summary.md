# chat.steer 被拒绝在 request_summary 中记为 ok

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-22 |
| 严重程度 | 中——不影响请求本身的处理，但控制类请求被拒绝在监控中不可见，线上只能靠翻原始日志才能发现 |
| 范围 | `jiuwenswarm/server/request_summary_log.py`、`jiuwenswarm/server/pipeline.py`、`jiuwenswarm/server/handlers/steering.py`、`tests/unit_tests/server/test_request_summary_log.py`、`tests/unit_tests/agentserver/test_chat_steering.py` |
| 测试基线 | 见「验证」 |
| Refs | #8775 |
| 关联 spec | 暂无（汇总行字段此前无 spec 逐项约束） |
| 关联 bugfix | `B_23_output-lease-takeover-blank-final.md` |

## 现象

`chat.steer` 因目标轮次尚未 active 被拒绝（`not_applied` / `RUN_NOT_ACTIVE`）时，request_summary 汇总行记为 `status=ok`，与一次正常受理的请求无法区分。

2026-12-21 云端日志中，这条汇总行的 `total_ms` 为 2.6ms、`status=ok`；约 260ms 后同一会话出现 output lease 被接管。监控侧对"用户想补充但被拒绝"没有任何信号。

## 根因

汇总行的 `status` 是 pipeline 平面的结局（ok / cancelled / failed / client_gone），只反映处理过程是否抛出异常。业务上的拒绝由 handler 以正常返回值表达（结果为 `status=not_applied`，wire 上 `ok=false`），pipeline 看不到。handler 与 pipeline 出口的汇总输出之间此前没有传递业务结局的通道。

复现条件：任何 `chat.steer` 请求被拒绝（参数校验失败，或没有 adapter 认领目标轮次）。单测 `test_pipeline_summary_reports_rejected_steer` 经真实流水线分发一条没有 adapter 认领的 `chat.steer`，修复前汇总行没有业务结局字段。

## 决策

1. **请求级侧通道**（`request_summary_log.py`）。`record_control_outcome(status, reason, supported)` 由 handler 调用；`consume_control_outcome()` 取出并清空。handler 在 pipeline 的同一协程内被内联 `await`，出口 `finally` 中的汇总输出可以读到；读取后即清空，不残留到后续请求。
2. **汇总行字段**。`build_summary_payload` 新增关键字参数 `control_outcome`，存在时输出 `semantic_status`，以及可选的 `semantic_reason`、`semantic_supported`。函数保持纯函数，由 `pipeline._emit_monitoring_summary` 取出结局后传入。既有的 `status` 语义与 `_SUMMARY_VERSION` 不变，新字段仅在存在时出现。
3. **steering handler 打点**。`handle_chat_steering` 在算出结果后记录业务结局：
   - `chat.steer` 提交：`semantic_status` 为受理状态（`accepted` / `consumed` / `not_applied` / `unknown`），被拒绝时带 `semantic_reason`。参数校验失败与运行时拒绝同样记录；
   - 不带 `input_id` 的 `chat.steer.status`（能力探测）：`semantic_status=capability`，带 `semantic_supported`，被拒绝时带 `semantic_reason`；
   - 带 `input_id` 的回执查询只读取既有回执，不记录。

告警口径：`method=chat.steer` 且 `semantic_reason=RUN_NOT_ACTIVE` 的计数；与同一 `session_id` 上随后的 `[output-stolen]` 日志（见 B_23）组合，即对应"插话被拒后旧轮被新消息接管"的情形。

## 拒绝的方案

- **把被拒绝的 `chat.steer` 记成 pipeline 的 `failed`**：会改变 `status` 的既有语义，影响按 `status` 统计失败率的既有看板；被拒绝也不是处理异常。
- **在 `build_summary_payload` 内部直接读取 ContextVar**：纯函数会依赖调用上下文，单测只能先设置 ContextVar 再调用。改为参数传入后，渲染逻辑可以直接测试。
- **把业务结局写进 `request.metadata`**：metadata 会随请求透传并进入审计与日志，内部字段会泄漏到这些出口。
- **按 `request_id` 维护进程级字典**：需要额外的清理与并发保护；ContextVar 随协程作用域自动隔离。

## 验证

```powershell
# 新增用例（先红后绿）
.venv\Scripts\python.exe -m pytest tests/unit_tests/server/test_request_summary_log.py tests/unit_tests/agentserver/test_chat_steering.py -k "control_outcome or capability_probe or records_no_outcome or reports_rejected_steer" -o addopts="--asyncio-mode=auto" -q
# 定向回归：汇总行、流水线与 steering 相关用例
.venv\Scripts\python.exe -m pytest tests/unit_tests/server/test_request_summary_log.py tests/unit_tests/server/test_request_summary_no_block.py tests/unit_tests/perf/test_request_summary_retention.py tests/unit_tests/perf/test_request_summary.py tests/unit_tests/agentserver/test_chat_steering.py tests/unit_tests/agentserver/test_steering_consumed_stream.py tests/unit_tests/agentserver/test_chat_steering_core_integration.py tests/unit_tests/test_request_ext.py -o addopts="--asyncio-mode=auto" -q
```

新增 7 个用例，修复前全部失败、修复后全部通过：

- 汇总行渲染：业务结局成为独立字段，`status` 仍为 `ok`；能力探测带 `semantic_supported`；没有原因或没有结局时对应字段不出现；
- 流水线出口读取 handler 记录的业务结局，且只读取一次；
- steering handler：被拒绝的 `chat.steer` 记录 `not_applied` 与原因；能力探测记录 `capability` 与 `supported=false`；带 `input_id` 的回执查询不记录；
- 经真实流水线分发一条被拒绝的 `chat.steer`，汇总行带有 `semantic_status=not_applied` 与 `semantic_reason=RUN_NOT_ACTIVE`。

结果（Windows）：

- 新增用例：7 passed；
- 定向回归：189 passed（含 B_23 的 8 个用例）；
- 扩大回归（`tests/unit_tests/agentserver` + `tests/unit_tests/server`，排除 `runtime/skill_turbo`，与 B_23 叠加运行）：9924 passed、38 failed、85 skipped、1 xfailed。失败项与 B_23 记录的 38 个完全相同（33 个为未改动代码上同样失败的环境类问题，5 个仅在全量运行时失败），没有新增失败。

## 已知遗留

- 只有 steering handler 接入了业务结局。其他以正常返回值表达拒绝的控制类请求，如有需要应各自接入。
- 流式请求的输出消费可能运行在另行创建的任务里，本修复不依赖那条路径，也未核实它与汇总输出是否同协程。
- 汇总行默认级别为 INFO，受 `logging.request_summary` 开关控制；关闭汇总行时这些字段同样不输出。
