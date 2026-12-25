# 失败快停指纹含重试标记，模型换 requestId 重试即换键导致快停不触发

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_22 / tool-failure-loop-retry-marker |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/progressive_tool_rail.py`（`_failure_loop_key` / `tool_failure_loop` / `terminal_result_loop`） |
| 归档日期 | 2026-12-15 |
| 关联 spec | [[S_08]]（「终态失败快停：`tool_failure_loop`」节的计数键口径修订） |
| 外部材料 | 问题单 BUG20261204430899 复测包 `officeace-logs-2026-12-11T02-40-05-235Z`（会话 `officeclaw_91327aec6245f69d3412ec13`，请求 `9fc412e7`） |

## 复现场景

25 页《三国演义》PPT 生成 case：模型对 `apply_ops` 连续产出语义非法参数（`target` 出现拼接键 `el": "e_9"`，服务端以 unknown key / `PPTX_REPEATED_INVALID_OP_FIELDS` 拒绝并返回正确示例），每次重试只把 `requestId` 换成新值（`sgy-p02-toc-01/02/03`、`-a-01/02`，后续 `sgy-p02-v2` 多笔）。

失败判定本身正常：`business_failure_signal` 识别 `applied:false / status:rejected`，事件层标了 `is_error: true`。但 `execution_guard.tool_failure_loop`（阈值 3）始终未触发。请求持续 1168s（43 次 LLM、70 次工具调用），其间累计 3 次 `ReasoningToolLoopCompact`，第 3 次命中 `bailout_threshold=3` 后 `ContextProcessorRail` abort run，任务以 `error_class=tool` 失败。

## 根因

`_failure_loop_key` 用**完整参数 JSON**（`json.dumps(arguments, sort_keys=True)`）作为计数指纹。`requestId` 是幂等重试标记，模型每次重试都会重新生成，指纹随之改变——5 次同形态失败落入 5 个计数槽，每槽计数停在 1，阈值 3 永远达不到。

`invoke_tool` 路径还有第二处放大：内层 `arguments` 为 JSON 文本时不做解析，字符串比对使每次重试都成为新参数。

## 修复口径

1. 计数指纹只在**顶层**剔除 `requestId`：它是幂等重试标记，每次重试重新生成，且不改变操作语义。
2. `invoke_tool` 的内层参数为字符串时先用 `_try_parse_json_dict` 解析，再按同一口径处理。
3. 嵌套字段（如 `target.clientRef`）不剔除：它可能是操作对象身份，剔除会把"不同对象的同错误失败"折叠成同一次调用。
4. 阈值、错误全文判等、同迭代批合并、fail-open 与 force-finish 语义均不变；`terminal_result_loop` 共用同一指纹，一并受益。

## 边界

- 只有顶层 `requestId` 不同 → 计同参失败（本修复目标）。
- 参数实质变化（换页 `slide`、换 op、换嵌套引用）→ 仍是新计数，不会被误快停。
- 修复只让"同形态重试"按设计在阈值处收轮，不改变模型能否写出合法参数；模型侧根因不在本仓。

## 验证

- `tests/unit_tests/agentserver/test_progressive_tool_rail_failure_loop.py` 新增 4 条用例：仅换顶层 `requestId` 三笔触发快停；`invoke_tool` 内层 `requestId` 变化触发快停；换 `slide` 计为新操作不触发；嵌套 `target.clientRef` 换对象不折叠（计数各为 1）。
- 回归：`tests/unit_tests/agents/harness/common/rails/`、`tests/unit_tests/agentserver/rails/`。
