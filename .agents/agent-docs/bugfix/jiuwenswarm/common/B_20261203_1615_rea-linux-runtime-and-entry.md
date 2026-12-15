---
id: B_20261203_1615_rea-linux-runtime-and-entry
title: REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
designs: []
design_note: 小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server/control
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/common/rea_setup.py
  - jiuwenswarm/common/runtime_platform.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/resources/rea/node-runtime-manifest.json
  - jiuwenswarm/server/control/config_service.py
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/utils/frontendPlatform.ts
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/featureConfig.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/SettingsPage.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/SettingsPageLayout.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/registry/types.ts
  - jiuwenswarm/channels/web/frontend/tests/reaPlatformVisibility.test.mjs
  - tests/unit_tests/common/test_rea_setup.py
  - tests/unit_tests/common/test_experimental_ui_switch_config.py
---

# REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口

## 现象与影响

Linux x64/arm64 安装 REA 时复用了 Windows/macOS 的 Node 26.13.0，导致一键安装无法自动获得 REA 6.8.0 可用的运行时。对应问题：

- [#7675](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7675)
- [#7345](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7345)

Linux 上的 REA 能力尚未完成端到端验证，但侧边栏和实验功能仍展示入口，用户会进入不可承诺的功能路径。

## 关联设计与当前契约

沿用现有受管组件清单、REA 能力状态分类和实验功能开关契约。本次不调整“可用 / 需配置 / 当前不适用”的固定产品定义，只修正平台运行时选择与 Linux 入口可见性。

## 根因与修复决策

Node 清单把全局 `version`/`npm_version` 当作所有平台的运行时版本，无法表达 Linux 与 Windows/macOS 不同的兼容范围。现在允许平台条目覆盖全局值，并为 Linux x64/arm64 固定 Node 24.22.1、npm 11.19.1；Windows/macOS 仍保持原版本。

Linux 隐藏逻辑不能依赖浏览器 UA。后端配置增加只读 `runtime_os`，前端据此在 Linux 隐藏侧边栏 REA 入口、实验功能中的整个 REA 分组，并阻止 REA 页面内容渲染。平台未知时继续保留入口，避免旧后端或 Windows/macOS 被误隐藏。

未采用以下方案：

- 不把所有平台统一下降到 Node 24，避免改变已验证的 Windows/macOS 运行时。
- 不修改写死的“需配置 / 当前不适用”能力定义。
- 不通过浏览器 UA 判断 Linux，避免 Web、桌面壳和代理部署造成误判。

## 回归证据与适用范围

- `tests/unit_tests/common/test_rea_setup.py` 与 `test_experimental_ui_switch_config.py`：159 passed，3 skipped。
- `npm run test:rea-platform-visibility`：3 passed。
- `npm run build`：通过。
- `git diff --check`：通过。

验证覆盖平台清单选择、配置契约、Linux 可见性判定和前端构建；未在真实 Linux 主机执行 REA 端到端安装。Linux 功能验证完成前继续保持入口隐藏。

## 防错模式与资料同步

平台相关运行时版本应落在平台条目而不是只放全局默认值；功能入口的隐藏条件应使用宿主权威平台信息，并由导航、页面和设置共用同一判定。

## 遗留与后续

Linux REA 完成安装、MCP 与增强能力端到端验证后，再单独评审是否恢复入口。
