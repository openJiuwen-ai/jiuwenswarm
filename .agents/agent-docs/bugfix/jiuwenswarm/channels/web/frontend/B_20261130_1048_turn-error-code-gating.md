---
id: B_20261130_1048_turn-error-code-gating
title: 统一失败轮次标记的错误码口径并补齐 unary 拒绝
type: B
author: xtercel
author_email: sjg1118@126.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/features/free-models/chatError.ts
  - jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/tests/chatError.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/historyRestorePagination.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webSocketStreamBoundary.test.mjs
designs: []
design_note: 复用 !11137 已落地的 Message.turnError 与 sidebarModel.getSessionErrorMessage，只补齐未覆盖的失败来源与错误码口径。
---

# 统一失败轮次标记的错误码口径并补齐 unary 拒绝

`!11137` 已用 `Message.turnError` + `sidebarModel.getSessionErrorMessage()` 让刷新后的侧栏能从历史重建失败标记，但失败标记的写入点仍有两处缺口。

## 现象

- **#6919**：模型调用在首帧前就失败时，`chat.send` 以 unary `ok=false` 被拒绝。前端只追加一条错误气泡，不设置 `executionError` / `sessionError`，会话列表没有红叹号。
- 用户主动取消、请求超时、连接断开、登录预检等 `chat.error` 会照常点亮红叹号；刷新后历史恢复又给同一条气泡打上 `turnError`，红叹号一直挂着。

## 根因

失败标记只有两个写入点：实时 `chat.error` 处理器与历史恢复解析。前者不区分错误码，后者只过滤自动化消息；而 `sendMessage` 的两处 catch 完全没有写会话级状态。

## 修复

- `features/free-models/chatError.ts` 新增 `isTurnFailureCode()`，集中排除 `REQUEST_ABORTED` / `REQUEST_CANCELLED` / `REQUEST_TIMEOUT` / `AGENT_SERVER_TIMEOUT` / `WS_*` / `LOGIN_REQUIRED`；缺 code 的记录按真实失败处理。
- `hooks/useWebSocket.ts`：两处 `chat.send` catch 在通过判定后写 `setExecutionError` / `setSessionError`，并给气泡带上 `turnError`；`chat.error` 处理器用同一判定门控会话级标记与 `turnError`，错误气泡与 `onError` 仍然无条件。
- `features/historyRestore.ts`：恢复 `chat.error` 时用同一判定决定是否打 `turnError`，保证刷新前后口径一致。

## 验证

- `npm run test:chat-error` 13/13（新增错误码边界用例）。
- `npm run test:history-restore-pagination` 10/10（新增恢复出的取消轮次不驱动侧栏）。
- `node --experimental-detect-module --test tests/webSocketStreamBoundary.test.mjs` 18/18（新增 unary 拒绝、取消、`chat.error` 三组用例）。
- `npx tsc --noEmit` 通过；`npm run build` 通过。
- `test:sidebar-model` 13/13，需 `--experimental-detect-module`（Node 20 对 `node_modules/.cache` 下 `.js` 的模块类型判定限制，与本改动无关）。

## 遗留

失败不落历史的场景（worker 被杀、unary 拒绝）刷新后仍无法恢复：`turnError` 只存在于内存气泡。要覆盖这类失败需要后端持久化轮次结果或前端本地缓存，另行评估。
