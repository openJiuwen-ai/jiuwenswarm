# 纯文本工具拒绝被归一成功：schema / 帧 / 统计 / invoke_tool 四套口径分裂

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-14 |
| 严重程度 | 高：权限拒绝 / 参数非法被上报为 `success=true`，模型据此认为工具已执行；前端与统计又按失败处理，口径分裂 |
| 范围 | `agents/harness/common/tool_result_schema.py`、`common/rails/progressive_tool_rail.py`、`common/rails/stream_event_rail.py`、`common/tools/invoke_tool_tool.py`、`server/runtime/session/session_history.py`、`perf/extract.py`（仅 agent server；TUI / Web 前端代码不在本仓职责范围） |
| 测试基线 | Python 3.13；定向 196 项与扩展回归 724 项通过；`rails/` 下 10 项失败为本地 openjiuwen 文件系统锁版本不匹配（`_configure_and_begin() got an unexpected keyword argument 'operation'`），与本次改动无关 |
| 关联 spec | S_08_tool-loop-circuit-breaking.md（失败判定边界）、S_20_stream-event-emission-channel.md（`tool_result` 帧） |

## 现象

两类结果被同时判成成功：

1. 权限 rail / `ask_user` 通过 `reject(tool_result="[PERMISSION_DENIED] ...")`、
   `"[PERMISSION_REJECTED] ..."`、`"[INVALID_ARGUMENT] ..."` 写入纯文本拒绝。
   拒绝不执行工具体，但 `AFTER_TOOL_CALL` 链照常执行；统一 schema 的前缀表只认
   `[TOOL_NOT_AVAILABLE]` / `MCP error` / `[ERROR]` / 短 `Error:`，于是
   `normalize_tool_result` 落到 `status=success`、`success=True`，而 `display`
   里仍是拒绝文案。
2. `invoke_tool` 包一个以纯文本拒绝的目标工具时，`_unwrap_tool_failure` 依赖同一
   归一函数，也判成功，返回 `{"success": true}`；失败分支只带
   `success/error/tool_name/result`，缺 `status/error_code/error_message`。

同一结果在六个消费方之间分裂：历史统计认 `[PERMISSION_DENIED]` /
`[INVALID_ARGUMENT]` 为失败，schema / stream / perf / TUI / Web 认成功；
`[PERMISSION_REJECTED]` 连历史统计也不认。

## 根因

- `tool_result_schema._normalize_text` 的失败前缀是硬编码分支，权限拒绝前缀不在
  其中；`plain_text_failure_signal` 当时不存在，每个消费方各抄一份前缀表。
- `stream_event_rail._infer_tool_result_error` 的纯文本分支只认 `[ERROR]` 与
  `success: False`；code / team / auto_harness 未挂归一 rail，这是它们唯一的失败
  识别入口。
- `progressive_tool_rail._unwrap_tool_failure` 返回 `(failed, text)`，不返回机读
  错误码；`invoke_tool` 的失败返回是手写 dict，未走 schema 构造器。
- 历史统计 `_tool_stats_is_failed` 与 perf `tool_status_from_result` 各有一份
  前缀/字段判定，无法与 schema 同源。

## 决策

### 1. 纯文本失败前缀单一真相源

`tool_result_schema.plain_text_failure_signal(text) -> (failed, error_code)` 成为
唯一前缀表：

| 前缀 | `error_code` | 语义 |
|---|---|---|
| `[TOOL_NOT_AVAILABLE]` | `tool_not_available` | skip / 工具不可用 |
| `[PERMISSION_DENIED]` | `permission_denied` | 策略拒绝 / 审批超时 |
| `[PERMISSION_REJECTED]` | `permission_rejected` | 用户显式拒绝 |
| `[INVALID_ARGUMENT]` | `invalid_argument` | 模型入参非法 |
| `MCP error` | `mcp_tool_error` | MCP 传输 / 参数层错误 |
| `[ERROR]` | `tool_error` | 通用失败前缀 |
| 短 `Error:` 首行 | `tool_error` | 兼容既有工具 |
| `Exit code N`（N≠0） | `tool_exit_code` | 命令非零退出 |

`_normalize_text` 改为调用该函数；`stream_event_rail` 的纯文本分支与嵌套扫描
前缀表同步引用它。`[ERROR]:` 与权限前缀的语义边界不变：前者仍是通用错误，
后者是"拒绝执行"，两者都归 `status=error`，但错误码不同。

### 2. 统一失败判定器

新增 `tool_result_schema.tool_failure_signal(value) -> (failed, text, error_code)`，
按固定顺序判定：

1. 结构化失败 → `normalize_tool_result`；
2. 业务拒绝态 → `business_failure_signal`（`applied=false` / `status=rejected` /
   `failures` 非空）；
3. 纯文本失败前缀 → `plain_text_failure_signal`；
4. 包装信封（`result` / `data` / `raw_output` / `rawOutput`）逐层下探，JSON 字符串
   先解析再判断，深度上限 4，list 保持"全部单项失败才算失败"。

`progressive_tool_rail._unwrap_tool_failure_detail`、历史统计、perf 全部委托该
函数；`_unwrap_tool_failure` 保留二元组签名供失败循环检测器使用。

失败循环守卫与帧 / 统计**分层**：`_unwrap_tool_failure` 过滤
`permission_denied` / `permission_rejected`——用户拒绝是交互决策，不是执行错误，
不能因连续拒绝触发 `request_force_finish`；`invalid_argument` / `tool_error` /
`tool_timeout` 等执行侧错误仍正常计数。帧 / 历史统计 / `invoke_tool` 继续按
`status=error` 上报，两层语义不混用。

同时修正归一后的业务拒绝信号：`normalize_tool_result` 按 S1 把业务 `status`
改名为 `biz_status` 并补写 `success=true`，`business_failure_signal` 现在先看
`biz_status` 再看 `success`，否则 deep/flash 路径（归一 rail 在 stream rail
之前）会把 `status=rejected` 的拒绝重新上报为成功。

### 3. `invoke_tool` 返回完整 schema

- `invoke_tool` 的所有失败返回经 `tool_result_schema.build_failure_result` 构造：
  `status=error`、`success=false`、`error_code`、`error_message`，`error` 双写。
- 目标工具纯文本拒绝经 `_unwrap_tool_failure_detail` 取得 `permission_denied` /
  `invalid_argument` 等错误码后透传，不再固定 `success=true`。
- 入参校验失败归 `invalid_argument`；目标工具异常归 `tool_error`。
- 成功返回补 `status=success`，使跳过归一 rail 的 code / team / auto_harness
  也能读到完整三元组。

### 4. 历史统计重算

`_TOOL_STATS_RULES_VERSION` 从 2 升到 3：`[PERMISSION_REJECTED]`、结构化业务拒绝
与包装信封现在计入失败，旧 `tool_stats.json` 的 offset/累计值必须从头重扫，否则
同一历史在有无缓存时给出不同成功率。

### 5. 范围边界：前端不改

服务端只保证 `tool_result` 帧的 `success/status/is_error/error_code` 正确；
TUI / Web 继续按既有字段消费，不在本仓改前端判定逻辑。前端红叉闭环若仍有问题，
归前端仓（relay-claw / channels）单独处理。

## 拒绝的方案

- 扩展 `has_failure_signal` 的判定面：它与 `ToolResultErrorDetector._dict_has_error`
  逐字同源并有 parity 测试，扩大会把权限拒绝计入熔断器计数，属产品决策，不在本次
  范围。
- 把权限拒绝前缀注册进熔断器 `register_plain_error_prefix`：会让用户拒绝也触发
  "同调用连续失败收轮"，与 S_08 / S_16 的"`[ERROR]:` 与权限前缀互不消费"契约冲突。
- 在 `invoke_tool` 里再写一份文本前缀判断：会制造第七套口径。
- 直接改历史 JSONL：只影响新扫描，旧会话仍不可读；规则版本重扫即可。

## 验证

- 新增 `tests/unit_tests/agentserver/test_tool_result_plain_text_failure.py`：
  前缀表 → 归一 → 帧 → `invoke_tool` 完整字段 → perf / 历史统计同结论。
- `test_tool_success_stats.py` 增加 `[PERMISSION_REJECTED]` 扫描用例。
- `test_progressive_tool_rail_failure_loop.py` 增加权限拒绝不触发收轮、
  `invalid_argument` 仍触发收轮的对称用例。
- perf dict 分支委托 `tool_failure_signal` 后，矛盾载荷
  `{"success": true, "error": "x"}` 由 ok 变为 error（显式错误键优先，更安全）；
  属有意收敛，非回归。
- 定向回归通过：plain-text / business-failure / failure-loop / tool-stats /
  normalize-rail / stream-event；CI 全量 UT 以流水线为准。
- 扩展回归 724 项通过；10 项失败集中在 `rails/test_artifact_state_sync.py`、
  `test_concurrent_safe_todo_lifecycle.py`、`test_stream_rail_step_resume_todo.py`，
  错误均为本地 openjiuwen 文件系统锁版本不匹配，改动前即存在。

## 已知遗留

- 熔断器仍只认 `[ERROR]:`；`tool_failure_loop` 也过滤 `permission_denied` /
  `permission_rejected`。权限拒绝是否计入任何循环收轮需产品确认；当前保持
  "工具结果失败"与"执行错误熔断"两个层次分离。
- relay-claw / TUI / Web 前端不在 agent server 范围；本次只保证 wire 帧
  `success/status/is_error/error_code` 正确，前端按既有字段消费。
- 旧历史帧没有 `success` 字段时服务端无法回填；如需修正旧数据展示，由前端仓
  按自身历史兼容策略处理。
