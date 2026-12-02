---
id: B_20261202_1118_system-plugin-version-confirm-contrast
title: 系统插件版本切换确认框在壁纸上难以辨认
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/ConfirmDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/components/common/ConfirmDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/ConfirmDialog.tsx
  - jiuwenswarm/channels/web/frontend/tests/pluginMineActions.test.mjs
designs: []
design_note: 确认框沿用主题卡片色，只调整面板底色的透明度。
---

# 系统插件版本切换确认框在壁纸上难以辨认

Windows 提报截图中，市场详情页的预览图透过版本确认框，旧版本、目标版本与后续说明挤在一段灰字中。市场确认框使用了页面卡片的背景色，主题开启半透明表面后，卡片底色的透明度会随外观设置变化。[GitCode #7249](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7249)

市场、通用和定时任务确认框使用相同的 `bg-card/100` 面板底色。宿主从主题卡片色取 RGB，并以 100% 不透明度绘制面板。原有标题、正文和按钮继续使用各自的布局，面板周围仍可透过遮罩看到主题壁纸。

## 回归证据

- 市场详情页组件测试通过版本选择器打开真实确认框，核对中英文版本顺序、面板底色和影响说明，并验证取消后没有发起安装。在 releases/0.2.10 上，市场操作 46 项、定时任务确认框焦点 8 项、智能体组卸载与插件重复卸载保护 8 项，共 62 项通过。
- 隔离 Chromium 挂载三种确认框，分别应用四款内置主题和两种语言，共 24 组。每组切换纯黑、纯白底图并采样像素，面板内颜色相同，面板外颜色随底图变化。另将主题卡片色改为蓝灰色，确认面板随主题变色。
- Windows 安装包的现场复测待进行。

![隔离 Chromium 中的版本切换确认框，面板四周可见主题预览](B_20261202_1118_system-plugin-version-confirm-contrast.png)
