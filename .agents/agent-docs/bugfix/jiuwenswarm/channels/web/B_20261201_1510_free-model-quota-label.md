---
id: B_20261201_1510_free-model-quota-label
title: 免费模型额度标签写明为剩余额度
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
  - jiuwenswarm/channels/web/frontend/tests/i18nLocales.test.mjs
designs: []
design_note: 仅修正现有免费模型卡片的额度文案歧义，不涉及新契约，无独立设计。
---

# 免费模型额度标签写明为剩余额度

[Issue #7537](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7537) 报告设置页「模型」中的免费模型卡片只显示「额度」和百分比，满额度时 `额度 100%` 被约一半用户读成「额度已用完」。

卡片百分比按 `balance / total` 计算（`FreeModelsSettings.tsx:55-56`），展示的是剩余比例；后端 `parse_quota` 也以 `balance` 表示余额。绿色进度条填充越多余额越多，但中性标签没有说明方向，导致满额度和耗尽两种状态都可能被反向理解。

修复保持数值和进度条不变，只把 `settingsPanel.freeModels.quotaLabel` 改为「剩余额度」/「Remaining quota」，进度条的无障碍名称复用同一文案。活动说明「每周一8点刷新额度」与新的剩余额度语义一致。

## 验证

- 新增文案回归断言，先在旧文案上失败（`'额度' !== '剩余额度'`），修复后通过。
- `node --test tests/i18nLocales.test.mjs tests/modelRefreshUi.test.mjs`：29 项通过。
- `npm run build`：构建成功（46.98s）。
- 在真实 Web 界面中拦截登录状态与额度接口为已登录、`balance = total`，卡片渲染为「剩余额度 100%」，截图见 `issue-7537/quota-zh-full.png`。英文界面与额度耗尽状态未再做视觉截图，由文案断言覆盖。
