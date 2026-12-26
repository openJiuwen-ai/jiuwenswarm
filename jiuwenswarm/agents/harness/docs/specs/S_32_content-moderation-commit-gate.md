# S_32 敏感内容延迟提交闸门

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_32 / content-moderation-commit-gate |
| 关联模块（jiuwenswarm 仓） | `jiuwenswarm/agents/harness/common/moderation_detection.py`、`jiuwenswarm/agents/harness/common/rails/content_moderation_commit_rail.py`、`jiuwenswarm/server/runtime/session/moderation_state.py`、`jiuwenswarm/agents/harness/common/session_ops_service.py`；装配点 `server/runtime/agent_adapter/deep/adapter_statics.py`、`interface_deep.py`、`interface_flash.py`、`interface_code.py`、`agents/swarm/providers/builtin_rails.py`、`agents/swarm/config_specs.py`、`agents/swarm/registry.py` |
| 关联模块（agent-core 仓，跨仓契约） | `openjiuwen/core/single_agent/rail/base.py`（`@rail` 重试循环、`request_retry` / `request_force_finish`）、`openjiuwen/core/context_engine/context/context.py`（`get_messages` / `set_messages` / `context_message_id`） |
| 最近一次修订日期 | 2026-12-25 |
| 关联 feature | F_09_content-moderation-commit-gate.md |

## 范围 / 边界

本规约管**同一模型、同一网关、判定稳定**条件下，网关内容审核拒绝后如何避免污染上下文：

- 每轮 ReAct 迭代（user message + assistant + tool results）先 pending，下一次模型调用成功后才提交；
- 下一次调用被敏感拦截时，摘掉 pending 轮、截断上下文并结束任务；
- 被摘内容的指纹持久化，冷启动从 `history.jsonl` 重建时跳过。

不管：

- 跨服务商换模型（A 积累的上下文被 B 判敏感，只能有损或切回 A）；
- 网关侧“整段 prompt 审核”策略；
- 上下文溢出恢复 → [[S_07]]；普通重试 / 鉴权 / 限流 → [[S_07]]；
- 历史隔离阶梯、探针预检、payload 指纹熔断（已废弃的旧方案）。

## 不变量

- **N1（延迟一轮提交）**：一轮（一次 ReAct 迭代的 user message + assistant + 工具结果）只有在**下一次模型调用**成功（无敏感拦截信号）后才成为 committed。任意时刻至多一轮 pending。
- **N2（pending 边界 = 最后一次成功调用之后的增量）**：`before_model_call` 解析 committed 边界并保存 pending 消息引用；尾部是孤立 user message 时该 user 属于新一轮，不随上一轮提交。`get_context_window` 压缩（如 RoundLevelCompressor）改写上下文后，`_relocate_committed` 按 `context_message_id` 在压缩后的列表中重新定位边界；首条 pending 消息被压缩吞掉时安全边界为 0，提交与摘除都在压缩后的上下文上重新校验。
- **N3（整轮原子摘除）**：输入侧拦截（403 敏感错误、200 固定话术）时，摘掉 committed 边界之后的全部消息（含 pending 轮的 user message 与当前失败轮 user message），user 消息不例外；截断后上下文只保留 committed 前缀。
- **N4（输出侧不摘上一轮）**：明确输出信号（`finish_reason ∈ {content_filter, sensitive}`，或异常文本里的 `OUTPUT_MODERATION_ERROR_MARKERS`）优先于输入/固定话术信号：输入已通过，提交 pending、只丢弃并替换本轮输出；同时把当前 request_id 记入 `excluded_final_request_ids`，重建历史时跳过该请求的 `chat.final`（及同轮 reasoning），保留其已提交的 user / tool 记录。若响应同时是固定话术且 `finish_reason=content_filter`，按输出侧处理。
- **N5（不重试）**：敏感拦截不调用 `request_retry` 继续真实模型请求；异常路径为让 `@rail` 包装器消费 `force_finish`，调用一次 `request_retry(0)`，下一次 before 钩子即返回 `force_finish` 结果，不再进入模型调用。
- **N6（强信号才触发）**：仅 `MODERATION_ERROR_MARKERS`（含 `ModelArts.81011` / `input text may contain sensitive information` / `sensitive_input`）、200 固定话术三信号、输出侧 `finish_reason` / `OUTPUT_MODERATION_ERROR_MARKERS` 触发；判定沿异常链同时读取文本与状态码（`status_code` / `response.status_code`），链上任意状态码不在 `{400,403,422}` 即拒绝，超限、401、429、网络、5xx 交给其它 rail。
- **N7（持久化防复发）**：sidecar 记录被摘实例的精确身份：user 按 `excluded_request_ids`；assistant final 按 `excluded_final_request_ids`；tool_call / tool_result 按 `excluded_tool_call_ids`；其余内容指纹按产生它的 request_id 存 `excluded_hashes_by_request`（无 request_id 的遗留/摘要才落全局 `excluded_hashes`）。`_build_context_messages_from_history` 按 history 记录的 request_id / tool_call_id 匹配，不再用全局内容哈希误删其他轮相同文本；摘除时间写 `dropped_since_ts`（最近一次丢弃），早于它的摘要全部作废，摘要身份同时按 user / assistant 检查。user 历史存展示文案而 rail 看到模型侧 prompt，故 rail 在 `before_model_call` 把尾部 user 消息指纹绑定到当前 request_id，响应消息 metadata 携带产生它的 request_id，摘除时转记相应 request。
- **N8（冷启动边界）**：无状态或边界指纹失配时，把最后一轮视为 pending（`_last_round_start` 返回最后一个 assistant 消息下标，无 assistant 时为 0）；`initialized=True` 且 `committed_count=0` 表示“尚无已提交内容”，不得退化为 last-round 推断。
- **N9（Team 成员隔离）**：Team 成员共享产品 session_id；rail 以 session `_team_cache_scope` / `source_agent_id` 作为 sidecar 文件 scope（文件名带 scope 哈希），leader 与各 teammate 的提交边界互不覆盖。Team 实际装配走 swarm 声明式 provider `swarm.content_moderation`（`builtin_rails.py` + `config_specs.py` common/code 列表）；legacy `team_runtime_inheritance.build_member_rails` 的结果只被热更新筛 3 类 rail，不再挂载 moderation rail。

## 接口契约

- `ContentModerationCommitRail(notice: str = MODERATION_COMMIT_NOTICE)`，`priority = 95`，`inherit_to_subagents = False`。
- 钩子：`before_model_call`（解析边界并写入 `ctx.extra`）、`after_model_call`（提交 / 固定话术摘除 / 输出侧拦截）、`on_model_exception`（敏感错误摘除 + 结束）。
- 结束任务：`ctx.request_force_finish({"output": notice, "result_type": "answer"})`；异常路径额外 `ctx.request_retry(0)` 供包装器消费。
- 设置 `ctx.extra["_content_moderation_commit_handled"] = True`，`FlashTodoRail` 的 `after_model_call` / `finish_close` 见此标记跳过 todo 收尾，按 drop 释放已 armed 的 close gate / refusal scrub hold，并复用 `_close_open_task_segment` 取消进行中的待办（提示正文由 moderation notice 提供，不重复写 `MODEL_REFUSAL_BODY`）。
- 消息文本归一由 `moderation_state.normalize_message_content` 统一提供（list content 取 str 项与 dict `text` 字段），rail 指纹与历史重建共用。
- 检测函数：`is_moderation_error(exc)`、`moderation_error_kind(exc)`（`input` / `output` / `None`）、`is_canned_moderation_refusal(response)`、`is_output_moderation_block(response)`。

## 数据结构

`ModerationState`（`server/runtime/session/moderation_state.py`，sidecar `content_moderation_state.json`；Team 成员 scope 后缀哈希）：

| 字段 | 含义 |
|---|---|
| `initialized` | 是否已建立提交边界；未初始化时冷启动按最后一轮 pending 推断 |
| `committed_count` | 已提交前缀的消息条数 |
| `committed_last_fingerprint` | 已提交前缀最后一条消息的 `role + content` 指纹 |
| `excluded_hashes` | 无 request_id 的遗留/摘要内容指纹（上限 4096） |
| `excluded_hashes_by_request` | request_id → 该请求被摘内容指纹（总上限 4096） |
| `excluded_tool_call_ids` | 被摘 assistant / tool 消息的 `tool_call_id`（上限 1024） |
| `excluded_request_ids` | 被摘 user 消息所属 request_id（上限 1024） |
| `excluded_final_request_ids` | 被拦/被摘 assistant final 所属 request_id（上限 1024） |
| `user_request_ids` | 待提交 user 消息指纹 → request_id 映射（上限 1024） |
| `dropped_since_ts` | 最近一次丢弃时间，早于它的摘要全部作废 |

读写方：`ContentModerationCommitRail` 读写；`session_ops_service._build_context_messages_from_history` 只读；`fork_session` 复制（`has_state()` 为真即复制，含 `initialized=True, committed_count=0`）。

## 执行路径全景

- **P0 正常调用**：`before_model_call` 记录 committed/target 与 pending 消息引用；正常响应仅在 `after_model_call` 提交状态（并在响应 metadata 标记产生它的 request_id），不改上下文与响应。
- **P1 正常提交**：模型调用可能触发 `get_context_window` 压缩；`_commit_pending` 先用 `_relocate_committed` 在压缩后上下文按 `context_message_id` 重定位边界，再以当前窗口重算 `commit_target` 并推进 `committed_count` 与指纹。
- **P2 输入侧异常拦截**：`on_model_exception` 判定 `kind == "input"` → `_drop_pending(defer_finish=True)` 在压缩后上下文重定位边界、记录精确摘除标记、`set_messages(messages[:committed])`、`request_force_finish` + `request_retry(0)` → `@rail` 重入 before 钩子 → 返回 `force_finish` 结果。
- **P3 固定话术拦截**：`after_model_call` 输出侧信号优先判定后命中三信号 → `_drop_pending` 摘除 → 替换响应正文为 notice 并 `request_force_finish`；当前 request_id 记入 `excluded_final_request_ids`。
- **P4 输出侧拦截**：`after_model_call` 命中 `finish_reason` 或 `on_model_exception` 判定 `kind == "output"` → `_commit_pending` → 记录当前 request_id 的 final 排除与响应 tool_call_id → 丢弃本轮输出并 `request_force_finish`；UI history 保留，重建模型上下文时跳过该请求 final。
- **P5 冷启动重建**：`_build_context_messages_from_history(history_records, session_id=...)` 按 `excluded_request_ids` / `excluded_final_request_ids` / `excluded_tool_call_ids` / request-scoped `excluded_hashes_by_request` / 全局 `excluded_hashes` / `is_summary_invalidated`（最近一次丢弃边界）跳过被摘实例；reasoning 分片先累积，flush / `chat.final` 时按整段文本 + chunk request_id 比对指纹；`load_moderation_state` 异常降级为空状态。

## 异常分支与退出路径

| 场景 | 行为 |
|---|---|
| 敏感错误（403 81011 / 400 data_inspection 等，输入侧） | 摘 pending 轮 + 当前 user message，结束任务，返回 notice |
| 输出侧异常（403 81011 + `Output text May contain sensitive information`） | 提交 pending、保留输入，丢弃本轮输出，结束任务 |
| 200 固定话术 | 摘 pending + 当前 user，固定话术不进入上下文；当前 request final 记入排除 |
| 输出侧 `content_filter` / `sensitive`（含同响应带固定话术） | 提交 pending，丢弃本轮输出，结束任务；输出侧信号优先 |
| 首轮即敏感（无 pending） | 摘掉当前 user message，结束任务 |
| 压缩改写上下文后拦截/提交 | 按 `context_message_id` 重定位边界；首条 pending 被压缩则安全边界 0 |
| SDK 包装后的 429 / 502 带审核字样 | 沿异常链提取真实状态码，非 `{400,403,422}` 不进入审核处理 |
| 超限 / 401 / 429 / 网络 / 5xx | 不摘除、不结束，交 [[S_07]] |
| 状态文件损坏 / 缺失 | 降级为空状态；冷启动按最后一轮 pending 推断 |

## 边界 case 清单

| 场景 | 现行为 | 风险 | 测试覆盖 |
|---|---|---|---|
| 正常多步工具调用 | 每步下一调用成功后提交 | 无 | `test_round_is_committed_after_next_call_succeeds` |
| 压缩后拦截 | 按 `context_message_id` 重定位 committed，摘除 pending | 首条 pending 丢失时丢整窗 | `test_compression_relocates_committed_boundary_on_drop`、`test_compression_without_pending_survivors_drops_compressed_context` |
| 压缩后提交 | 在当前窗口重算 target | 无 | `test_compression_relocates_boundary_and_commits_current_window` |
| 流式输出被 content_filter 拦 | history 保留，重建跳过该 request final/reasoning | 无 | `test_output_block_excludes_streamed_final_history_for_request` |
| 输出侧 403 异常 | 保留输入、提交 pending | 无 | `test_output_moderation_exception_keeps_verified_input` |
| 固定话术 + content_filter 同响应 | 输出侧优先、不摘输入 | 无 | `test_output_finish_reason_wins_over_canned_text` |
| SDK 包装 429/502 带审核字样 | 沿 cause 链取状态码排除 | 无 | `test_wrapped_429_and_502_with_moderation_marker_are_ignored` |
| 上一轮最终回答被下一轮拦 | 摘掉回答 + 当前 user message | 用户需重问 | `test_pending_round_is_dropped_on_moderation_error` |
| 首轮问题本身敏感 | 摘掉 user message | 用户需重问 | `test_first_round_moderation_error_drops_current_user_message` |
| 固定话术 | 摘除 + 替换响应 | 无 | `test_canned_refusal_drops_pending_and_replaces_response` |
| 输出侧拦截 | 提交 pending、丢弃输出 | 无 | `test_output_side_block_commits_pending_and_drops_output` |
| 冷启动无状态 | 最后一轮视为 pending（尾部为 user 时上一 assistant 仍 pending） | 边界推断误差 | `test_cold_start_treats_last_round_as_pending`、`test_cold_start_with_trailing_user_keeps_last_answer_pending` |
| 同文跨轮（"继续"） | 按 request/final/tool 实例精确排除，不误删其他轮 | 无 request_id 遗留记录退全局哈希 | `test_history_rebuild_does_not_delete_same_text_in_other_requests` |
| 历史展示内容 ≠ 模型侧 prompt | 按 request_id 跳过被摘 user 记录 | 旧 sidecar 无映射时退回指纹 | `test_dropped_user_request_id_skips_different_display_content` |
| 两次拦截之间的摘要 | 以最近一次丢弃时间为界作废 | 无 | `test_second_drop_invalidates_summaries_written_between_drops`、`test_summary_exclusion_matches_user_and_assistant_identity` |
| fork 首轮零边界 | `has_state()` 含 initialized，复制到分支 | 无 | `test_fork_copies_initialized_zero_moderation_boundary` |
| Team 成员共享 session_id | sidecar 文件名带成员 scope 哈希 | 无 | `test_team_members_isolate_state_by_member_scope` |
| Team 声明式装配 | 6 份 spec（team/code.team/team.plan × leader/teammate）均含 provider | 无 | `test_enrich_team_spec_mounts_moderation_for_all_profiles` |
| flash 拦截时已 arm hold / 有进行中待办 | 释放 hold 并按拒答收尾取消待办 | 无 | `test_flash_after_model_call_releases_holds_when_moderation_handled`、`test_moderation_handled_finish_close_cancels_open_todos` |
| 状态读取异常 | 降级为空状态继续重建 | 敏感过滤暂时失效 | `test_history_rebuild_degrades_when_state_load_fails` |

## 修改检查单

- 改 `MODERATION_ERROR_MARKERS` / `OUTPUT_MODERATION_ERROR_MARKERS` / `OUTPUT_BLOCK_FINISH_REASONS` → 同步单测与装配点，确认 429/502/81001 仍被排除，输出侧信号优先于输入/固定话术。
- 改 `ModerationState` 字段 → 同步 `from_dict` 兼容、sidecar 版本号、`fork_session` 复制（`has_state()`）与历史重建过滤。
- 改 `@rail` 重试/`force_finish` 契约（agent-core）→ 复核 N5 的“异常路径必须 `request_retry(0)`”是否仍成立。
- 改 agent-core 压缩 / 消息 schema → 复核 `context_message_id` 稳定 ID 与 `_relocate_committed` 的压缩后重定位。
- 改 `FlashTodoRail` 固定话术路径 → 保留 `_content_moderation_commit_handled` 短路、drop 收口与进行中待办取消。
- 改 adapter / swarm 装配名单 → 同步 `test_content_moderation_commit_rail_assembly.py` 的 deep / code / flash / team（swarm 声明式 6 份 spec）守护。
- 改 Team 成员 session 身份 → 复核 `_state_scope` 与 sidecar scope 文件名，确保 leader/teammate 不共享边界。

## 与其它 spec 的关系

- [[S_07]]：溢出恢复与重试 rail 的边界；本 rail priority 95 晚于 overflow 100、早于 `FlashTodoRail` 90。
- [[S_04]]（server/runtime/docs）：`_build_context_messages_from_history` 与 warmup/rewind 的会话重建契约。
- 提交约定见 `docs/AGENTS.md`；本特性按 feature 三连续提交（代码 / 测试 / 文档）。
