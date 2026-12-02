---
id: B_20261201_1756_startup-spinner-reduced-motion
title: 关闭 Windows 动画效果后启动加载圆圈停转
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUISplashGate.css
designs: []
design_note: 沿用现有启动流程，修复首屏交接时的加载反馈。
---

# 关闭 Windows 动画效果后启动加载圆圈停转

## 现象与原因

关闭 Windows「动画效果」后启动 WorkSwarm，首屏圆圈起初在转，WebUI 接管后却在等待期间停住。提报录像中应用随后进入主页，停转让用户以为启动卡住了。[GitHub #13729](https://github.com/openJiuwen-ai/jiuwenswarm/issues/13729) · [GitCode #7528](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7528)

Electron 加载页和 `index.html` 首屏都使用每 1.5 秒一圈的动画。WebUI 挂载后会移除 HTML 首屏，改用 `.webui-splash__spinner`。原先只有这段交接后的样式在 `prefers-reduced-motion: reduce` 时将动画设为 `none`，所以视觉上出现了停顿。

## 修复决定

宿主显示启动加载圆圈时，两种系统动画偏好都使用原有的 1.5 秒匀速旋转，让用户在首屏交接前后都能辨认出应用仍在等待。为此移除 WebUI 加载圆圈的停转规则。主题开场与壁纸媒体继续按各自的减少动态策略播放或跳过。

## 验证与待复测项

- 在隔离的 Chromium 中分别模拟 `reduce` 和 `no-preference`，读取首屏圆圈和 WebUI 圆圈的计算样式，间隔约 170 毫秒再次读取旋转矩阵。修复前，减少动态时只有 WebUI 圆圈静止。修复后，两个分支在两种设置下都观察到了两个圆圈的角度变化。[减少动态时的前后对照动图](https://raw.githubusercontent.com/LasVie/jiuwenswarm/332674c0d4c923c9a36011b70c1ac8994514ad12/startup-spinner.gif)
- `webuiComponents.test.mjs` 和 `webuiComponentsReact.test.mjs` 在两个修复提交上各通过 478 项。旋转角度由上述浏览器验证单独测量。[develop 修复](https://github.com/openJiuwen-ai/jiuwenswarm/pull/13818) · [0.2.10 修复](https://github.com/openJiuwen-ai/jiuwenswarm/pull/13819)
- Windows 安装包仍待冷启动复测。保持系统「动画效果」关闭，完全退出并重新打开应用，观察首屏交接时圆圈是否持续旋转，记录从窗口出现到主页可操作的耗时。
