---
id: B_20261130_1619_application-menu-refresh-ready-race
title: application.menu 刷新后首次 ready 竞态导致入口消失
type: B
author: kusanagima
author_email: kusanagima@foxmail.com
modules:
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/extensions_v2/webui
files:
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIAppRoot.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUINavigation.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SessionSidebar/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiComponents.test.mjs
  - jiuwenswarm/extensions_v2/docs/features/F_08_frontend-render.md
designs: []
design_note: 基于现有 application 槽位和 ui.ready 重连契约的启动时序修复，无独立设计文档。
---

# application.menu 刷新后首次 ready 竞态导致入口消失修复记录

## 现象与影响

页面刷新后，`application.menu` 中的插件入口偶发或持续消失；`application.sidebar.footer` 通常仍能恢复。刷新过程中短暂消失属于正常行为：WebUI 实例和前端运行时都只存在于页面内存，刷新后必须重新上报 `ui.ready` 并等待 `webui.render`。但刷新后一直不恢复时，左侧应用菜单将缺失，直到再次安装/热更新扩展或发生一次可用的重连。

## 关联设计与当前契约

- `application.menu` 是 application 范围槽位，切换会话不卸载；刷新/重连时按 [F_08 第 4.3、4.5 节](../../../../../jiuwenswarm/extensions_v2/docs/features/F_08_frontend-render.md)重新上报 `ui.ready`。
- 既有 `application.menu` 会话切换闪烁修复见 [B_20261126_2208_application-menu-slot-flicker](B_20261126_2208_application-menu-slot-flicker.md)。
- `application.sidebar.footer` 已通过 `webUIReady` 门控等待初始数据和 WebSocket 连接；菜单宿主此前没有同等门控。

## 根因与修复决策

1. **运行时启动晚于子槽位 passive effect**：`WebUIAppRoot` 在父组件 `useEffect` 中调用 `app.start()`，而 `WebUIHost` 在子组件 `useEffect` 中立即 `notifyReady()`。React 子 effect 先执行，菜单可能在 transport 订阅完成前发出 ready；如果后端响应较快，首个 `webui.render` 帧会被丢弃。
2. **菜单没有等待连接/初始数据门控**：`SessionSidebar` 只为 footer 创建 `footerMountOptions`，`application.menu` 的 `WebUINavigationHost` 直接 ready。首次 ready 被拒绝时前端没有自动重试，菜单会保持缺失。
3. **修复决策**：
   - `WebUIAppRoot` 使用 `useLayoutEffect` 启动运行时，确保 transport 订阅先于子槽位的 passive ready effect；
   - `WebUINavigationHost` 透传 `mountOptions`，`SessionSidebar` 的 menu 与 footer 共用 `applicationMountOptions`，按 `webUIReady` 等待初始数据和连接；
   - 保留正常的刷新短暂空窗，不新增第二套 ready 重试机制。

## 回归证据与适用范围

2026-11-30，Windows 工作区，前端目录执行：

- `npm run test:webui-components`：**474 passed**。
  - `application.menu` 用例覆盖 `notifyReady: false` 时不发 ready、切换为 `true` 后发送 ready，并验证跨会话保持挂载。
  - 新增源码约束用例，防止 `WebUIAppRoot` 将 `app.start()` 改回 `useEffect`。

未执行真实浏览器刷新、断网重连，以及 `WebClient + Gateway + AgentServer` 跨进程联调；`task.function` 使用同一启动顺序修复，但没有单独的 `webUIReady` 门控用例。

## 防错模式与资料同步

- application 槽位的宿主在初始数据/连接就绪前不应上报 `ui.ready`；菜单与 footer 共用同一门控。
- WebUI 运行时的 transport 订阅必须先于所有槽位宿主的 ready effect；启动顺序属于契约，不应依赖网络延迟。
- 已同步 `F_08_frontend-render.md` 的验证记录。

## 遗留与后续

- 检视修正：首次 `config.get` 明确失败时，在连接可用后允许菜单和 footer 初始化，避免配置错误永久阻塞插件入口；配置仍在加载或连接断开时继续等待。Windows 工作区 `npm run test:webui-components` 473 项通过，菜单用例覆盖配置失败后的 ready、断线与重连；未验证真实浏览器及跨进程服务。
- 真实浏览器中的刷新/重连恢复仍需验证；若仍出现持续缺失，应进一步为 `ui.ready` 增加针对 `NO_CONTRIBUTION`/`no_handler` 的有界重试。
- `ConversationSidebar` 的 `task.function` 尚未单独接入 `webUIReady` 门控，当前依赖启动顺序修复覆盖；后续可按同一模式补齐。
