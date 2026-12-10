---
id: B_20261130_1129_plugin-uninstall-confirm-busy
title: 插件卸载确认弹窗飞行中可重复提交
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket
files:
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/PluginDetailPage.tsx
  - jiuwenswarm/channels/web/frontend/scripts/test-plugin-uninstall-confirm.mjs
  - jiuwenswarm/channels/web/frontend/tests/pluginUninstallConfirm.test.mjs
designs: []
design_note: 对既有确认弹窗契约的局部补齐（busy 透传对齐 MCP 详情页同款），无跨模块契约变化，无独立设计。
---

# 插件卸载确认弹窗飞行中可重复提交

## 现象与影响

`PluginDetailPage` 的 `ConfirmDialog` 未把 `uninstalling` 状态透传给 `busy`
形参（第二批盲区检视候选 B-M7，基线 c3ee82c43 复核仍在）。卸载请求飞行中
确认按钮不禁用，慢网络下用户可再点一次确认，`handleUninstall` 重入发出
第二条并发卸载请求；后端卸载非幂等时的二次调用与晚到的第一条结果互相覆盖。
「取消」按钮与遮罩点击同样不受限（busy 同时抑制 backdrop 关闭）。同目录
`McpDetailPage.tsx` 的确认弹窗传了 `busy={busy}`（:482），插件详情页是同族漏网。

## 关联设计与当前契约

`ConfirmDialog`（ConnectorMarket 版）：`busy` 形参禁用确认/取消按钮并抑制
backdrop 点击关闭（`if (!busy && ...)`），aria-busy 透出。McpDetailPage 已按
此契约使用（其 `busy` 同为本地 `useState` 派生）。

## 根因与修复决策

`PluginDetailPage` 确认弹窗补 `busy={uninstalling}`。组件内 `uninstalling`
state 已存在（按钮文案已在用），一行透传即闭合；`busy` 同时禁用确认/取消/
背板关闭，飞行中物理上无法重入。

## 回归证据与适用范围

环境为 Windows、Node 24、前端目录 npm ci 后执行（未运行格式化或静态检查）：

```text
npm run test:plugin-uninstall-confirm  # 2 passed
npm run build                          # tsc + vite 通过
```

新增测试入口 `test:plugin-uninstall-confirm`（esbuild splitting 共享 chunk
使测试可对 store 单例 setState；`services/webClient` 桩以
`globalThis.__webRequestImpl` 编程控制延迟与失败）：

- `pluginUninstallConfirm.test.mjs` 2 用例：飞行中确认/取消按钮 disabled（红=
  基线按钮未禁用）；飞行中重复点击确认不重发、完成流程恰一次请求且弹窗关闭
  （红=基线可重入发起第二条并发请求）。
  红绿双向验证：基线代码上两用例均红，修复后绿。

异常面说明：`pluginPackageStore` 的 `uninstall`/`deletePackage` 均整体包裹
try/catch 且不 rethrow（catch 置 `busyId: null` 并写 error），`handleUninstall`
的 `await` 永不 reject，两条分支的 `setUninstalling(false)` 总会执行——`busy`
不存在卡死弹窗的异常路径。store 的这两个 action 唯一 UI 调用方即本页
`handleUninstall`，不存在“从 store 其它入口发起卸载”的场景，故 `busy` 只接
本地 `uninstalling` 与对照点 McpDetailPage（本地 state）口径一致，无需合并
store 的 `busyId`/`installingIds`（后者还含安装飞行语义，合并反而引入
“安装中禁用卸载弹窗”的耦合）。

适用范围：插件详情页卸载弹窗 busy 透传；不改变 `handleUninstall`/
`uninstall` 行为契约与后端接口。
