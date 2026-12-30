---
id: B_20261225_1839_team-compact-leader-context
title: 企业版 Team 模式手动压缩误用外层空壳上下文
type: B
author: hanxinyang
author_email: xyhan226@huawei.com
modules:
  - agent-runtime
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agentserver/test_context_usage.py
designs: []
design_note: 修复团队会话手动压缩与用量快照取错上下文对象的问题，沿用既有手动压缩和团队 leader 上下文契约，无独立设计。
---

# 企业版 Team 模式手动压缩误用外层空壳上下文

## 现象与影响

企业版 team 会话执行 `/compact` 后返回 `上下文已是最优，无需压缩。`（noop），实际 leader 上下文并未压缩。运行态证据：会话 `web_1a2ac5b9b3c_ac3031f828c4` 的 `/compact` 仅 44ms，`context.compact_task` 从 running 变为 succeeded，记录 `result=noop, stats=null, mode=team`，随后没有 `context.usage` 事件；而该会话聊天轮次的用量归属为 `team-leader|web_1a2ac5b9b3c_ac3031f828c4|default_context_id`。

## 根因与当前契约

Team 模式下会话适配器的 `self._instance` 只作为 `deep_agent` 参数传给 `process_team_message_stream`，外层 DeepAgent 的 ReActAgent 上下文里没有对话内容；真实执行由 TeamManager 驱动的 leader TeamAgent 完成。`compress_context`、`get_context_usage` 和 `get_context_usage_event` 原先一律读取外层 `self._instance` 的 `react_agent`/`context_engine`，因此压缩永远命中空上下文并返回 noop，用量统计与 post-compact 快照也来自空壳。

leader 的 `TeamHarness.get_deep_agent()` 返回运行中的 `NativeHarness`。其 `react_agent.context_engine` 持有会话级 leader 上下文，`native.session` 是团队子会话，且与团队会话共享 session_id；leader 压缩后的持久化必须通过该 session 调用 `commit_context`。Team 会话统计的窗口只接受 `role="leader"` 的 `context.usage` 记录。

## 修复与决策

- `compress_context`：Team 模式经 `get_existing_team_manager()`（只读、不创建单例）→ `get_team_agent(session_id)` → `harness.get_deep_agent()` 解析 leader 的 `NativeHarness`/`ReActAgent`/`ContextEngine`。压缩、token 统计和 `commit_context` 全部使用 leader 的 context、system prompt 与 session；显式 `session` 优先，否则用 `leader_runtime.session`，最后回退 `context.get_session_ref()`。Team 分支不解析/应用请求携带的模型，也不预热外层适配器的企业模型缓存，避免压缩在 leader 之外产生配置副作用。
- `get_context_usage`：Team 模式改用 leader 的 system prompt、工具列表与 `NativeHarness.get_context_usage(session_id=...)` 计算窗口占用，不再读取外层空壳；其异常回退也使用 leader 运行时自己的上下文窗口解析结果，不读取外层适配器模型配置。
- `get_context_usage_event`：Team 模式用 leader 的 `build_context_usage_snapshot` 生成 `post_compact` 快照，并在归一化前写入顶层 `role="leader"`，供 history 与团队会话统计接受。
- 不可用分支：leader 运行在外部 harness（无 `get_deep_agent`）时，压缩返回 noop、用量返回零值、快照返回 `None`；TeamManager/leader/harness/native/react_agent/context_engine 缺失，或 leader 子会话 session_id 与目标会话不一致时，压缩与用量查询抛 `RuntimeError("Team leader context is not available")`，快照返回 `None` 并记录告警。非 Team 路径（含外层 `_external_harness_binding` 的 noop/零值行为）保持不变。
- 新增 `_TeamLeaderContext`、`_resolve_team_leader_context`、`_react_agent_system_prompt`、`_zeros_context_usage`，并给 `_count_full_context_tokens` 增加仅关键字参数 `system_prompt`，避免读取或污染外层提示词缓存。

## 回归证据与范围

- Windows、Python 3.11.9、本地四仓源码（jiuwenswarm `fix/team-compact-leader-context`）：`tests/unit_tests/agentserver/test_context_usage.py` 与 `tests/unit_tests/agentserver/test_compact_command.py` 共 28 项通过（9.22s，`pytest -p no:cov`）。
- 新增覆盖：Team leader 压缩上下文/commit/统计与 session、leader 缺失或 native 缺失抛错、leader session_id 不一致拒绝、外部 leader noop、leader 用量事件 `role="leader"`、leader 用量窗口与提示词、用量异常回退使用 leader 窗口、请求模型不触发外层切换、外部 harness 绑定保持原行为。
- 未在本会话执行服务器部署或真实 team 会话端到端复验；该验证需在用户批准后按部署流程执行。

## 可复用模式与契约同步

- 任何会话级 out-of-band 操作（手动压缩、用量快照）在 Team 模式下都应先解析运行中的 leader runtime，而不是读会话适配器外层空壳 DeepAgent。
- 行为变化仅在仓内实现与测试，无公开 API、配置或前端契约变更；未修改用户文档。

## 遗留与后续

- `/compact` 请求携带的新模型选择不会在压缩前切换运行中 leader 的模型，也不作用于外层适配器（团队模型切换继续由聊天链路的 `_switch_live_team_model` 负责）；如需“切模型后立刻压缩也使用新模型”，需另行确认跨模块方案。
- 目标 issue 编号尚未确认，提交信息待用户提供编号后按其规范补齐。
