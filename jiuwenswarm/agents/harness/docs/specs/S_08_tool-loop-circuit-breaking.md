# S_08 工具循环熔断与错误检测

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_08 / tool-loop-circuit-breaking |
| 关联模块（jiuwenswarm 仓） | `jiuwenswarm/agents/harness/common/rails/execution_guard/circuit_breaker_rail.py`（rail + `ToolResultErrorDetector` + 三 dataclass）；装配点 `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（`_build_circuit_breaker_rail` / `_circuit_breaker_config_from_mapping` / `_coerce_circuit_breaker_threshold`）；同域快停链 `jiuwenswarm/agents/harness/common/rails/progressive_tool_rail.py`（`tool_failure_loop` / `terminal_result_loop`）与终态契约 `jiuwenswarm/agents/harness/common/tools/tool_result_contract.py`（`jiuwenswarm.terminal.v1`） |
| 关联模块（agent-core 仓，跨仓契约） | `openjiuwen.harness.rails.base.DeepAgentRail`、`openjiuwen.core.single_agent.rail.base.AgentCallbackContext / InvokeInputs`、`openjiuwen.harness.agent_ras.window.stable_result_hash`（空视图回退时的完整载荷哈希，N11）；互斥方 `agent_ras`（RAS 检测器族，`repeat_tool` / `llm_thinking_loop`） |
| 最近一次修订日期 | 2026-12-16 |
| 关联 feature | 暂无 |

## 范围 / 边界

本规约管**工具结果层的循环检测与断路**：

- `CircuitBreakerRail` 四检测器（generic_repeat / unknown_tool_repeat / global_breaker / ping_pong）的判定算法、阈值、告警 / force-finish 语义
- per-session 调用历史（`ToolCallRecord` 滚动窗口）与 sid 解析
- `ToolResultErrorDetector` 共享契约：结构化错误判定链、归一化链、裸前缀注册机制——它是 unknown_tool streak 的判定基础，**可被其它模块直接 import 复用**（类文档明示）
- 装配侧阈值校验（序关系、强转、默认关）

不管：

- LLM 调用层的重试与溢出恢复 → [[S_07]]
- 并发安全与计划一致性 → [[S_09]]
- 输入侧守卫 → [[S_10]]
- `agent_ras` 检测器族的算法本体（`repeat_tool` 的 ignored_tool_calls 豁免、`llm_thinking_loop` 的 L1/L2/L3 检测）——实现在 openjiuwen，本 spec 只钉死**双挂互斥**关系（N1）
- StreamEventRail 主体（`__jiuwenswarm_session_id__` 键的生产者，circuit breaker 只读它作 sid fallback）→ 任务 7 事件流域
- `execution_guard` 下其它节（`llm_retry_rail` 归 [[S_07]]）
- 回合级流看门狗 `turn_stall`（facade `jiuwenswarm/server/runtime/agent_adapter/interface.py`）——不在工具结果层，仅作为本链的进程内兜底，归档见 [[B_20]]

**范围排除甄别**：`execution_guard/circuit_breaker_rail.py` 是该目录下唯一件；本 spec 的 "circuit breaker" 是**循环检测断路器**（重复 / ping-pong / 未知工具打断），**不是** OPEN/HALF_CLOSED/CLOSED 恢复型熔断器（config.yaml 注释明示"不是 issue 的 OPEN/HALF_OPEN 恢复型熔断"）。做故障恢复设计时勿在此找半开逻辑。

## 不变量

- **N1（默认关闭、与 agent_ras 双挂互斥）**：`execution_guard.circuit_breaker.enabled` 默认 **false**（config.yaml），装配点缺省也按 False 处理。原因：openjiuwen `agent_ras` 默认开启（`agent_ras.enabled: true`，含 `repeat_tool` 检测器），与本 rail 四检测器语义重叠，同开会对同一循环**双重 force-finish**。开启本 rail 属显式决策；`test_dest_agent_ras_passthrough_is_not_disabled` 钉死"关 circuit breaker 不得顺手关 RAS"。
- **N2（四检测器优先级序短路）**：`_detect` 依次判 global_breaker（≥`global_breaker_threshold`，CRITICAL）→ unknown_tool_repeat（≥`unknown_tool_threshold`，CRITICAL）→ ping_pong（no_progress 且 rounds ≥`critical_threshold`，CRITICAL；≥`warning_threshold`，WARNING）→ generic_repeat（≥`warning_threshold`，WARNING）。**先中先断**——一次 `after_tool_call` 至多产出一个 `DetectionResult`，高级别检测器命中后低级别不再评估。
- **N3（args_hash 剥离 metadata 键）**：`_METADATA_ONLY_TOP_LEVEL` 中 bash / powershell / Agent 三工具的顶层 `description` 键在哈希前剔除——仅改描述文字的重复调用不算新调用。其余工具不剥离。
- **N4（result_hash 缺失即断链）**：`_get_no_progress_streak` / `_get_side_tail_streak` 遇 `result_hash is None` 立即停止累计——"结果未知"既不算进展也不算停滞，不喂给 no_progress 判定（`_hash_outcome(None)` 产出 None）。
- **N5（ping-pong 判定口径）**：`_collect_alternating_streak` 从尾部收集**完整交替序列**（末条与前一不同 args_hash 组成 AB 对，向前按 ABAB 交替延伸，破坏交替即止）；`no_progress_rounds = min(两侧各自尾部连续相同 result_hash 数)`；`no_progress = rounds >= 2`。单侧变动即有进展，rounds 归 0 侧。
- **N6（错误判定三级回退）**：`infer_record_has_error` 序：① `has_error(tool_result)`（结构化判错）→ ② `has_explicit_success(tool_result)`（结构化判成功，**压过** ctx 噪声）→ ③ `ctx_has_error(ctx)`（ctx.exception 非 None 或 tool_msg.content 判错）。结果不可解析时才信 ctx，避免成功结果被 ctx 误判。
- **N7（critical 即 force-finish，warning 只日志）**：CRITICAL → `ctx.request_force_finish({"output": 文案, "result_type": "answer"})` + `logger.error`；WARNING → 仅 `logger.warning`，不中断循环。
- **N8（per-session 历史隔离与生命周期）**：sid 解析优先级 = `_invoke_sid` ContextVar → `ctx.extra["__jiuwenswarm_cb_session_id__"]` → `ctx.extra["__jiuwenswarm_session_id__"]`（stream 侧键，须与 invoke sid 一致才复用）→ `"default"`。`before_invoke`（InvokeInputs）置 sid + **清空该 sid 历史**（每条新消息重开窗口）；`after_invoke` 清理该 sid 历史 / 锁并复位 ContextVar；`cleanup_session(sid)` 显式清理。append + detect 全程持 per-sid `asyncio.Lock`。
- **N9（history_size 派生）**：`max(4 × critical_threshold, 2 × global_breaker_threshold, 2 × unknown_tool_threshold)`——窗口为最苛检测器保 2 倍、为 critical 保 4 倍采样余量；超窗截尾（保留最近）。
- **N10（裸前缀契约）**：`_PLAIN_ERROR_PREFIXES` 只放项目级通用约定（当前仅 `[ERROR]:`，search / image / audio / video / pdf / web_fetch 等纯文本工具的失败约定）；功能专属前缀必须经 `register_plain_error_prefix` 注册（类级共享 set，strip + upper 归一，大小写不敏感、须开头匹配）。新前缀准入标准：**失败结果独有，成功输出绝不以其开头**——一个坏前缀会同时污染所有复用方。裸错误散文（如 `"Error happened"`）不匹配，只有前缀形态算。
- **N11（outcome 哈希须反映业务正文）**：dict 结果先取 content / output / error 业务视图；三者**全为空**（`invoke_tool` 代理信封、原生 MCP 的 `{result: ...}`、嵌套 `data` 正文）时，追加完整载荷的 `stable_result_hash` 参与哈希。只按四键计算会让内容各异的结果折叠成同一常量，使 global_breaker / ping-pong 的 no_progress 退化为"只看调用次数"；空视图回落只影响原本哈希恒定的场景，已提供业务文本的工具口径不变。

- **N12（终态结果快停语义）**：`ProgressiveToolRail.terminal_result_loop` 只对 `jiuwenswarm.terminal.v1` 契约结果计数；计数键、同迭代批合并、阈值下限 2、tripped 幂等、fail-open 与 `tool_failure_loop` 同源；与失败链按"失败 / 终态成功"结果语义互斥，同一结果只会命中其中一条。

### 终态失败快停：`ProgressiveToolRail.tool_failure_loop`（默认关）

与四检测器不同的一条**失败专用**快停链，配置在 `execution_guard.tool_failure_loop`：

- 计数键 = 目标工具名 + 规范化参数（`invoke_tool` 取内层目标，直接调用取工具名）；指纹只剔除**顶层**重试标记键 `requestId`，嵌套字段（如 `target.clientRef`）原样保留——它可能是操作对象身份，剔除会把不同对象的同错误折叠成同一次调用；只换 `requestId` 的重试仍计同参失败；只统计**失败**结果（`_unwrap_tool_failure` 委托 `tool_failure_signal`：结构化失败 → 业务拒绝态 → 纯文本前缀 → `result` / JSON 信封逐层递归）。
- **权限拒绝不计入本链**：`_unwrap_tool_failure` 过滤 `permission_denied` / `permission_rejected`——用户主动拒绝是交互决策，不是工具执行错误；否则用户连续点几次拒绝就会触发"同错误连续 N 次"force-finish。帧 / 历史统计 / `invoke_tool` 仍按 `status=error` 上报，两层语义分离。**跨会话凭证不匹配**（`credential_refused`）不是交互拒绝，使用独立错误码且不被过滤，重复陈旧引用照常计入失败循环。`invalid_argument` / `tool_error` / `tool_timeout` 等执行侧错误仍正常计数。
- 错误判等用全文 sha256，展示/日志只用前 300 字符；错误变化、换工具或实质参数变化、中途成功都会重置（顶层 `requestId` 不参与指纹，见上条）。
- 达到 `threshold`（默认 3）后 `ctx.request_force_finish({"result_type": "answer"})`，本轮结束。守卫整体 try/except fail-open，且放在 DeepResearch binding 释放之后，永不阻断工具生命周期。
- **与 N1 的关系**：本链（`tool_failure_loop`）只对失败计数，不参与成功重复 / ping-pong / 无进展判定，通常先于 `agent_ras.repeat_tool` 的通用阈值触发并直接收轮，不构成同一循环的双重 force-finish；默认关，由部署配置按需开启，不受 N1「断路器默认关」约束。成功重复由同 rail 的 `terminal_result_loop` 单独处理（见下节），两条链按"失败 / 终态成功"结果语义互斥。

### 终态结果快停：`ProgressiveToolRail.terminal_result_loop`（默认关）

覆盖"工具已满足、但模型重复调用同一工具同一参数"的**成功重复**。典型形态：`send_file_to_user` 去重命中后返回终态结果，模型仍反复调用，烧尽 ReAct 迭代且不给终态帧（[[B_20]]）。

- 触发条件：`inputs.tool_result` 满足 `is_terminal_tool_result`（契约 `jiuwenswarm.terminal.v1`：`success: true / retryable: false / terminal: true`）。
- 计数键 = 目标工具名 + 规范化参数（复用 `_failure_loop_key`，`invoke_tool` 取内层目标；与 `tool_failure_loop` 共用同一规范化口径，含顶层 `requestId` 剔除）；同一 ReAct 迭代（`ctx.inputs.react_iteration`，缺省回退 `ctx.extra["_react_iteration"]`）内的并行批只计 1 次；跨迭代再次命中才 +1。
- 达到 `threshold`（默认 2，配置下限 2）后 `ctx.request_force_finish({"result_type": "answer"})`，本轮结束；`_TERMINAL_LOOP_TRIPPED_KEY` 保证幂等，只触发一次。
- 守卫整体 try/except fail-open；非终态结果（普通成功文本、失败结果）不计数。
- **与 `tool_failure_loop` 的关系**：按结果语义互斥（失败 vs 终态成功），不会对同一结果双重 force-finish；两条链默认都关，均不受 N1 约束。

## 接口契约

### CircuitBreakerConfig

| 字段 | 默认 | 说明 |
|---|---|---|
| `warning_threshold` | 10 | generic_repeat / ping_pong WARNING 线 |
| `critical_threshold` | 20 | ping_pong CRITICAL 线（须 ≥ warning） |
| `global_breaker_threshold` | 30 | 无进展兜底 CRITICAL 线（须 ≥ critical） |
| `unknown_tool_threshold` | 10 | 未知工具连续错误 CRITICAL 线 |
| `history_size`（property） | 派生 | N9 |

### CircuitBreakerRail

- 构造：`(config: CircuitBreakerConfig | None, language="cn")`；语言经 `_normalize_language`（config 的 `zh` → 内部 `cn`，非法回落 `cn`）。
- `set_language(language)`：per-request 更新文案语言（builder 每次装配调 `_resolve_runtime_language` 传入）。
- 四挂点：`before_invoke`（N8 置 sid + 清史）/ `before_tool_call`（把解析出的 sid 回写 ctx.extra）/ `after_tool_call`（记录 + 检测 + 动作）/ `after_invoke`（清理）。
- `_hash_args`：`sha256(f"{tool_name}:{canonical}")`，canonical = `json.dumps(sort_keys=True, default=str)` 且经 N3 剥离。
- `_hash_outcome` / `_normalize_result`：dict 取 content / output / error / status 四键 str 化（strip）；**三者为空时追加完整载荷哈希**（N11）；非 dict 包成 `{"raw": str}`；None 结果 → hash 为 None。

### ToolResultErrorDetector（共享，其它模块可 import）

| 方法 | 语义 |
|---|---|
| `has_error(value)` | 归一化后 `_dict_has_error` |
| `has_explicit_success(value)` | 归一化后有 `success` 键且 boolish true |
| `ctx_has_error(ctx)` | ctx.exception 非 None；或 tool_msg.content 判错 |
| `infer_record_has_error(tool_result, ctx)` | N6 三级回退 |
| `register_plain_error_prefix(prefix)` | N10 注册 |

`_normalize` 归一链：None → dict 原样 → `model_dump()`（pydantic）→ 有 `success` 属性的对象取 `{success, data, error}` → 字符串：`{` 开头尝试 `json.loads`（失败弃）→ `success = False/True` 的 repr 正则（`^success\s*=\s*...`）→ 裸前缀（upper 后 startswith，N10）→ 不可归一返回 None。

`_dict_has_error` 判定链（顺序即优先级）：`success` 键 boolish 定夺（false → True，true → False）→ `is_error` / `isError` boolish true → `status ∈ {error, failed, failure}` → `result_type == "error"` → `error` 非空且非 `"none"` → exit code（`exit_code` / `exitCode` / `returncode` / `return_code`）int 非 0 → `data` 嵌套递归（`check_data=False` 只下探**一层**）。boolish：`False` / `"false"` / `"0"` / `"no"` 与对偶。

### `business_failure_signal`（业务拒绝态，与上面的判定互补）

`tool_result_schema.business_failure_signal(value) -> (failed, error_text)` 专判"成功的 RPC +
失败的业务态"——这类载荷没有通用错误键，且业务状态**不得**写进工具级 `status`（S1，见
`tool_result_schema` 模块文档），所以既不进 `normalize_tool_result` 的 status 映射，也不能扩进
`has_failure_signal`（后者与 `_dict_has_error` 逐字同源，扩了会同时改熔断器口径）。判定口径
（四选一即失败）：

- `status ∈ {rejected, denied, blocked, cancelled}`（`cancelled` 顶层显式状态对齐
  perf/历史统计的取消失败口径；同一层显式 `success=true` 仍优先，归一后的
  `biz_status ∈` 上述集合则在 `success` 之前判定）；
- `failures` / `errors` 列表非空；
- `applied=false` 且非 dry-run（`dryRun` / `dry_run` 为真时 `applied:false` 是正常结果）；
- 统一 schema 的 `error_message` / `errorMessage` 非空（经 `_is_failure_payload`，
  不改动与熔断器同源的 `has_failure_signal`）。

字符串入参先尝试 JSON 解析，解析不成走 `normalize_tool_result`（覆盖
`tool_result_schema.PLAIN_TEXT_FAILURE_PREFIXES` 准入表：`[TOOL_NOT_AVAILABLE]` /
`[PERMISSION_DENIED]` / `[PERMISSION_REJECTED]` / `[INVALID_ARGUMENT]` / `MCP error` /
`[ERROR]`，以及短 `Error:` 首行与非零 `Exit code: N`）；list 与 `normalize_tool_result`
同口径——**全部单项失败才算失败**（部分成功是真实业务语义，见 S1/S6）；递归深度上限
4 层。**同一层显式 `success=true` 优先**（与 `has_failure_signal` / `_dict_has_error`
的 success 优先序一致，避免把 `{"success": true, "errors": [...]}` 这类成功载荷误判成
失败）；**例外**：归一器按 S1 把业务 `status` 改名为 `biz_status` 并补写
`success=true`，`biz_status ∈ {rejected, denied, blocked, cancelled}` 必须在 `success` 之前判定
——synthetic success 不得掩盖原始业务态。归一结果本身对业务拒绝态仍保持
`status=success`（S1：业务态不写工具级 status）；**消费方不得只看归一后的
`status`，一律委托 `tool_failure_signal`**（技能状态 / 授权 / 睡眠 / 子代理授权
等 after_tool_call rail 已收敛）。包装器自己的 `success` 不掩盖内层失败——
`tool_failure_signal` / `_infer_tool_result_error` 都逐层下探同一组键 `result` /
`data` / `raw_output` / `rawOutput`（两处必须保持一致，否则模型侧结论与 `tool_result`
帧会分叉），且**任一键命中失败即失败**：多键载荷可能同时带一个干净的 `result` 与一个
被拒的 `data`，不能由首个非 None 结论决定。消费方是 `tool_failure_signal`（模型可见的
`invoke_tool.success` + 历史统计 / perf）、`_unwrap_tool_failure`（失败循环守卫，过滤
权限拒绝后计数）与 `_infer_tool_result_error`（`tool_result` 帧，见 [[S_20]]）。
新增业务态词表按 N10 的准入标准评估（失败独有、成功绝不出现），不要放宽成模糊匹配。

`_infer_tool_result_error` 的字符串分支**JSON 解析成功即返回**：dict / list 分支已经覆盖
`success` / `is_error` / `status` / exit code / 业务拒绝态与嵌套信封，落到文本正则既会
重复解析同一字符串（每条 `tool_result` 帧都会触发），也会把正文里恰好出现的
`success: False` 误判成失败。

list 口径三处统一（`business_failure_signal` / `_unwrap_tool_failure` /
`_infer_tool_result_error`）：**全部单项失败才算失败**，混合批量结果一律按部分成功处理。
避免同一份 list 在模型侧（`invoke_tool.success` + `tool_failure_loop`）与帧侧
（`tool_result.is_error`）给出相反结论。

### 装配（interface_deep）

- `_coerce_circuit_breaker_threshold(value, default)`：int 强转，失败或 ≤0 回 default（字符串阈值可强转）。
- `_circuit_breaker_config_from_mapping(cb_cfg, defaults)`：**序关系校验**——`warning > critical` 或 `critical > global_breaker` 返回 None（拒挂）。
- `_build_circuit_breaker_rail()`：enabled 非 `is True` → None（N1）；config 非法 → warning + None；成功 → `CircuitBreakerRail(config, language=runtime language)`。装配异常一律 warning + None，不炸启动。

### 配置（`execution_guard.circuit_breaker`，config.yaml）

`enabled: false`（默认）/ `warning_threshold: 10` / `critical_threshold: 20` / `global_breaker_threshold: 30` / `unknown_tool_threshold: 10`。

### 配置（`execution_guard.tool_failure_loop` / `execution_guard.terminal_result_loop`，config.yaml）

- `tool_failure_loop`：`enabled: false`（默认）/ `threshold: 3`。
- `terminal_result_loop`：`enabled: false`（默认）/ `threshold: 2`（下限 2）。`enabled: false` 时整条链不参与。
- 两条链都在 `ProgressiveToolRail.after_tool_call` 执行，均 fail-open，互不阻断工具生命周期。

### 终态契约（`tool_result_contract`）

`TERMINAL_CONTRACT_ID = "jiuwenswarm.terminal.v1"`；`build_terminal_tool_result(message, links)` 产出 `{contract, success: true, retryable: false, terminal: true, message, links}`；`is_terminal_tool_result(value)` 识别 dict / JSON 字符串 / 嵌套 `content` / `output` 信封。`send_file_to_user` 的"全部去重跳过"分支使用该契约（部分跳过仍为普通文本）。

## 数据结构

- `ToolCallRecord`：`tool_name` / `args_hash` / `result_hash (str | None)` / `timestamp` / `has_error`
- `DetectionResult`：`stuck` / `level ("critical"|"warning")` / `detector` / `count` / `msg_key` / `tool_name`
- `PingPongResult`：`no_progress_rounds` / `paired_tool` / `no_progress`
- rail 实例：`_histories: dict[sid, list[ToolCallRecord]]` 与 `_locks: dict[sid, asyncio.Lock]` 双字典；`_MESSAGES` 文案表按语言 × 五 msg_key（`global_circuit_breaker` / `unknown_tool_repeat` / `ping_pong_critical` / `ping_pong_warning` / `generic_repeat`），占位 `{tool_name}` / `{count}`。
- 终态快停：计数与幂等标记挂在 **rail 实例**上（`_terminal_loop_counts: dict[(sid, key), (count, iteration)]` 与 `_terminal_loop_tripped: set[(sid, key)]`），按会话隔离、`before_invoke` 清空该 sid 的条目。**不能放 `ctx.extra`**：agent-core 当前每个工具调用都新建 `AgentCallbackContext`，`extra` 是 per-call 副本，跨 ReAct 迭代写入会丢失（本条即因此修正）。`_TERMINAL_LOOP_EXTRA_KEY` / `_TERMINAL_LOOP_TRIPPED_KEY` 仅作为旧调用的兼容清理键保留。

## 执行路径全景

- **P1 装配**：config 读 `execution_guard.circuit_breaker` → 默认关直接 None（N1）→ 显式开后阈值强转 + 序校验 → rail 实例。
- **P2 invoke 开场**：`before_invoke` 取 `conversation_id`（缺省 "default"）为 sid → 写 ctx.extra + ContextVar → **清空该 sid 历史**。
- **P3 工具后置**：`after_tool_call` → tool_call / tool_name 缺失即 return → 解析 sid → args_hash（N3）+ result_hash + has_error（N6）→ 持锁入史 + 超窗截尾 → `_detect`（N2）→ CRITICAL 走 force-finish、WARNING 走日志（N7）。同一挂点上 `ProgressiveToolRail` 依次执行 `tool_failure_loop` 与 `terminal_result_loop`（N12）。
- **P4 检测序**：global（尾部同工具同参同结果 streak ≥ 30）→ unknown（尾部同名全错 streak ≥ 10）→ ping-pong（N5，≥20 critical / ≥10 warning）→ generic（全窗同工具同参计数 ≥ 10）。
- **P5 invoke 收场**：`after_invoke` 清 sid 历史 / 锁 + ContextVar 复位。

## 异常分支与退出路径

| 分型 | 触发 | 行为 |
|---|---|---|
| 装配关闭 | enabled 非 True | 不注册（N1） |
| 阈值序非法 | warning > critical 或 critical > global | builder 返回 None，warning 日志 |
| 阈值非数字 / ≤0 | config 脏值 | 强转失败 / 非正回默认 |
| tool_call None / tool_name 空 | 非工具回调 | `after_tool_call` 直接 return，不入史 |
| result None | 工具无结果 | result_hash=None，N4 断链 |
| 结果不可归一 | 未知形态字符串 | `_normalize` 返回 None，`has_error`/`has_explicit_success` 均 False，落 N6 第三级信 ctx |
| 装配异常 | 任一 builder 抛错 | warning + None，不炸 agent 启动 |

## 边界 case 清单

| 场景 | 现行为 | 风险 | 测试覆盖 |
|---|---|---|---|
| generic_repeat 达 10 | 只 WARNING 日志，不中断 | 误期断路 | `test_generic_repeat_warns_without_force_finish` |
| no_progress 尾部遇不同调用 | streak 立即停 | 长历史误累 | `test_no_progress_streak_stops_at_a_different_call` |
| 尾部 result_hash 缺失 | streak 停（N4） | None 当同结果误判停滞 | `test_no_progress_streak_stops_when_result_hash_is_missing` |
| 正文在嵌套键（代理 / 原生 MCP） | 四键视图为空 → 完整载荷哈希（N11） | 四键恒定把不同内容判成无进展 | `test_outcome_hash_distinguishes_nested_payload`、`test_global_breaker_uses_nested_payload_progress` |
| 同参同结果 30 连 | global CRITICAL force-finish | —— | `test_global_breaker_interrupts_no_progress` |
| 同名工具连续报错 10 | unknown CRITICAL force-finish | 成功调用重置 streak | `test_unknown_tool_repeat_interrupts_error_streak`、`test_after_tool_call_force_finishes_unknown_tool` |
| 两工具交替、双侧结果不变 | ping-pong CRITICAL | 单侧变动即有进展（N5） | `test_ping_pong_critical_when_both_sides_stall` |
| cleanup 后同 sid | 历史已清，重新累计 | —— | `test_cleanup_session_drops_history` |
| 两 session 并行 | 历史互不可见 | 跨会话误累 | `test_detect_is_isolated_per_session_history` |
| builder 无配置 | 默认关（N1） | 误以为默认开 | `test_circuit_breaker_builder_stays_disabled_by_default` |
| 阈值 warning > critical | builder 拒挂返回 None | 静默关 | `test_circuit_breaker_builder_rejects_invalid_thresholds` |
| 阈值传字符串 "15" | int 强转生效 | —— | `test_circuit_breaker_builder_coerces_string_thresholds` |
| 关 circuit breaker 时 RAS | agent_ras 透传保持开 | 顺手关掉 RAS | `test_dest_agent_ras_passthrough_is_not_disabled` |
| detector：失败形态族 | 结构化判错 | —— | `test_failures_are_recognised`（参数化） |
| detector：成功形态族 | 不误报 | —— | `test_successes_are_not_flagged`（参数化） |
| detector：不可分类 | 两不认（N6 落第三级） | 强行二分 | `test_unclassifiable_shapes_claim_neither` |
| explicit success 须有字段 | 无 success 键不算显式成功 | —— | `test_explicit_success_requires_the_success_field` |
| success=true + exit_code=1 | success 压过 exit | —— | `test_a_success_field_beats_a_nonzero_exit_code` |
| `[ERROR]:` 大小写 | 前缀匹配不敏感 | —— | `test_plain_error_prefix_is_matched_case_insensitively` |
| 前缀须开头 | 句中含 `[ERROR]:` 不匹配 | —— | `test_a_prefix_must_start_the_string` |
| 裸错误散文 | 不匹配（N10） | 泛匹配误报 | `test_bare_error_prose_is_not_matched`（参数化） |
| register 注册前缀 | 识别且大小写不敏感；空白注册 no-op | —— | `test_registered_prefix_is_recognised`、`test_registered_prefix_is_matched_case_insensitively`、`test_registering_a_blank_prefix_is_a_no_op` |
| 终态结果同参同迭代并行批 | 只计 1 次，不收轮 | 批内误停 | `test_terminal_result_same_iteration_batch_counts_once` |
| 终态结果跨迭代第 2 次 | terminal_result_loop force-finish | —— | 同上 |
| 普通成功文本 / 失败结果重复 | 不计数 | 扩大打击面 | `test_terminal_result_ignores_plain_success_text` |
| terminal_result_loop 阈值 3 | 第 3 次才收轮，且只触发一次 | 重复收尾 | `test_terminal_result_threshold_and_idempotent_trip` |
| terminal_result_loop 关闭 | 不参与 | 误以为默认开 | `test_terminal_result_guard_can_be_disabled` |

## 修改检查单

- 改四阈值默认值 → `history_size` 派生（N9）联动评估 + builder 三用例（默认关 / 拒非法 / 强转）同步
- 改检测器优先级序（N2）→ force-finish 语义重估：global 提前会让 unknown / ping-pong 永远不触发
- 向 `_PLAIN_ERROR_PREFIXES` 加项 → 必须先证明"失败独有"（全仓工具成功输出样例过一遍）；功能前缀一律走 `register_plain_error_prefix`
- 改 `_METADATA_ONLY_TOP_LEVEL` → 轮询类工具（带 description 的 bash 脚本轮询）误报面变化
- 改 `_normalize` / `_dict_has_error` 链序 → `test_tool_result_error_detector.py` 全 12 用例回归（success 压过 exit 的优先级尤其敏感）
- 改 sid 解析或生命周期键名 → stream 侧 `__jiuwenswarm_session_id__`（StreamEventRail / skill_active_state）双写方对齐
- 改文案表 `_MESSAGES` → 与 openjiuwen `SUPPORTED_LANGUAGES` 对齐；占位符 `{tool_name}` / `{count}` 保持
- 改 force-finish payload 结构 → 前端 answer 消费方同步
- 改 N1 互斥关系（如默认开）→ 必须同步关 agent_ras 或重叠检测器，`test_dest_agent_ras_passthrough_is_not_disabled` 重估
- 改 `terminal_result_loop` 阈值 / 计数键 / 迭代字段 → 与 `tool_failure_loop` 的批合并语义对齐（共用 `_react_iteration_of`），4 条 terminal 用例回归
- 改 `_VOLATILE_ARGUMENT_KEYS` / `_strip_volatile_argument_keys` → 只允许"顶层、纯重试标记"的键；嵌套字段可能是操作对象身份，加入剔除会折叠不同对象导致误快停；`tool_failure_loop` 与 `terminal_result_loop` 共用同一指纹，改动同时影响两条链
- 改 `jiuwenswarm.terminal.v1` 契约 → `send_file_to_user` 去重分支与 `is_terminal_tool_result` 同步，避免模型侧/帧侧口径分叉

## 与其它 spec 的关系

- [[S_07]]（LLM 调用层失败恢复）：`execution_guard` 域兄弟件——S_07 管 `on_model_exception`，本 spec 管 `after_tool_call`；`llm_retry_rail` 与 `circuit_breaker` 是同域两个配置节
- [[S_09]] / [[S_10]]：可靠性域其余两件，挂点与异常源互不重叠
- openjiuwen `agent_ras`：N1 双挂互斥的另一极；`repeat_tool` 的 `ignored_tool_calls` 豁免（`invoke_tool` + `tool_name=image_get_run`）是 RAS 侧机制，本 rail 无豁免机制——若需豁免轮询工具，当前只能靠 N3 的 metadata 剥离
- StreamEventRail（任务 7 事件流域）：`__jiuwenswarm_session_id__` 键的生产者，本 rail 只读
- `ToolResultErrorDetector` 的复用方：任何需要"工具结果是否失败"判定的模块（含 skill_turbo 侧流检查器）都受 N10 前缀契约约束
- [[S_20]]（事件流）：`tool_result` 帧与终态契约的模型侧/帧侧口径须一致；本链只消费 `inputs.tool_result`，不产出帧
