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
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/CliAuthModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/ConnectTokenModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/UploadFileCreateModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/CronTaskDrawer.tsx
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/tests/pluginMineActions.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/themedPanels.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/fixtures/themedPanels.html
  - jiuwenswarm/channels/web/frontend/tests/fixtures/themedPanels.tsx
designs: []
design_note: 确认框沿用主题卡片色，只调整面板底色的透明度。
---

# 系统插件版本切换确认框在壁纸上难以辨认

Windows 提报截图中，市场详情页的预览图透过版本确认框，旧版本、目标版本与后续说明挤在一段灰字中。市场确认框使用了页面卡片的背景色，主题开启半透明表面后，卡片底色的透明度会随外观设置变化。[GitCode #7249](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7249)

市场、通用和定时任务确认框使用相同的 `bg-card/100` 面板底色。宿主从主题卡片色取 RGB，并以 100% 不透明度绘制面板。原有标题、正文和按钮继续使用各自的布局，面板周围仍可透过遮罩看到主题壁纸。

连接器的 CLI 认证、令牌、文件上传弹窗，以及定时任务抽屉，也使用这一面板底色。弹窗内的表单控件仍使用各自的主题样式。

2026-12-23 起，这七个面板改用 `bg-popover`，仍以 100% 不透明度绘制，颜色与其他弹出层一致，见 [B_20261223_1725](frontend/B_20261223_1725_popup-surface-slot.md)。

## 回归证据

- 市场详情页组件测试通过版本选择器打开真实确认框，核对中英文版本顺序和影响说明，并验证取消后没有发起安装。
- 在前端目录执行 `npm run test:themed-overlay-panels`。测试使用 Vite 生产构建和 Playwright Chromium，可通过 `WEBUI_PLAYWRIGHT_MODULE` 与 `WEBUI_CHROME_PATH` 指定已有的 Playwright 模块和浏览器。测试将主题卡片设为半透明蓝灰色，交替使用黑白底图，对比七种浮层内外的实际像素，并检查面板取到的主题 RGB。修复前四个浮层都出现透底，修复后七项均通过。
- 隔离 Chromium 挂载三种确认框，分别应用四款内置主题和两种语言，共 24 组。每组切换纯黑、纯白底图并采样像素，面板内颜色相同，面板外颜色随底图变化。另将主题卡片色改为蓝灰色，确认面板随主题变色。
- Windows 安装包的现场复测待进行。

![隔离 Chromium 中的版本切换确认框，面板四周可见主题预览](B_20261202_1118_system-plugin-version-confirm-contrast.png)
