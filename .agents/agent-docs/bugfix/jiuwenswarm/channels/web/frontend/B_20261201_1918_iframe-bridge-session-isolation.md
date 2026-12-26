---
id: B_20261201_1918_iframe-bridge-session-isolation
title: 插件桥接来源校验及轨迹选择会话隔离修复
type: B
author: wangcan103
author_email: wangcan103@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/features/trajectory/TrajectoryAnalysisPage.tsx
  - jiuwenswarm/channels/web/frontend/src/features/trajectory/usePluginTrajectorySelection.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/iframeMessageBridge.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIInstanceView.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiIframe/Iframe.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiIframe/WebUIIframe.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/renderer/types.ts
  - jiuwenswarm/channels/web/frontend/tests/fixtures/webuiComponents.ts
  - jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs
designs: []
design_note: 根据用户确认的四条检视意见修复现有宿主集成，无独立设计文档。
---

# 插件桥接来源校验及轨迹选择会话隔离修复

## 现象与根因

基于 `ed0bbbc7d` 的宿主集成有四处缺口：包身份在通用 Iframe 和 App 重复硬编码；只检查 WindowProxy 且以 `*` 回包，导航后可能向第三方文档传递范围；旧选择请求未随会话清除；诊断入口关闭时请求既不能打开选区也得不到取消回包。

## 决策与当前契约

包及消息常量收敛，实例视图向通用适配器传入可信能力。请求状态移至 `usePluginTrajectorySelection`，集中处理取消、会话切换、重复和过期回调，轨迹页另有进入及确认守卫。当前契约见 [S_01_iframe-message-bridge](../../../../../specs/jiuwenswarm/channels/web/frontend/webui/S_01_iframe-message-bridge.md)。

已知源采用固定 `targetOrigin` 加双向 origin 校验。不透明源不能从 URL 推出可用的 targetOrigin，因此没有采用“所有 src 都用 URL.origin”的建议，也没有放宽 sandbox。改为认证请求携带专属 MessagePort，回复绑定原文档，导航时关闭端口。

独立插件源码 `D:/tmp/jiuwenswarm/packages/trajectory-swarmskill/web/assets/app.js` 同步增加令牌与端口发送、接收取消/结果和清理；该包未加入本次宿主提交。旧插件在保留真实源模式继续兼容，在不透明源模式需要同步更新，不能静默回退到不安全的 `*` 回复。

## 验证

候选：`D:/git上传/jiuwenswarm` 的本次差异，Windows、Node 24、锁定的前端依赖；通过 `npm ci --ignore-scripts --no-audit --no-fund` 安装。没有运行产品 build 或格式化/静态检查。

- `npm run test:webui-components`：484 项通过，包括新的真实组件/事件桥测试；现有套件有 React SSR 与 act 提示，命令退出 0。
- `npm run test:trajectory-diagnosis`：119 项通过。
- 独立插件页面 `node --test packages/trajectory-swarmskill/tests/panel.test.mjs`：9 项通过，含转移端口、令牌和私有回复取消。
- 无头 Chrome 通过本地 HTTP fixture 加载实际插件页面及候选桥接模块，分别使用不透明源和 `allow-same-origin` sandbox：选择请求被接受并收到取消回复；重新请求后导航到另一端口的第三方页面，第三方伪造请求未进入业务事件，宿主后续回包未被第三方消息监听器捕获。首次用 CDP 查询隔离帧执行上下文的测试设施超时；改为页面自动点击及服务端观察后，两种模式均通过，前次设施超时不作为业务验证结果。

## 遗留与同步

`develop` 基线 `82cacd016` 同步了 `releases/0.2.10` 的修复提交 `2659de016`，代码应用无冲突，并按本分支源文档重新生成索引。在 `develop` 候选上重新运行 `npm run test:webui-components`（484 项）与 `npm run test:trajectory-diagnosis`（119 项），均通过；未重复执行浏览器验证，未运行产品 build。

这次验证不包含实际模型生成和 Skill 安装。配套插件没有打包或安装到用户目录；使用不透明源部署时须更新通信脚本。README 中英文说明与当前规约同步，提交仅包含目标仓库的宿主代码、测试和修复资料。
