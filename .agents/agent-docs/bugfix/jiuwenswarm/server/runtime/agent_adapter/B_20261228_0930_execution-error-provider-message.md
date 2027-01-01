---
id: B_20261228_0930_execution-error-provider-message
title: 轮次失败消息整段透传：提取 SDK body 内的 provider message 给用户看人话
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules:
  - agent-runtime
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agentserver/test_execution_error_provider_message.py
designs: []
design_note: 局部缺陷修复，无独立设计；复用 model_failure_summary/mask_sensitive 既有净化工具，提取链失败不丢错误。
---

# 轮次失败消息整段透传：提取 SDK body 内的 provider message 给用户看人话

## 现象与影响

基线为 upstream/develop 的 45a204b9db（2026-12-28）。Core 轮次层把模型调用
失败原文（`error_message=str(exc)`，harness/deep_agent.py:5106）原样放进
`execution.error` 事件的 message——429 限流时用户在聊天界面看到的是整段
SDK 包装文本：

```
[181001] model call failed, reason: openAI API async stream error:
RateLimitError: Error code: 429 - {'error': {'code': 'QUOTA_EXCEEDED',
'message': '使用时段额度已用尽，18:41 后恢复', 'request_id': '...'}}
```

真正有用的一句话（provider body 里的 message）埋在中间，request_id、
异常类名等诊断噪音整段外露。

## 根因

`_execution_error_payload`（interface_deep.py `_execution_error_payload`）
的两个提取分支前置都不命中完整包装文案：

1. message 为空/`"execution error"` 时从 `error`/`detail` 键提取——Core
   轮次失败 payload 只有 `code/message/goal` 三键（harness/schema/
   interaction.py:182），`error`/`detail` 键不存在，提取链没输入；
2. message 在泛词表（`execution error`/`模型调用失败` 等全等匹配）时同样
   从 `error`/`detail` 提取——完整 181001 文案不在表内，分支不进；
3. 前端 `modelErrorText` 的 `PLACEHOLDER` 是全串锚定正则
   （`^(?:execution error|...)?$`），完整文案不命中 → `return original`
   原样展示。前后端两层提取对 429 场景双双失效。

## 修复决策

在 `_execution_error_payload` 补第三条提取路径（完整包装文案专用），与
既有两条互斥分支并列，最小 diff：

1. 新增模块级 `_ERROR_BODY_RE`（定位 SDK 错误文本里的
   `Error code: N - {...}` body）、`_MODEL_FAILURE_PREFIX_RE`
   （`[Retry n/m]` 可选前缀 + `[181001]` / `model call failed` /
   `模型调用失败`，与 `model_failure_summary` /
   `chat_model_errors._MODEL_FAILURE` 的既有判据对齐）及 body 长度上限
   `_MAX_PROVIDER_BODY_CHARS`；
2. message 命中包装前缀且**存在 body** 时：`_extract_provider_error_message`
   用 `ast.literal_eval` 解析 body（repr 单引号/JSON 双引号兼容；message
   内含逗号、引号、嵌套结构天然正确），取 `error.message` 过
   `mask_sensitive` 后作为展示文案；literal_eval 对畸形 body 的异常面很宽
   （unhashable key 抛 TypeError、深嵌套抛 RecursionError 等），统一
   `except Exception` 回落——畸形输入走摘要而不是让整条 error 帧被
   `_parse_stream_chunk` 顶层兜底吞掉；
3. **无 body 的包装文案保留原文（含 `[181001]` 前缀）**——前端
   `chatError.ts` 的 `MODEL_OUTPUT_LIMIT_PATTERN` 等展示判定按该前缀锚定，
   body-less 文本改写会造成跨端契约回归；
4. body 存在但解析失败 → 回落 `model_failure_summary` 摘要（剥包装头、
   `{` 处截断、160 字符限长、脱敏）——此时原文是 SDK 天书，摘要优于原文；
5. 两条路径都拿不到内容 → 保留原文，绝不丢错误。

泛词分支的 `error`/`detail` 提取同样先试结构化提取再回落摘要，与 message
路径行为一致。

行内定制的限流/额度错误码与展示后缀（特定客户侧约定）不进入本仓。

## 测试与验证

新增 8 用例（tests/unit_tests/agentserver/
test_execution_error_provider_message.py，红绿双向）：

1. `test_provider_body_message_extracted_over_wrapped_text`：repr 单引号
   body、message 非末字段（后跟 request_id）→ 提取人话，code/goal/
   event_type 保持；基线红 → 修复绿；
2. `test_json_body_message_extracted`：JSON 双引号 body、message 内含逗号
   → 提取不断裂；基线红 → 修复绿；
3. `test_retry_prefix_still_extracts`：`[Retry 2/3]` 前缀包装文案同样提取
   （与既有判据对齐）；基线红 → 修复绿；
4. `test_malformed_body_falls_back_to_summary`：unhashable dict key 畸形
   body（TypeError 形态）→ 摘要、无 `{` 外漏、帧不丢；基线红 → 修复绿；
5. `test_unparseable_body_falls_back_to_summary`：闭合但非法字面量 body →
   摘要（无 `{`、≤160）；基线红 → 修复绿；
6. `test_wrapped_text_without_body_keeps_original_prefix`：body-less 包装
   文案（output limit 形态）→ 原文保留、`[181001]` 前缀完好（跨端契约）；
   守卫，基线绿；
7. `test_plain_business_message_untouched`：非模型包装 message 原样；守卫，
   基线绿；
8. `test_placeholder_with_error_field_still_summarized`：泛词 message +
   `error` 键的既有摘要行为保留；守卫，基线绿。

基线（upstream/develop 45a204b9db 的 interface_deep.py）跑新用例
5 failed / 3 passed；修复后 8 passed。

相邻回归：`test_agentserver_regressions.py` 55 passed / 4 failed（基线
同跑同样 4 failed，既有红）；`test_deep_adapter_stream_end_final.py`
1 passed / 26 failed（基线同跑同样 26 failed，为 venv 换装 develop 钉的
Core 4b98e74828 后的环境性既有红）——本修复零新增红。
