---
id: S_02_custom-model-reasoning
type: S
title: 自定义模型推理参数规约
updated: 2026-12-29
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
---

# 自定义模型推理参数规约

## 配置

每个自定义 OpenAI Chat Completions 或 Anthropic Messages 模型可在 `model_client_config.extensions.reasoning_profile` 保存一组配置，例如 `{"template":"openai","level":"high","value":"max"}`。模板只决定请求字段，不改变连接地址或凭据。

- `level` 取 `off`、`low`、`medium` 或 `high`。「使用默认值」不存配置，不发送显式推理指令。
- `template` 由协议和档位限定。下表列出新建配置的可选项。关闭时，相同的请求结构只保留一项。
- `value` 是实际请求值。字符串格式允许 1 至 64 个 ASCII 字母、数字、点、下划线或连字符，保留大小写。预算为 1 至 9 位十进制正整数字符串，发送时转成数字。所有预算均小于已配置的 `max_tokens`。仅 Anthropic 原生的 `thinking.budget_tokens` 要求至少 1024。

| 协议 | `low`、`medium`、`high` | `off` |
|---|---|---|
| OpenAI | `openai`、`deepseek`、`zai`、`qwen`、`openrouter`、`together`、`thinking-budget` | `openai`、`openrouter` 默认用 `none`，允许改值。`deepseek` 固定为 `disabled`，`qwen`、`together`、`vllm` 固定为 `false`。`vllm` 只发送 `chat_template_kwargs.enable_thinking=false`，保留其他模板参数。 |
| Anthropic | `anthropic`、`anthropic-deepseek`、`anthropic-zai`、`anthropic-budget`、`anthropic-qwen-budget` | `anthropic` 发送 `thinking.type=disabled`，`anthropic-qwen` 发送顶层 `enable_thinking=false`。 |

## 编辑与兼容

- 初次选档或切换协议时，使用当前协议的同名模板。切换协议保留档位，重置模板和 API 值。切换档位时优先保留可用模板并重算初值。两种协议的百炼预算都发送顶层 `thinking_budget`，按低、中、高分别预填 1024、4096、8192。Anthropic 原生预算分别预填 2048、8192、16384。
- 旧版 OpenAI 配置中，`minimal` 回显为 `low`，`xhigh` 和 `max` 回显为 `high`，`off` 下的 `zai` 回显为 `deepseek`。仅回显时保留原 API 值。`string-thinking` 仅在已有该模板的配置中可编辑。
- Web 编辑已有自定义模型时，修改模型名或 API 地址保留推理档位、模板和 API 值。试连和保存都显式提交这组参数。
- 同一模型更新时，显式传对象替换整组设置，传 `null` 清除。省略时仅在连接信息未变的情况下保留。其他扩展互不影响。预置厂商沿用原有 `reasoning_level` 规则。

- 自定义连接使用 Core 兼容的 Chat 协议别名时，按 OpenAI 模板编码，保留原提供商和端点配置。账号登录及 Responses 模式不使用 Chat 模板。
- TUI 仅更新别名时保留模板，换连接或显式改用通用档位时清除旧模板。ACP 不为已有模板的模型显示通用档位。

## 预览、试连和正式调用

`config.validate_model` 的 `operation=preview_reasoning` 接收 `model_provider` 和 `reasoning_profile`，返回 `reasoning_params`。未传协议时兼容旧请求，按 OpenAI 处理。预览不试连、不写配置。普通试连使用草稿，正式调用使用所选模型的生效配置。显式模板的 API 值不再经过通用档位换算。请求不含 `reasoning_profile` 本身。

模型本身的输出上限及每条路由最终生效的上限都须大于推理预算。路由的非空上限优先于模型组，模型组的非空上限优先于模型。

OpenAI 的 vLLM 关闭模板仅设置 `chat_template_kwargs.enable_thinking=false`。同名的非推理选项优先取请求顶层 `chat_template_kwargs` 中的值，其次取 `extra_body.chat_template_kwargs` 中的值，最后取连接默认值。

已有模板时，模型的其他请求参数、模型组和路由覆盖项不得重复声明推理控制字段，包括 `thinking_strategy`。旧请求中的空值不覆盖显式开关或档位。`output_config.effort` 与模板冲突时拒绝提交，保留无冲突的 `output_config.format`。`config.save_all` 和 `models.replace_all` 对非法模板、非法值及冲突均返回 `MODEL_REASONING_INVALID`，并通过 `detail_key` 指定可翻译的错误提示。

[设计](../../../designs/active/D_20261229_1823_custom-model-reasoning/design.md) · [实施记录](../../../feature-impl/F_20261229_1823_custom-model-reasoning.md)
