---
id: B_20261202_1458_plugin-settings-menu-cache
title: 返回设置时插件菜单延迟出现
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/registry/pluginSettingsCatalog.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/registry/usePluginSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/services/extensionsV2Api.ts
  - jiuwenswarm/channels/web/frontend/tests/fixtures/webuiComponents.ts
  - jiuwenswarm/channels/web/frontend/tests/pluginSettingsCatalogCache.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/pluginSettingsPage.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 沿用 S_18 设置目录契约，调整宿主前端持有目录的生命周期。
---

# 返回设置时插件菜单延迟出现

从任务页切回设置页，内置菜单立即出现，「主题壁纸」等插件入口要等 `webui.settings.catalog` 再次返回。设置页卸载时丢失了上一次成功取得的目录。[GitHub #13248](https://github.com/openJiuwen-ai/jiuwenswarm/issues/13248) · [GitCode #7257](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7257)

宿主在 WebUI 连接就绪后预取目录，在当前页面的 WebUI 运行时中保存快照。返回设置时先显示已有入口，随后刷新。目录只含公开的菜单、分类与配置项声明。插件设置值仍由插件处理。相同 revision 复用当前目录，合法的空目录会移除旧入口。连接被拒绝访问时清空快照；临时服务故障按原有策略重试，在等待重试时重新打开设置或聚焦窗口会立即重试。

## 回归证据

通过真实设置页组件验证菜单在返回页的首次渲染中存在，以及重连、启停、过期响应、可恢复故障和访问被拒后的显示行为。下图来自隔离 Chromium 测试。设置页重新挂载后，测试台暂缓第二次目录响应，此时侧栏已经显示「主题壁纸」。随后返回空目录，入口随即消失。桌面安装版仍待复测。

![设置页重新打开时，后台目录请求尚未返回，侧栏已显示主题壁纸](B_20261202_1458_plugin-settings-menu-cache.png)
