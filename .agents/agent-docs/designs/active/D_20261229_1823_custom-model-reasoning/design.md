---
id: D-20261229-1823-custom-model-reasoning
type: D
title: 自定义模型的推理档位与请求模板
slug: custom-model-reasoning
stage: active
approved-date: 2026-12-29
status: in-development
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules: [model-management, web-ui]
files:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelReasoningPreview.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelAdapters.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelReasoning.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsContract.ts
  - jiuwenswarm/common/config_panel/models_handlers.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/custom_reasoning.py
  - jiuwenswarm/common/model_config_validation.py
  - jiuwenswarm/common/reasoning_injector.py
reviewers: []
created: 2026-12-29
updated: 2026-12-29
domain: protocol
scope: 个人版 Web 自定义 OpenAI Chat Completions 和 Anthropic Messages 模型的设置、预览、试连与调用
related: []
---

# 自定义模型的推理档位与请求模板

同一网关下，模型 A 可能要求顶层 `reasoning_effort`，模型 B 却要求嵌套的 `reasoning.effort`。网关地址和模型名不足以判断它接受哪种写法。保留[原有防误配原则](../../../bugfix/jiuwenswarm/channels/web/frontend/B_20261116_1636_custom-model-reasoning-policy.md)，只有用户明确选择档位后才发送自定义推理参数。

## 设置和调用

个人版 Web 的自定义模型在 OpenAI Chat Completions 和 Anthropic Messages 协议下都显示「推理」。初始选中「使用默认值」，隐藏参数与预览。选择「关闭」「低」「中」或「高」后只展开一行，左侧选择接口接受的模板，右侧显示实际 API 值。下方可折叠预览请求字段。预置模型和聊天输入框保持现状。

厂商名只标识参数格式。同一个厂商在不同协议下的字段可能不同，例如 DeepSeek 模板在 OpenAI 协议下使用 `reasoning_effort`，在 Anthropic 协议下使用 `output_config.effort`。切换协议保留档位，按新协议重新选择默认模板并计算初值，防止将旧字段或预算传到新端点。

每个模型只保存一组模板、档位和值。预览、试连和实际请求按相同的协议和模板生成推理字段。预览复用校验接口，不需要凭据或模型请求。

## 验收

- 新建自定义模型时，两种协议均从「使用默认值」开始。选「高」时，OpenAI 有七种模板，Anthropic 有五种。切换协议不保留手动修改的 API 值，过期预览不能覆盖当前协议的结果。
- 同一网关下两个模型分别选择 OpenAI 和 OpenRouter。将高档映射到 `max`，预览、试连和保存后的请求应分别带上顶层和嵌套的强度字段，互不影响。
- 「关闭」只展示可用且请求结构互异的选项。OpenAI 有六种关闭格式，其中 vLLM 使用嵌套开关。Anthropic 有原生和阿里云百炼兼容两种关闭格式。「使用默认值」清除模板，再次编辑不出现历史参数。
- 所有预算达到最大输出 Token 数时阻止试连和保存。Anthropic 原生预算至少为 1024，百炼兼容预算允许更小的正整数。切到预置厂商时不沿用自定义模板。编辑历史配置时保留其原始 API 值。

## 2026-12-29 需求确认

需求方指定自定义模型使用与预置模型一致的档位下拉，只展示当前档位的一行参数和可折叠预览。多档批量维护不在范围内。

[实施记录](../../../feature-impl/F_20261229_1823_custom-model-reasoning.md) · [当前契约](../../../specs/jiuwenswarm/common/S_02_custom-model-reasoning.md)
