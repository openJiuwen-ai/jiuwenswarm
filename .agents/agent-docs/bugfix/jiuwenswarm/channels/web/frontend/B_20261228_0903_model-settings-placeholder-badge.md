---
id: B_20261228_0903_model-settings-placeholder-badge
title: 设置→模型 占位或不可用连接缺少行内警示
type: B
author: xiaozouwyx
author_email: 552408653@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/server/jiuwenmate
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/model_config_validation.py
  - jiuwenswarm/common/config_panel/models_handlers.py
  - jiuwenswarm/server/jiuwenmate/service.py
  - jiuwenswarm/channels/web/frontend/src/types/index.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelsSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/modelGroupsSettings.test.mjs
  - tests/unit_tests/test_model_resource_fixes.py
designs: []
design_note: 复用 jiuwenmate 目录已落地的不可用分类（placeholder/incomplete/invalid），仅把分类抽到 common 并在 models.list 透出，前端按 reason 渲染徽章。
---

# 设置→模型 占位或不可用连接缺少行内警示

## 现象与影响

「设置 → 模型」把 API Key 为模板占位值（如 `sk-xxxxxxxxx`）、字段不完整或连接配置无效的模型当作正常卡片展示，用户看不出它为什么在会话/小九里用不了。B_20261217_1343 已在模型选择器侧给出提示并留下「设置页加行内警示徽章」的后续项。

## 关联设计与当前契约

`placeholder_model_records`（`server/jiuwenmate/service.py`）已定义 `reason_key` 三值枚举 `placeholder` / `incomplete` / `invalid`，本次把它作为共享分类：`models.list` 的响应新增可选字段 `unusable_reason`（纯新增，旧前端忽略），不改既有字段与 `replace_all` 保存语义。

## 根因与修复决策

1. `common/model_config_validation.py` 新增 `model_client_unusable_reason(client)`（placeholder → incomplete → invalid → None），复用 `is_placeholder_model_entry` 与 core 的 `ModelClientConfig` 校验。
2. `server/jiuwenmate/service.py` 的 `is_configured_model_client` / `placeholder_model_records` 改为复用该函数，行为不变。
3. `models_list_handler` 为非登录模型条目追加 `unusable_reason`（登录/免费模型不标，避免误伤网关鉴权的 login 模型）。
4. 前端：`ModelEntry` 增 `unusable_reason`；`parseModelsPayload` 按白名单归一；模型卡片标题旁渲染 `Tag variant="warning"`，文案取新增 i18n key `settingsPanel.models.unusableReason.*`（zh+en）。

## 回归证据与适用范围

- 后端：`pytest -o addopts="" -p no:cacheprovider tests/unit_tests/test_model_resource_fixes.py jiuwenswarm/tests/unit_tests/server/jiuwenmate/test_jiuwenmate_placeholder_models.py` → 80 passed。新增 `test_models_list_flags_placeholder_models` 断言占位条目带 `placeholder`、可用条目不携带该字段（红绿：改前无字段，断言失败）。
- 前端：`npm run test:models-group-default` → 3/3，新增 `models tab flags a placeholder model with a warning tag`（仅占位卡片带 warning Tag，文案 `Placeholder API key`）。
- 未验证范围：真实浏览器下徽章样式与深色主题；`models.get` 单条接口未追加该字段（设置页列表不消费）。

## 防错模式与资料同步

不可用分类只有一份实现（`model_client_unusable_reason`），不得在 jiuwenmate 与 config_panel 各写一套；新增 reason 值需同步前端白名单与 zh/en 文案。

## 遗留与后续

无。
