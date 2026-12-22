---
id: S_01_iframe-message-bridge
title: 插件 Iframe 消息桥与轨迹选区归属规约
type: S
author: wangcan103
author_email: wangcan103@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/features/webui/iframeMessageBridge.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIInstanceView.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiIframe/Iframe.tsx
  - jiuwenswarm/channels/web/frontend/src/features/trajectory/usePluginTrajectorySelection.ts
  - jiuwenswarm/channels/web/frontend/src/features/trajectory/TrajectoryAnalysisPage.tsx
---

# 插件 Iframe 消息桥与轨迹选区归属规约

最近修订：2026-12-01。范围：宿主 Iframe 消息传输及 SwarmSkill 轨迹选择请求。生成和安装属于独立插件，未纳入此规约。

## 桥接能力与消息身份

1. **I-1**：包 ID、协议 source 和消息类型常量由 `iframeMessageBridge.ts` 维护。宿主实例视图通过 `allowsIframeMessageBridge` 授予可信 `context.messageBridge`；当前仅允许 SwarmSkill 包在 `conversation.panel.right` 使用。插件节点 schema 不能自行授予该权限，通用 Iframe 不判断业务包名。
2. **I-2**：每个启用的 Iframe 验证消息来源窗口。保留真实源的 HTTP(S) 文档同时验证与初始页面相同的 `event.origin`，宿主回复以该固定源为 `targetOrigin`，不得使用通配符。
3. **I-3**：不保留真实源的 sandbox 文档发出 `origin: "null"`。请求必须携带与原始插件页面 URL 中 `token` 一致的 `bridge_token`、非空 `request_id` 和一个转移的回复 `MessagePort`。令牌不转发给业务事件消费者；宿主仅通过请求端口回复一次并关闭端口，文档加载/导航、卸载时关闭残余端口。

不透明源的旧插件请求缺少令牌或端口时拒绝桥接；无令牌的 srcDoc 不提供此能力，不能将 `"null"` 单独作为身份依据。插件页必须升级配套通信脚本。保留真实源的旧窗口消息协议继续支持。既有 sandbox 权限保持原值，不为兼容消息桥增加 `allow-same-origin`。

## 轨迹选择的会话归属

4. **I-4**：选择请求仅接受指定包、当前会话和指定消息类型，且诊断入口必须可用。入口不可用时立即返回同 request ID 的 `selection_result`，其中 `cancelled: true`、`ranges: []`，不创建待处理状态。
5. **I-5**：同时最多持有一个当前会话的请求；新请求替代旧请求前取消旧请求。切换会话、入口关闭或宿主卸载时取消待处理请求。取消回包使用原请求的会话，不将新会话轨迹送回旧请求。
6. **I-6**：轨迹页进入插件选择和确认时都验证请求的会话及包归属。宿主完成回调再次核对当前会话和入口可用性；重复或过期回调不投递范围。普通诊断分支不受插件请求驱动。

取消回包只在对应 Iframe/请求端口仍存活时可达；若页面已导航或卸载，关闭旧端口优先于向当前未知文档投递结果。传输不提供跨导航恢复或持久化请求保证。

## 验证入口

`tests/webuiComponentsReact.test.mjs` 包含来源校验、能力隔离、端口回复、导航清理、入口不可用和跨会话过期回调测试。普通轨迹选择回归为 `npm run test:trajectory-diagnosis`。验证记录：[B_20261201_1918_iframe-bridge-session-isolation](../../../../../../bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1918_iframe-bridge-session-isolation.md)。
