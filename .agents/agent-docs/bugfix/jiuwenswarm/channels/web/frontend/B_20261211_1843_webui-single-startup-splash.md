---
id: B_20261211_1843_webui-single-startup-splash
title: WebUI 开场先于工作台配置，单次启动只选一个动画
type: B
author: xiaoyao42
author_email: xiaoyao42@huawei.com
modules:
  - jiuwenswarm/channels/web
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/extensions_v2
files:
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/webui_startup.py
  - jiuwenswarm/extensions_v2/manifest_io.py
  - jiuwenswarm/extensions_v2/management/containers.py
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIAppRoot.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUISplashGate.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/splash/controller.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/splash/launch.ts
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/WebUIExtensionRoot.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/readInstalledExtensions.ts
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/webuiRegistry.ts
  - jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiDevelopIntegration.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiExtensionLifecycle.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiDevServer.test.mjs
  - tests/unit_tests/channels/web/test_app_web_splash_hint.py
  - tests/integration/test_webui_background_publication.py
designs: []
design_note: 依据明确的网页开场时序和优先级要求修复，沿用现有清单与插件宿主，无独立设计。
---

# WebUI 开场先于工作台配置，单次启动只选一个动画

## 现象与根因

清单发布晚于首个网页响应时，开场判断先于普通插件注册结束，已安装的动画收不到 `ui.ready`。外观等待时间也无法代表插件就绪。原播放队列还可能连续播放两域的多个动画。

## 处理

按 [WebUI 槽位规约](../../../../../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md) 选择本轮开场。Python Web 只提供候选提示，选定以正式发布为准。配置到达时同一注册表复用已解析的清单与激活结果。选定前的新发布只取消旧查询，保留本轮等待时限。选定后不再补播。普通插件、手动预览、主题覆盖规则和 Electron 内置启动画面保持各自的生命周期。

## 验证

在 `a0747e7c76` 工作区验证有无候选、两域竞争、同包多槽位、依赖顺序、清单迟到、发布通知、超时、刷新和重连。Chrome 使用实际前端构建、受管安装目录和测试传输，控制首次配置的完成时间，核验动画显示、工作台卡片与单次注册。未重新打包桌面应用。
