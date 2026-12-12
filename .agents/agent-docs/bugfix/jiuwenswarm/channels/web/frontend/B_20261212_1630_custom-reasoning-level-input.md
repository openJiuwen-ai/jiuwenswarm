---
id: B_20261212_1630_custom-reasoning-level-input
title: 自定义提供商推理档位改为手工填写
type: B
author: zhongyiwei
author_email: zhongyiwei@huawei.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelAdapters.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelReasoning.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelValidation.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/modelReasoning.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/modelSettings.test.mjs
designs: []
design_note: Issue 8307 给出问题与建议方向，用户确认自定义提供商改为手工填写；无独立设计文档。
---

# 自定义提供商推理档位改为手工填写

## 现象与影响

设置 → 模型 → 添加/编辑模型，模型提供商选「自定义」时表单不渲染「推理」字段；保存后 `config.yaml` 中该模型的 `reasoning_level` 被置为空串。用户只能手改 `config.yaml`，且再次从设置页保存该模型会被清空（Issue #8307）。影响自建网关加自定义模型名的用户：既没有 UI 入口，也没有任何说明。

## 关联设计与当前契约

无独立设计文档。`B_20261116_1636_custom-model-reasoning-policy` 中"自定义厂商始终隐藏推理选择、切换与打开时清空档位"的结论在本次被替代；该记录其余结论（未命中任何规则的预置厂商模型不展示推理选择、供应商切换使用服务端默认模型等）继续有效。

当前契约：保存路径 `jiuwenswarm/common/config_panel/models_handlers.py` 对所有模型调用 `validate_reasoning_level_for_model`（core `get_reasoning_capability`）。自定义端点先按模型名匹配跨厂商 `model_fallbacks`，未命中回退协议默认档位（OpenAI 为 `off` / `low` / `medium` / `high`，Anthropic 多一个 `max`）。运行时 `inject_reasoning_params` 不查能力表，非空即下发 core。TUI 走同一后端校验，不受影响。

## 根因与修复决策

根因：前端四处把 custom 当作"无推理能力"——`ModelDialog` 的能力直接为 `null`、`reconcileModelReasoning` 清空、`createModelDraft` 打开即置空、`validateModelDraft` 跳过校验。后端并未拒绝自定义模型的档位，因此是前端单方面隐藏并覆盖。

修复：custom 与预置厂商分开处理。

- 渲染：custom 下「推理」改为文本输入，不再用下拉；字段下方按模型名给出提示（识别到模型族 / 模型族不支持调节 / 未识别时列出协议默认档位）。提示仅作说明，不参与校验。
- 不清空：`reconcileModelReasoning` 对 custom 原样返回；`createModelDraft` 保留已保存值；`applyVendorSelection` 切换到 custom 时保留已填档位。
- 校验：前端不对 custom 做能力校验，保存时由后端按 core 能力表校验并返回可选档位；`modelDraftToEntry` 仅去除首尾空白。

考虑过的备选：

- 下拉加 `model_fallbacks` / `protocol_defaults` 镜像 core：用户选择手工填写；且镜像无法覆盖自定义 `api_base` 指向已知厂商域名或配置了 `endpoint_profile_overrides` 的场景，会出现前端可选但后端拒绝。
- 新增后端能力查询接口：未采纳，本次以后端保存校验为准。
- 前端按枚举校验手工输入：未采纳，档位词表由 core 维护，前端不复制（沿用 `modelSettings.test.mjs` 的既有约束）。

## 回归证据与适用范围

候选：分支 `fix/8307-custom-reasoning-level`，基于 `upstream/develop`（`5ede7a600`）；Windows 10，Node v24.15.0，npm 11.12.1，`npm ci` 后执行。

- `npm run test:model-reasoning`：21/21 通过，含新增的 custom 提示、历史值保留与对话框手工填写用例。
- `npm run test:settings-panel`：75 项中 73 通过。失败的 `shared Settings extension model remains product-neutral` 与 `every visible Settings control maps to an exact persistence field or RPC` 在基线 `upstream/develop` 上已失败（`usePluginSettings.tsx` 含 "enterprise" 注释；`experimental/definition.ts` 的 `team_message_delivery_enabled` 未列入用例期望），与本次改动无关。`tests/modelSettings.test.mjs` 单独运行 25/25 通过。
- `npm run test:i18n-locales`：8/8 通过。
- `npx tsc --noEmit`：通过。`vite build` 未完成：打包 `src/components/ArtifactsPanel/SpreadsheetPreview.tsx` 的 worker 时 esbuild 临时文件报 `Access is denied`，为本机环境问题，该文件未改动。
- 真实浏览器（Edge headless，分支前端 dev server 代理本机运行中的后端）：自定义提供商下「推理」渲染为文本输入并可填写；模型名未识别时提示按协议默认档位校验，识别到模型族时提示常用档位。未点击保存，本地配置未改动。
- 未验证：保存的端到端行为；后端拒绝时的提示为后端英文原文。

## 防错模式与资料同步

- 已同步 `docs/zh/配置信息.md`、`docs/en/Configuration.md`（档位清单、自定义手工填写与保存校验、`endpoint_profile_overrides`）以及设置迁移指南中英文的「推理」说明。
- 迁移指南中"自定义"表单截图未更新（截图中的表单不含新增的「推理」输入框）。

## 遗留与后续

- 保存被后端拒绝时显示后端英文原文（如 `models[0].reasoning_level must be one of: ...`），未接入 `detail_key` 双语。
- custom 指向已知厂商域名或配置了 `endpoint_profile_overrides` 时，字段提示按模型名给出，可能与后端厂商规则不一致；提示已注明以保存时校验为准。
