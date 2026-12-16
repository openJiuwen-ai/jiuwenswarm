---
id: B_20261214_1013_multimodal-card-action-tooltips
title: 多模态模型卡片修改和删除按钮补充悬停提示
type: B
author: weixin_44262710
author_email: waiti518@163.com
modules:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models
files:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/MultimodalModelsSettings.tsx
  - jiuwenswarm/channels/web/frontend/tests/multimodalModelDialog.test.mjs
designs: []
design_note: 仅补齐现有多模态模型卡片图标按钮缺失的原生 title 悬停提示，不涉及新契约，无独立设计。
---

# 多模态模型卡片修改和删除按钮补充悬停提示

[Issue #8106](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8106)（配对 [GitHub #15100](https://github.com/openJiuwen-ai/jiuwenswarm/issues/15100)）报告设置页「模型 → 多模态模型」中，已配置模型卡片右侧的「修改」「删除」两个纯图标按钮在鼠标悬停时没有出现“修改”“删除”提示。

## 根因

`MultimodalModelsSettings.tsx` 中渲染卡片操作按钮时，仅向 `<Button>` 传入了 `aria-label={t('common.modify')}` / `aria-label={t('common.delete')}`，遗漏了与设置页其他模型卡片（`ModelsSettings.tsx`、`JevKeySettings.tsx`、`TopicModelSettings.tsx` 等）一致的原生 `title` 属性。

## 修复

为 `MultimodalModelsSettings.tsx` 中编辑与删除按钮分别补充 `title={t('common.modify')}` 和 `title={t('common.delete')}`，复用既有中英文文案 `common.modify`（修改 / Modify）与 `common.delete`（删除 / Delete），不改动按钮样式、交互与 `data-testid`。

## 验证

- 在 `tests/multimodalModelDialog.test.mjs` 新增中英文回归用例，渲染 `MultimodalModelsSettings` 断言两个按钮的 `title` 与 `aria-label`：修复前失败（`null !== '修改'` / `null !== 'Modify'`），修复后通过。
- `npm run test:multimodal-model-dialog`：112/112 通过。
- `npm run test:multimodal-settings`：24/24 通过。
- `npm run test:i18n-locales`：8/8 通过。
- `npm run build`：TypeScript 编译与 Vite 构建通过。
- `git diff --check`：无异常。
- 未启动本机 Web 服务进行浏览器实时截图（共享宿主机限制），按钮渲染与 `title` 属性由 JSDOM 组件回归测试验证。
