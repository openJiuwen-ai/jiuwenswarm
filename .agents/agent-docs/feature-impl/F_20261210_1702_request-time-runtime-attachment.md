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
path_time: '17:02'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261210_1702_request-time-runtime-attachment.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: request-time-runtime-attachment
path_date: '2026-12-10'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261210_1702_request-time-runtime-attachment.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: f0a9012eb879916d58514c9ec19c848491d8b1ad
  migration_sha256: f85060e68a244c35f166f31ab77598074bf6efd60aac93b0ed0e061877e76adf
- migration_source: .agents/agent-docs/features/F_20261210_1702_request-time-runtime-attachment.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: f0a9012eb879916d58514c9ec19c848491d8b1ad
  migration_sha256: f85060e68a244c35f166f31ab77598074bf6efd60aac93b0ed0e061877e76adf
migration_source: .agents/agent-docs/features/F_20261210_1702_request-time-runtime-attachment.md
migration_revision: c00546704a147e0364155407a446d2f5a50cdf01
migration_blob: f0a9012eb879916d58514c9ec19c848491d8b1ad
migration_sha256: f85060e68a244c35f166f31ab77598074bf6efd60aac93b0ed0e061877e76adf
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

## 后续调整

普通用户消息改为 `<request_context>` 元信息后跟用户原文，省略 `source` 和包住正文的 `<user_message>`。保留 `type`、`origin_kind`、上传文件、用户指定的 Skill 和原生图片。历史信封继续承载宿主侧的原始字段。

内置 Work/Code 将平台和 Shell 能力从 `runtime.setting` 拆到 `runtime.environment`。模型窗口仅前置能按 section 哈希核对的初始环境附件。内置 Skills、项目指令、路径、请求时间、Git 状态和后续增量留在题后。

定向回归 275 项通过，覆盖模型窗口顺序、会话中更新、原生图像、自动任务信封兼容和 Work/Code 评测模式下的默认工具目录。工具描述语言的一组已知基线用例未纳入这次回归。

同一初始快照中的默认延迟工具目录和运行环境在模型窗口合为一条附件，目录排在环境前。合并时同步快照批次的消息数。分组、非分组和压缩恢复用例均核对合并后的顺序、Core 历史未被改写和后续增量留在题后。

## 将请求来源放入题后附件

普通外部用户输入的 `type` 和 `origin_kind` 进入 `runtime.user_origin`。该 section 复用 Core 附件快照和增量，重复的普通请求无需追加同样的正文。遇到不属于普通用户输入的消息时清除当前 section，保留原信封的来源语义。模型窗口核对到实际来源附件后省略 query 内的两个字段，附件缺失时回退至请求元信息。纯文本无其他元信息时直接保留原文。

定向回归 277 项通过，包括中英文请求首次注入、重复输入不追加、自动任务移除以及恢复普通请求后的再次注入。

## 目标分支回归

本分支使用现有的 Work 和 Code 工具装配路径。定向测试 245 项通过，覆盖延迟目录、用户消息投影、运行时附件和工具发现。

`develop` 在模型窗口中省略默认回复语言 `auto`，并保留历史 `match` 的省略规则。原始历史信封仍记录语言字段。字段缺省时按用户正文选择回复语言，显式的 `en` 或 `zh` 保留。
