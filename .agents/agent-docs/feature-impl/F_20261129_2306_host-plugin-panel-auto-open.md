---
id: F_20261129_2306_host-plugin-panel-auto-open
title: 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起
type: F
author: kusanagima
author_email: kusanagima@foxmail.com
modules:
  - jiuwenswarm/extensions_v2/webui
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/extensions_v2/webui/models.py
  - jiuwenswarm/extensions_v2/webui/schema.py
  - jiuwenswarm/extensions_v2/webui/registry.py
  - jiuwenswarm/extensions_v2/webui/runtime.py
  - jiuwenswarm/extensions_v2/webui/core_handlers/render_core.py
  - jiuwenswarm/channels/web/frontend/src/features/webui/contracts/wire.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/contracts/normalized.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/protocol/process.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/runtime/types.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/runtime/createWebUIRuntime.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/client/hostPanelSignals.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/client/panelNavigation.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/client/index.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/useWebUIPanels.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/useWebUIPluginPanelTabs.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/index.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/features/groupChat/GroupChatWorkspace.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/pluginPanelTabs.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/pluginPanelTabsStore.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/transport/webClientTransport.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_03_plugin-panel-launcher.md
  - jiuwenswarm/channels/web/frontend/src/components/ToolPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/ExpandedPanelTabs.tsx
  - jiuwenswarm/channels/web/frontend/src/features/singleAgentPanelState.ts
  - jiuwenswarm/channels/web/frontend/src/features/teamPanelState.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useResponsive.ts
  - jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md
  - tests/unit_tests/extensions_v2/webui/test_open_when.py
  - jiuwenswarm/channels/web/frontend/tests/webuiProtocol.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiRuntime.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiPluginPanels.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/panelPagesReact.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiTransport.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/fixtures/webuiComponents.ts
designs: []
design_note: 对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。
path_time: '23:06'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261129_2306_host-plugin-panel-auto-open.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: host-plugin-panel-auto-open
path_date: '2026-11-29'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261129_2306_host-plugin-panel-auto-open.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 67f418579136051aa4e39c0afecf82ffed0a2f02
  migration_sha256: 0daf856b335131343901ee51c575ec4a223e940f52c60021abf3ea45e1ecdd7f
- migration_source: .agents/agent-docs/features/F_20261129_2306_host-plugin-panel-auto-open.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 67f418579136051aa4e39c0afecf82ffed0a2f02
  migration_sha256: 0daf856b335131343901ee51c575ec4a223e940f52c60021abf3ea45e1ecdd7f
migration_source: .agents/agent-docs/features/F_20261129_2306_host-plugin-panel-auto-open.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 67f418579136051aa4e39c0afecf82ffed0a2f02
migration_sha256: 0daf856b335131343901ee51c575ec4a223e940f52c60021abf3ea45e1ecdd7f
---

# 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起实施与决策归档

## 关联依据

- 设计：无独立 `D` 文档（在既有右侧面板发现与导航架构上直接演进）。
- spec / 模块特性依据：[S_17 WebUI 组件 Props 权威规约 §2.5](../../../jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md#25-右侧面板的阶段唤起条件)、[F_03 右侧工作区插件页签与空白页](../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_03_plugin-panel-launcher.md)、[F_06 渲染服务](../../../jiuwenswarm/extensions_v2/docs/features/F_06_render-service.md)、[F_08 前端渲染](../../../jiuwenswarm/extensions_v2/docs/features/F_08_frontend-render.md)。
- 日期：2026-11-29。
- 实际实施范围：打通前端宿主主动打开 `conversation.panel.right` 插件页签的公共入口（`requestHostPanelOpen`、`useWebUIPanels().openPanel`），支持 `UiRenderInput` / `RenderFrame` 信封级 `open_when` 阶段声明、前端实时 WebSocket 信号采集、单会话自动唤起去重、多插件 FIFO 队列及 `tool.done` / `file` 定向单包刷新。

## 决策归属与关系

续写 [F_03](../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_03_plugin-panel-launcher.md) 与 [F_08](../../../jiuwenswarm/extensions_v2/docs/features/F_08_frontend-render.md)：
- 原“初次 `ui.ready` 发现仅收集目录、不自动挂出页签”及“同包 `Button.openPanel` 显式打开”结论继续有效；
- 新增宿主级可编程打开接口与 `open_when` 实时阶段信号匹配能力，解除右侧插件只能由用户点击 `+` 或同包按钮触发的限制。

## 上下文与跨边界影响

- **产生方与载体**：后端 `agentserver` 域插件在 `UiRenderInput(..., open_when=...)` 中声明静态阶段规则（1～16 项），经 `RenderFrame` 随既有 `webui.render` 下行，不新增下行事件类型，也不修改聊天/工具/文件等业务事件载荷。
- **状态权威与快照**：后端 `ActiveRenderRegistry` 在 `RenderInstance` 中保存去空白后的不可变 `open_when` 元组，投递失败时回滚，状态依赖自动重绘（`_StateRenderSource`）时原样保留。
- **实时信号源**：前端仅在 `useWebSocket.ts` 实时事件入口（位于 Team 模式隐藏队友提前 `return` 分支之前）采集 `tool.call:<pattern>`、`tool.done:<pattern>`、`file`、`subagent:<pattern>`、`mode:<mode>`，HTTP 历史消息加载不进入信号池。
- **消费与终态**：`useWebUIPanels` 按会话匹配可见面板的 `open_when`，每个 `(sessionId, panelId)` 同一会话最多自动唤起一次；已打开（或刚唤起）页签命中 `tool.done` / `file` 时调用 `runtime.refreshPackage` 定向重发 `ui.ready`。

## 实际实现与开发决策

1. **采用信封级静态 `open_when` + 前端实时流匹配，而非修改全局业务事件或仅靠后端自推打开帧**：
   - 后端 `ExtensionEventBus` 未向 V2 UI 扩展广播细粒度 `chat.tool_call` / `chat.tool_result` / `chat.file`，而前端已实时接收完整对话流；由插件静态声明 token、前端宿主统一筛选唤起，既避免污染全局事件协议，也免去插件自行监听事件流的负担。
2. **信号采集点放在 `useWebSocket.ts` 的 Team 隐藏成员 `return` 之前，而非订阅 `chatStore.toolExecutions`**：
   - Team 模式下隐藏队友工具事件与文件事件不会写入 `chatStore.toolExecutions`，且历史恢复会异步写入 Store；在 WebSocket 实时入口采集同时解决了 Team 覆盖与历史会话不误弹两个问题。
3. **会话级有界信号池解决 `new` → 真实 `sessionId` 首轮竞态**：
   - 新建会话首轮工具事件可能早于 `ui.ready` 首帧到达，信号按真实 `sessionId` 保留并带单调 `seq`，待插件发现完成后自动补匹配；同时对 `visible_when` 偏好隐藏面板推进已处理 `seq`，避免重开偏好时因旧信号追溯弹出。
4. **`panelNavigation` 按会话隔离的 64 会话 LRU 状态与延迟提交 `autoOpened`**：
   - 每个会话独立维护去重 FIFO 请求队列、`autoOpened`、`disabledCutoffSeq`、`hiddenCutoffSeq` 与 `refreshedSeq`，统一受 64 会话 LRU 上限约束，并在 `session.deleted` 时通过 `resetHostPanelSignals` 与 `clearPanelNavigationSession` 同步清理信号池和活跃运行时的导航态；
   - `autoOpened` 仅在 `useWebUIPluginPanelTabs` 实际挂入并激活页签（`consume(id, true)`）后提交，`App.tsx` 不再消费非当前会话的请求，`GroupChatWorkspace` 在接入页签消费者前显式设置 `autoOpenEnabled: false`；`autoOpenEnabled: false`（含 `auto_harness`）期间到达的信号推进 `disabledCutoffSeq`，切回启用模式后不追溯旧信号。

## 与设计的偏差

无。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-11-29 后端 WebUI 全量单测 | 工作区候选（基于 `0348f6b3b`），Python 3.11.15 / pytest 9.2.0 | `PYTHONPATH=.:$PYTHONPATH .venv/bin/pytest tests/unit_tests/extensions_v2/webui/ -q --no-cov` | 647 passed，1 skipped（共 648 项，含新增 `test_open_when.py` 22 项） | 无 |
| 2026-11-29 前端协议 / 运行时 / 页签 / 契约 / 渲染测试 | Node + JSDOM | `npm --prefix jiuwenswarm/channels/web/frontend run test:webui-protocol`（15）、`test:webui-runtime`（29）、`test:webui-plugin-panels`（29）、`test:panel-pages`（15）、`test:webui-contracts`（179）、`test:webui-events`（93）、`test:webui-renderer`（19）、`test:webui-transport`（9）、`test:plugin-settings`（17） | 全部通过 | `test:webui-client` 因沙箱禁止本地回环端口连接未在沙箱内跑通网络用例 |
| 2026-11-29 前端组件与宿主自动唤起集成测试 | Node + JSDOM | `npm --prefix jiuwenswarm/channels/web/frontend run test:webui-components` | 通过（476 passed，覆盖跨包 `openPanel`、FIFO 多插件入队、`tool.done` 自动唤起与 `refreshPackage`、手动关闭后防重弹、`s2` 首轮先发信号补匹配、`visible_when` 隐藏抑制、入队后切会话往返保留、双宿主共存隔离、取消请求不误记及 64 会话 LRU 淘汰） | 尚未在真实浏览器联调外部插件包 |
| 2026-11-29 前端 TypeScript 编译校验 | TypeScript (`tsc`) | `npm --prefix jiuwenswarm/channels/web/frontend run build` 中 `tsc` 阶段 | `tsc` 零错误通过 | `vite build` 阶段因沙箱拦截读取仓库外 `/Users/motoko/package.json` 需非沙箱环境或本地终端复核 |
| 2026-11-30 检视提供的候选验证记录 | 工作区候选 | `test:webui-plugin-panels`、`test:panel-pages`、`test:webui-components`、`test:app-mount`、`test:app-market` | 分别 31、16、478、1、99 项通过 | 后续修复后需重验受影响范围 |
| 2026-11-30 会话提升修复 | Windows / Node + JSDOM | `npm run test:webui-plugin-panels`、`npm run test:app-mount` | 32、1 项通过 | 未覆盖真实 App 首条消息的完整创建流程 |

### 可见行为、副作用与证据有效范围

- 已通过真实 `ExtensionManager` 安装包测试验证 `open_when` 在下行载荷序列化、投递失败回滚及 `JsonState` 自动重绘中的保持行为；
- 已通过 JSDOM + React 真实 `WebUIProvider` / `useWebUIPanels` / `useWebUIPluginPanelTabs` 组件树验证宿主编程式打开、阶段自动唤起、手动关闭去重与单包 `ui.ready` 刷新请求构造；
- 若后续 Gateway 独立仓库中的 `gateway` 域插件也需在 `conversation.panel.right` 声明 `open_when`，需同步 Gateway 仓 `webui/models.py` 与 `schema.py`。

## 验证结论

- 已证明范围：本仓 `agentserver` 域插件 `open_when` 协议校验与状态刷新保留、前端宿主可编程打开与实时阶段信号自动唤起、多请求队列、同会话去重及单包刷新。
- 未覆盖或未通过的承诺：真实浏览器跨进程实包联调与沙箱外完整 `vite build` 产物打包待执行。
- 可支持的交付判断：核心代码与前后端单元/组件回归全部通过，可交付检视与本地实机联调。

### 覆盖与资料同步

- 已同步更新：`S_17_webui-component-props.md`、`F_03_plugin-panel-launcher.md`、`F_06_render-service.md`、`F_08_frontend-render.md` 及 `.agents/agent-docs/` 索引。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| `package.domain: "gateway"` 插件的 `open_when` 校验同步 | 跨仓范围外（Gateway 位于独立仓库） | 本仓 `agentserver` 会话级右侧面板插件不受影响；`gateway` 域插件若传 `open_when` 需 Gateway 仓同步规则 | 在 Gateway 仓同步 `open_when` 字段与 `validate_request` 校验并补充双域契约用例 |
