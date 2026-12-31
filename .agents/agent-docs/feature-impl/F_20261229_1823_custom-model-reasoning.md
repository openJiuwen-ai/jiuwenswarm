---
id: F_20261229_1823_custom-model-reasoning
type: F
title: 自定义模型推理参数的预览与发送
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
designs: [D-20261229-1823-custom-model-reasoning]
---

# 自定义模型推理参数的预览与发送

[设计](../designs/active/D_20261229_1823_custom-model-reasoning/design.md) · [当前契约](../specs/jiuwenswarm/common/S_02_custom-model-reasoning.md)

## 实施边界

个人版 Web 允许自定义 OpenAI 和 Anthropic 模型显式选择推理参数。此次调整放宽了[原有防误配限制](../bugfix/jiuwenswarm/channels/web/frontend/B_20261116_1636_custom-model-reasoning-policy.md)，保留默认不发额外参数的行为。配置存放在模型的 `extensions` 下，避免将内部设置传给模型。

## 两种协议的差异与修复

初版仅在自定义 OpenAI 模型中显示推理设置。前端切到 Anthropic 就会清空档位，后端预览也未传协议，直接复用 Chat 模板会把强度写到错误的字段。原下拉还将 API 的取值范围当作通用档位，关闭时出现多项相同请求。

现在只提供关闭、低、中、高四个显式档位，模板按协议和档位筛选，实际 API 值单独保存。两种协议间切换时保留档位，用目标协议计算默认模板和值。旧档位仅调整显示，避免编辑模型别名时改动原有请求。

预览和试连复用 `config.validate_model`。Swarm 按协议调用 `agent-core` 的 `build_chat_effort_plan` 或 `build_anthropic_effort_plan`。原锁定版本缺少对应函数时，`custom_reasoning.py` 按相同规则构造 `ReasoningPlan`。Anthropic 显式预算已写入原生 `thinking` 参数，试连直接读取它，确保试连的输出上限大于预算。

## 兼容网关的思考开关和预算

OpenAI 增加 vLLM 关闭模板，Anthropic 增加百炼兼容关闭和预算模板。两个关闭模板只接受固定值 `false`。vLLM 在嵌套对象中保留无关字段，重复编译同一请求时保留已有开关。百炼预算在两种协议下都发送顶层整数 `thinking_budget`。试连时输出上限须大于预算，且不超过用户显式设置的上限。

同题对照中，千问的 OpenAI 关闭组返回 0 个推理 Token，Anthropic 关闭组未返回思考块，后者没有单独的推理用量字段。两侧设置小预算后，均观察到思考输出受到限制。默认的三个预算值均可正常发送，短问题可能用不到上限。仅接受档名的响应无法证明服务按档执行。

## PR 检视回归

在 Web 中修改自定义模型名或 API 地址后，原表单会清空推理设置。现在保留档位、模板和 API 值，重新验证连接。回归测试同时核对试连和保存的参数。历史自定义模板没有定义 `on` 对应的强度，遇到该值时由用户重新选档。

批量保存遇到非法推理参数时，`config.save_all` 原先返回 `INTERNAL_ERROR`。现在与 `models.replace_all` 一样返回 `MODEL_REASONING_INVALID` 和翻译键。两条路径均验证错误响应和未写入模型配置。预置厂商与套餐继续由 `client_plan` 校验。

## 正式依赖回归

Swarm `releases/0.2.12` 将 `pyproject.toml` 和 `uv.lock` 中的 Core 固定到 `release/v0.1.24` 的合入提交 `10469201a`。Gateway 沿用 `b64d0f414`。

vLLM 关闭思考时，原实现会用 `extra_body` 中的同名选项覆盖顶层选项。回归用例同时传入顶层 `language=zh` 和嵌套的 `language=en`，修复后与 Core 一致，保留 `zh` 和其他无冲突的选项。

按锁文件安装依赖后，模型配置、请求、TUI 和 ACP 等 12 个文件的 567 项测试通过。前端模型推理、模型设置、自定义发现和中英文资源测试共 93 项通过。设置面板全套 75 项中有 2 项失败，未改动的 `4c8670351` 也能复现实验设置和语音导航的相同断言失败。

## 合入前的兼容性回归

旧配置中的空字段可能挡住新值，Messages SDK 也会用 `extra_body.output_config` 替换整个顶层对象。显式模板现在忽略未设置的旧控制项，合并格式和强度，保留关闭开关的布尔值。旧协议别名沿用原连接和端点配置。保存及运行时按模型组、路由的覆盖顺序检查预算，拒绝冲突的 `thinking_strategy`。

TUI 改名保留模板，换连接或显式改旧档位时清除模板。ACP 对已有模板的模型隐藏无法生效的通用调档项。

Windows 使用配套 Core 和本分支原锁定的 Core 分别运行模型配置、预览、SDK 请求、模型组、TUI、ACP 和空值恢复等九个测试文件，每组 491 项通过。请求在本机拦截，验证实际发送的字段，未新增外部服务调用。

## 双协议回归验证

2026-12-29，Windows 上的 `develop` 基线使用本次配套 Core 修复版，并覆盖原锁定版本缺少新函数时的兼容逻辑。

- Swarm 使用配套 Core 和原锁定 Core 各通过 262 项 pytest 测试，覆盖 `test_custom_reasoning`、`test_config_validate_model_mcc`、`test_model_config_validation`、`test_model_resource_fixes`、`test_reasoning_config` 和 `test_model_compiler_reasoning`。检查了协议对应的请求字段、配置回读、预算边界及冲突处理。
- Web 的 `test:model-reasoning` 通过 31 项，`test:custom-model-discovery` 通过 24 项，`test:i18n-locales` 通过 10 项。前端构建通过。`test:settings-panel` 通过 73 项，共 75 项，另外两项在本次修改前已失败。

其中 19 项通过真实模型构建入口和 SDK、内存 HTTP 响应核对预览与最终请求，覆盖两个协议的默认行为、所有可选模板和关闭格式。浏览器确认切换协议保留档位、重置模板和值，返回默认值后参数和预览一并收起。

在一个兼容端点进行 68 次短请求对照，模型、协议路径和推理字段均符合选择。服务端接受 31 次，另有 27 次参数被拒绝和 10 次访问被拒绝。个别模型在关闭后仍返回推理内容。连通性、实际开关和精确档位需分别验证，不能将请求成功视为上游采纳强度的证据。

发布分支分别配合本次 Core 修复版及原锁定的 Core 运行同组 262 项测试，均通过。Gateway 使用该分支原锁定版本。前端推理、自定义模型发现和中英文资源测试分别通过 31、24、9 项。浏览器和真实服务的对照结果来自开发分支。

## 初版 OpenAI 验证记录

2026-12-29，Windows 上的 `develop` 基线分别配合本次 Core `26e76bb6d` 和原锁定版本 `386ec4188`，各通过 325 项模型相关 pytest 测试。Gateway 使用原锁定版本 `acbf95e75`。Web 的模型推理、模型设置、自定义发现和中英文资源测试共 86 项通过，覆盖真实表单操作及过期预览响应。设置面板全套另有 2 项失败，涉及语音导航和实验功能，未改动的 `481a6ed5b` 同样复现。未启动桌面服务或调用外部模型。

2026-12-29，在 `releases/0.2.12` 上用 Core `11e232d62` 和原锁定版本 `f0d2d0fb5` 分别复测，Gateway 使用原锁定版本 `b64d0f414`，两组后端测试各 325 项通过。Web 模型推理 27 项、自定义发现 24 项和中英文资源 9 项全部通过。设置面板 75 项通过 73 项，另 2 项在 `0f1830101` 基线复现，原因同上。
