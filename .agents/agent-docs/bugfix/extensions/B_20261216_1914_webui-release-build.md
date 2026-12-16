---
id: B_20261216_1914_webui-release-build
title: WebUI 挂载范围和首次访问判断导致 0.2.10 前端构建失败
type: B
author: xiaoyao42
author_email: xiaoyao42@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/features/webui/runtime/types.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIEntryHost.tsx
  - jiuwenswarm/channels/web/frontend/tests/webuiPageInstances.test.mjs
designs: []
design_note: 修正现有挂载类型和入口状态判断，沿用原有协议与首次访问规则。
---

# WebUI 挂载范围和首次访问判断导致 0.2.10 前端构建失败

## 影响与根因

在 `releases/0.2.10` 合入 !12566 后，桌面端构建执行 `npm run build` 时出现三处 TS2322 和一处 TS2367，无法进入 Vite 打包阶段。单独运行 Vite 会漏掉这四处错误。

- 挂载参数沿用了服务端传输目标的范围类型，无法表示页面内的草稿。挂载参数改用运行时目标的范围类型。草稿仍只在本地挂载，不向服务端发送就绪通知。
- 首次欢迎页判断使用了运行时不会产生的 `view`。改为识别宿主挂载的 `declared` 实例，避免服务端未返回回执时漏记本地欢迎页已展示。插件主动添加的 `chosen` 实例不触发该记录。

## 回归验证

在 macOS 上使用 Node.js 22.22.0 和各版本的锁文件安装依赖。执行 `ELECTRON=true npm run build`，合入前的 `cb47805710` 通过，合入后的 `402cc1b85e` 失败，修复后通过。

WebUI 运行时、页面实例和组件共 623 项测试通过。新增用例在服务端未确认时展示本地欢迎页，验证首次访问标记和再次挂载后的弹窗状态。该用例在修复前因标记缺失失败。验证范围限于前端构建和测试，未重建完整安装包。
