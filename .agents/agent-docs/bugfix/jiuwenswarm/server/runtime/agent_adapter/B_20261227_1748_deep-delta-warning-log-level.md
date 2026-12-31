---
id: B_20261227_1748_deep-delta-warning-log-level
title: DeepAdapter 把 chat.delta 追加明细记为 WARNING 造成日志刷屏
type: B
author: xiaozouwyx
author_email: 552408653@qq.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py
designs: []
design_note: 只调整逐 delta 追加日志的级别，不改流式输出与终态聚合逻辑，无独立设计。
---

# DeepAdapter chat.delta 追加日志级别修复记录

## 现象与影响

DeepAdapter 在流式转发 `chat.delta` 时用 `logger.warning` 打印每个 delta 的追加明细，长回答单轮即可产生上千条 WARNING（现场单日 3.3 万条 `run delta append`），把真正需要关注的告警压在下面。

## 关联设计与当前契约

无独立设计。`chat.delta` 是流式推理的正常事件，`run_answer_deltas` 的追加与终态 `chat.final` 聚合语义不变。

## 根因与修复决策

`note_chat_payload` 的 `chat.delta` 分支把逐 token 取证日志写成了 `logger.warning`。该日志保留排障信息但降为 `logger.debug`；`chat.final` 分支与 `visible_answer_deltas` 逻辑不变。

## 回归证据与适用范围

- 在 `tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py` 新增 `test_delta_append_logs_at_debug_level_not_warning`：WARNING 级别下不应出现 `run delta append`，DEBUG 级别下逐 delta 记录。
- 红绿证据：恢复 `logger.warning` 后该用例失败（WARNING 记录出现）；改为 `logger.debug` 后该文件 28 个用例全部通过。
- 未验证范围：生产日志量级变化需部署后按日志统计确认，未在本地长稳环境复现。

## 防错模式与资料同步

流式逐 chunk 的取证日志必须使用 DEBUG，避免按 token 级别刷 WARNING。本次未新增 spec 变更。

## 遗留与后续

无。
