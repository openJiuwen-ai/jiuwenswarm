---
id: F_20261210_1702_request-time-runtime-attachment
title: 用户请求时间移入运行时附件
type: F
author: yanzhijun
modules:
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/agents/harness/common/rails
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - tests/unit_tests/agents/harness/test_native_image_run_context.py
  - tests/unit_tests/agentserver/test_system_prompt_restructure.py
designs: []
design_note: 用户直接指定此次提示词投影调整，未单独建立设计文档。
author_email: yanzhijun5@huawei.com
---

# 用户请求时间移入运行时附件

## 实施决策

用户消息 JSON 信封继续作为宿主内部的原始记录，权限与记忆逻辑仍能读取其中的 `timestamp` 和 `preferred_response_language=match`。模型窗口投影单独调整：`<user_message>` XML 不再包含 `timestamp`；普通外部用户输入的 `preferred_response_language=match` 省略，显式的 `en` 或 `zh` 仍保留。

`RuntimePromptRail` 从当前上下文的原始用户消息中读取最近一条普通外部请求时间，并写入已有的 `runtime.setting` 动态附件。检索时跳过带提示附件标记的历史消息；最新一条真实用户消息不是可识别的普通外部信封时不沿用更早请求的时间。中英文附件分别使用“当前请求时间”和“Current request time”。

`source` 表示渠道来源，`type` 表示信封中的消息类别。现有运行时状态已展示渠道，消息在模型上下文中也保留 `user` 角色，因此这两项可以从上下文获得；本次按当前请求只移动时间并省略 `match`，仍保留 `source`、`type` 和 `origin_kind` 属性。

## 契约影响

更新 [Work / Code 多模态工具加载契约](../specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md)。该变化只影响最终模型窗口中的用户消息投影和 `runtime.setting` 附件；宿主保存的原始信封不变。

## 验证

- `tests/unit_tests/agents/harness/test_native_image_run_context.py` 检查模型侧 XML 移除时间与 `match`，并确认原始历史仍保存两者。
- `tests/unit_tests/agentserver/test_system_prompt_restructure.py::test_runtime_setting_attachment_carries_current_external_user_timestamp` 检查请求时间进入 `runtime.setting`。
- 执行 `PYTHONPATH=. .venv/bin/python -m pytest -q -o addopts= -o log_cli=false --asyncio-mode=auto --tb=short tests/unit_tests/agents/harness/test_native_image_run_context.py tests/unit_tests/agentserver/test_system_prompt_restructure.py tests/unit_tests/server/test_user_turn.py tests/unit_tests/agents/harness/common/prompt/test_output_language_rules.py`：228 项通过。
