---
id: B_20261201_1617_free-model-quota-refresh-text
title: 免费模型卡片写死“每周一8点刷新”，与后端每日刷新策略不符
type: B
author: weixin_44262710
author_email: waiti518@163.com
modules:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models
  - jiuwenswarm/channels/web/frontend/src/i18n/locales
files:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/FreeModelsSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/freeModelsQuotaDescription.test.mjs
designs: []
design_note: 恢复已约定的“按额度接口 reset_period/reset_at 展示刷新节奏”契约，仅改前端展示，不调整后端额度策略。
---

# 现象与根因

免费模型卡片（设置 → 模型）的描述行固定显示“每周一8点刷新额度，包含多个模型”，
而当前活动策略是每天刷新，Windows 客户端用户首先发现该文案与实际情况不符。

`FreeModelsSettings.tsx` 直接使用了写死的 i18n 文案 `weeklyQuotaDescription`。
动态文案能力 `features/free-models/quotaReset.ts` 在 `746dfba96` 引入并在
设置页使用；`a6b9ea2e0` 重做免费模型横幅时改成了静态文案，导致
`describeQuotaReset` 从此没有调用方，文案不再随 `reset_period` / `reset_at` 变化。
额度接口本身一直返回真实周期（如 `1d`），后端策略无需修改。

# 修复决策与范围

前端改为用额度接口返回的 `reset_period`、`reset_at` 生成刷新节奏，复用已有的
`describeQuotaReset`（本地时区）。已加载额度时显示实际周期（每天 / 每周 / 每月 /
不规律间隔），额度未知或没有周期时回退到不声明节奏的通用说明，避免再次写死错误策略。
新增 `quotaResetDescription`（带周期 + “包含多个模型”）与 `quotaDescription`
（未知时回退）两条中英文案，删除误导性的 `weeklyQuotaDescription`。

本次只调整设置页展示与文案，不改变额度计算、刷新策略、登录流程或对话侧行为；
不启动服务，使用组件级 jsdom 验证。

# 行为证据

- 修复前新增组件回归用例 3 项全部失败：每日周期、每周周期、无周期三种输入下
  描述行都渲染为“每周一8点刷新额度，包含多个模型”。
- 修复后同一用例 3 项通过：`1d` 显示“每天 08:00 刷新积分，包含多个模型”；
  `7d` 显示“每周一 08:00 刷新积分，包含多个模型”；空周期回退为
  “包含多个模型，额度按实际用量扣减”，不再声明任何刷新节奏。
- `npm run test:free-model-quota-description` 4 项通过，其中英文 locale 用例覆盖
  周期句子拼接，断言不出现「. ,」双标点；`node --test tests/quotaReset.test.mjs
  tests/i18nLocales.test.mjs` 15 项通过；`npm run build`（tsc + vite）通过。
- 未启动 PR 服务，未在真实 Windows 客户端截图；展示逻辑由组件级测试覆盖。

# 资料与后续

现有设计说明见 `docs/zh/华为账号登录.md`，其中“额度接口带回 reset_period / reset_at，
设置页说明行按本地时区显示”的约定在本次修复后重新成立。
后续若调整免费模型活动横幅，仍需保持描述行由额度接口驱动，避免再次写死周期。
