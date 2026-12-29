---
id: B_20261227_1753_dispatch-log-query-preview
title: 关闭 preview_user_content 后 dispatch 日志仍打出渲染信封的字符数
type: B
author: xiaozouwyx
author_email: 552408653@qq.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py
designs: []
design_note: 只把 dispatch 日志的 query 预览来源改回用户原文，不改提示词渲染与投递内容，无独立设计。
---

# dispatch 日志 query 预览字符数修复记录

## 现象与影响

`logging.preview_user_content: false` 下，`[AgentServer] message dispatched to runner ...` 的 `query=` 打出 `query=<250 chars omitted>`，而用户在 Web 只输入了十几个字。占位符的字符数来自渲染后的提示词信封（含 `files` / `metadata` 等字段），不是用户原文长度，运维按该字符数对账会误判消息规模。

## 关联设计与当前契约

无独立设计。`preview_text` 的契约是隐藏用户内容时只保留原文长度（`<N chars omitted>`）；`[AgentServer] chat input received` 使用的是原始 `params.query`，dispatch 日志应保持同一口径。提示词渲染与投递内容不变。

## 根因与修复决策

`_run_message_stream` 的两处 dispatch 日志直接对 `inputs["query"]` 调 `preview_text`，而 `inputs["query"]` 在非 evaluation 路径已被替换为 `turn.render()` 的 JSON 信封。新增 `_user_query_preview(request, inputs)`：优先取 `request.params["query"]` 的字符串原文（strip 后）做预览，缺失或非字符串时（如交互式回答）回退到 `inputs["query"]`。

## 回归证据与适用范围

- 在 `tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py` 新增两个用例：关闭预览时 dispatch 日志为 `query=<2 chars omitted>` 且不含信封内容；开启预览时日志为 `query=你好`。
- 红绿证据：还原 `interface_deep.py` 后两用例失败（日志打印信封字符数/信封文本），应用修复后该文件 29 个用例通过。
- 未验证范围：Team / 交互式回答路径的 dispatch 日志只验证了回退分支语义，未做端到端联调。

## 防错模式与资料同步

日志预览一律走用户原文（`params.query`），不要对渲染后的 `inputs["query"]` 做长度统计。本次未新增 spec 变更。

## 遗留与后续

无。
