---
id: B_20261217_1343_jiuwenmate-placeholder-model-hint
title: 小九模型选择器静默丢弃未生效模型连接（占位 api_key 命中黑名单无引导）
type: B
author: ZHANgPP_
author_email: zhangpu161@163.com
modules:
  - jiuwenswarm/server/jiuwenmate
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/jiuwenmate/service.py
  - jiuwenswarm/server/jiuwenmate/web_adapter.py
  - jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/jiuwenmateApi.ts
  - jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/components/ColleagueModelPicker.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/tests/unit_tests/server/runtime/test_jiuwenmate_placeholder_models.py
  - jiuwenswarm/channels/web/frontend/tests/jiuwenmateApi.test.mjs
designs: []
design_note: 目录静默过滤契约（holes 保位 + name#index 寻址）不变的局部修复，仅透出被丢弃条目。
---

# 小九模型选择器静默丢弃未生效模型连接修复记录

## 现象与影响

用户已在「设置 → 模型」配置模型连接，个人版与小九对话时模型选择器为空、选不到模型——无报错、无引导。实测复现：config.yaml 的模型连接 api_key 为模板占位值 `sk-xxxxxxxxx`（从其他环境复制配置的常见形态），命中 `PLACEHOLDER_API_KEYS`。

## 关联设计与当前契约

依赖既有契约：`ConfiguredModelProvider._catalog()` 对不可用条目置 None **保留原始索引**（`name#index` 选择寻址不漂移）；`build_model_catalog` 对 None 洞跳过；目录响应 credential-free（不含 api_key/api_base）。本次修复不改变上述契约，仅在响应上**追加**被丢弃条目的分类记录。

## 根因与修复决策

1. `ConfiguredModelProvider._configured_client` 静默过滤：占位 api_key / 字段不完整 / ModelClientConfig 校验失败的条目直接丢弃，目录响应与前端均无"为什么没有模型"的信息。修复：抽取公共函数 `is_configured_model_client`，新增 `placeholder_model_records(entries)` 按 reason_key（placeholder/incomplete/invalid）分类被丢弃条目并保留原始 index。
2. `web_adapter.configured_model_catalog` 响应追加可选字段 `placeholder_models`（纯新增，向后兼容：旧前端 flatMap 兜底空数组）。
3. 前端 `ColleagueModelPicker` 下拉底部渲染提示条「有 N 个模型连接未生效（API Key 占位值或配置不完整），请到『设置 → 模型』修改后重试」；`toModelCatalog` 严格解析（reason_key 白名单 placeholder/incomplete/invalid、alias 非空、index 数字归一，非法条目丢弃）。
4. 拒绝备选：后端直接把占位条目保留进目录——用户选择后会得到难以理解的连接错误，引导修改配置才是正确动作。

English: inactive model connections (placeholder api_key / incomplete config) are now surfaced as placeholder_models with stable reason keys instead of being silently dropped; the picker explains why configured models are missing.

## 回归证据与适用范围

本地源码部署实测：占位 key 时目录为空（修复前选择器无模型且无提示）；key 修复后 DeepSeek-V4-Flash 出现在选择器。自动化回归：后端 `test_jiuwenmate_placeholder_models.py` 6/6（分类三值、index 不漂移、invalid 分支 ModelClientConfig 校验失败、alias 回退链 alias→model_name→model#N、合法条目无记录）；前端 `test:jiuwenmate-api` 55/55（含 placeholder_models 严格解析：合法三值映射、未知 reason_key 丢弃、alias 缺失丢弃、index 非数字归一）。
未验证范围：浏览器端真实渲染截图（提示条样式随主题）。

## 防错模式与资料同步

「配置了但不可用」的条目必须以结构化原因透出（reason_key 枚举 + 前端本地化），禁止静默过滤——该契约由 `placeholder_model_records` docstring、`placeholder_models` 响应字段与上述两端测试共同维护；后续新增过滤原因时须扩展 reason_key 枚举并同步三端（后端分类 / wire 字段 / i18n 文案）。

## 遗留与后续

- reason_key 与 `assets/adapters/skill.py` 的 AssetErrorCode（BUILTIN_READ_ONLY 等）是两套并行错误体系，长期可收敛统一错误分类。
- 设置 → 模型 页面可对占位值连接增加行内警示徽章（当前仅选择器侧引导），留待后续小型 MR。
