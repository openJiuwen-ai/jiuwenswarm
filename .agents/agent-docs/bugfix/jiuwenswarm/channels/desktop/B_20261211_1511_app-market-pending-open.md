---
id: B_20261211_1511_app-market-pending-open
title: 应用市场重复打开等待原生窗口实际加载结果
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - desktop
files:
  - jiuwenswarm/channels/desktop/electron/app_market_windows.cjs
  - tests/electron/app_market_windows.test.cjs
designs: []
design_note: 局部修复桌面窗口打开结果，沿用应用市场窗口和导航所有权规约。
---

# 应用市场重复打开等待原生窗口实际加载结果

## 现象与影响

同一个运行中的应用入口尚未加载完成时，再次请求打开会提前返回 `true`。随后加载失败，调用方可能已经切到预览或退出详情页，错过原有失败提示。

## 当前契约与修复

[应用市场窗口规约](../../../../specs/jiuwenswarm/channels/desktop/app-market-browser-containers.md)要求等到应用打开后再退出详情，失败时保留原入口供用户重试。`desktop:open-market-app` 直接调用窗口控制器的 `open`。原逻辑把同一个 `loadingUrl` 当成可以直接显示的窗口，跳过了 `loadURL` 的结果。

记录正在进行的应用入口加载及其导航序号。相同入口的重复打开等待当前加载，正常完成后按最新容器状态显示；失败按原错误传给调用方。其他入口、原生链接和弹窗继续使用既有导航序号隔离。失败后可以再次打开。

## 回归证据

- Windows 10，WorkSwarm 0.2.10 自带 Electron 43.7.6。由真实 `BaseWindow`、`WebContentsView` 加载环回 HTTP 样例。样例在两次打开后断开，原模块报告「首次失败、重复成功」，候选报告两次都失败，服务器只收到一次请求。
- `node --test tests/electron/app_market_windows.test.cjs` 在未修复基线为 18 通过、2 失败，候选的两个新增场景均通过。三个相关文件合跑 55 项通过。
