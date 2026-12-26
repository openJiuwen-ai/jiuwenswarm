---
id: B_20261214_1944_user-origin-after-compaction
title: 修复压缩后用户来源附件被清除
type: B
author: yanzhijun
author_email: yanzhijun5@huawei.com
designs: []
design_note: 沿用现行模型请求中的用户消息契约。本次修复压缩窗口中的消息识别。
modules:
  - jiuwenswarm/agents/harness/common/prompt
files:
  - jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py
  - tests/unit_tests/agents/harness/common/prompt/test_user_origin_after_compaction.py
---

# 修复压缩后用户来源附件被清除

## 现象与影响

上下文压缩仍保留真实用户 Query 时，后续请求也可能丢失 `runtime.user_origin`。附件新快照缺少 `type` 和
`origin_kind` 后，模型请求会通过兜底路径在 Query 开头写入 `<request_context>`。原文保持原样，但请求从 Query
开头发生变化，已缓存的后续前缀需要重新建立。

## 关联规约

[模型请求中的用户消息](../../../../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md#模型请求中的用户消息)规定，普通用户 Query 的来源字段放在附件里。模型窗口有
可核对的来源附件时，纯文本请求发送原文。压缩将整条 Query 合入摘要时，来源附件的重建仍以窗口中可找到的真实消息为依据。

## 根因与修复

`latest_external_user_envelope()` 从后向前查找最近的用户消息。压缩摘要或 `<recovered_context>` 也可能带
`role=user`。旧实现遇到这种消息便尝试解析用户信封，失败后返回空值。随后
`RuntimePromptRail._sync_user_origin_attachment()` 清除该 section，下一次重建的附件快照随之缺少来源信息。

查找时继续跳过已有标记的附件，并复用 Core 的 `INTERNAL_USER_PREFIXES` 跳过压缩摘要和恢复上下文。
明确标记为外部用户输入的消息按真实用户消息处理，即使正文恰好以内部标签开头。这样可以继续找到仍保留在窗口中的真实
Query，同时保留较新真实输入对旧用户来源的边界。

## 回归证据

- 单测入口为 `tests/unit_tests/agents/harness/common/prompt/test_user_origin_after_compaction.py` 中的
  `test_origin_lookup_skips_compaction_messages_but_respects_a_new_user_turn`。用例覆盖真实 Query 后接压缩摘要和
  恢复上下文，以及新用户正文以相同标签开头的情况。
- 在复测的两份实际压缩窗口中回放来源附件生成和最终 Query 投影。两份窗口都保留了真实 Query。修复后来源附件能重建，
  最终请求中的 Query 保持裸发。
