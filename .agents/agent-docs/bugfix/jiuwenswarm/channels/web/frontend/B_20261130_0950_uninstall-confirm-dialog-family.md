---
id: B_20261130_0950
title: 卸载确认弹窗防重复提交与专家卸载二次确认
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel
files:
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/PluginDetailPage.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/scripts/test-confirm-dialog-family.mjs
  - jiuwenswarm/channels/web/frontend/tests/pluginUninstallConfirm.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/agentUninstallConfirm.test.mjs
designs: []
design_note: 对既有确认弹窗契约的局部补齐（busy 透传与卸载入口对齐既有确认模式），无跨模块契约变化，无独立设计。
---

# 卸载确认弹窗防重复提交与专家卸载二次确认

## 现象与影响

两处相互独立的前端缺陷（第二批盲区检视候选 B-M7、B-L3，基线 caadcb394 复核均在）：

1. **插件卸载确认弹窗漏传 busy（B-M7）**：`PluginDetailPage` 的 `ConfirmDialog`
   未把 `uninstalling` 状态透传给 `busy` 形参。卸载请求飞行中确认按钮不禁用，
   慢网络下用户可再点一次确认，`handleUninstall` 重入发出第二条并发卸载请求；
   后端卸载非幂等时的二次调用与晚到的第一条结果互相覆盖。同目录
   `McpDetailPage.tsx` 的确认弹窗传了 `busy={busy}`（:482），插件详情页是同族漏网。
2. **专家卸载无二次确认（B-L3）**：`AgentManagementPanel` 的
   `handleUninstall` 直调 `uninstallDefinition`，无任何确认。同文件内专家删除
   （`requestDeleteAgent` → ConfirmDialog）、专家团卸载（`requestUninstallGroup`
   → ConfirmDialog）都有二次确认，唯独单个专家的卸载入口裸奔——后端卸载会删除
   专家的本地安装物，误触无挽回机会。

可达性复核（基线 caadcb394）：B-L3 的卸载入口经 20b5193f9 迁移后收敛为
`DefinitionDetailPage` 详情页按钮（`source === 'local'` 走有确认的删除，非 local
的 hub/远程专家走裸奔的 `onUninstall`）；组详情页的 `onUninstall` 接的是
`requestUninstallGroup`（已有确认）；`DefinitionCard` 零挂载点属死代码。
`handleUninstall` 是唯一漏斗，在漏斗入口统一拦截即覆盖全部现存及未来调用方。

## 关联设计与当前契约

- `ConfirmDialog`（ConnectorMarket 版）：`busy` 形参禁用确认/取消按钮并抑制
  backdrop/Esc 关闭（`if (!busy && ...)`），aria-busy 透出。McpDetailPage 已按此契约使用。
- `ConfirmDialog`（common 版）：`loading` 形参同语义，按钮禁用 + 文案切 loading。
- AgentManagementPanel 的确认弹窗既有模式：`requestXxx` 落 pending state →
  ConfirmDialog `loading={busyIds.has(id)}` → `confirmXxx` 执行并清除 pending；
  onCancel 在 busy 中拒绝关闭。

## 根因与修复决策

两处均按同文件/同目录既有模式对齐，不引入新机制：

1. **B-M7**：`PluginDetailPage` 确认弹窗补 `busy={uninstalling}`。组件内
   `uninstalling` state 已存在（按钮文案已在用），一行透传即闭合；`busy` 同时
   禁用确认/取消/背板关闭，飞行中物理上无法重入。
2. **B-L3**：镜像 `requestUninstallGroup`/`confirmUninstallGroup` 模式新增
   `pendingUninstallAgent` state 与 `requestUninstallAgent`（name 取当前详情，
   兜底目录项，再兜底 id）、`confirmUninstallAgent`（`handleUninstall` 自带
   try/catch 不外抛，await 后清 pending）；`DefinitionDetailPage` 的
   `onUninstall` 改接 `requestUninstallAgent`；尾部新增 ConfirmDialog 块，
   `loading={busyIds.has(...)}` 与 onCancel busy 守卫同既有两块一致。
   i18n 补 `agentManagement.confirm.uninstallTitle/uninstallMessage` 中英四键。

拒绝的方案：把确认下沉到 `DefinitionDetailPage` 组件内——可达入口当前虽只有
详情页一处，但 `handleUninstall` 是漏斗函数，入口层拦截对全部调用方（含未来
新增）统一生效，且与同文件两个既有确认弹窗同构，diff 最小。

## 回归证据与适用范围

环境为 Windows、Node 24、前端目录 npm ci 后执行（未运行格式化或静态检查）：

```text
npm run test:confirm-dialog-family  # 4 passed（红绿双向：基线 bundle 下
                                    # busy 禁用断言与卸载计数断言转红）
npm run build                       # tsc + vite 通过
```

新增测试入口 `test:confirm-dialog-family`（esbuild splitting 共享 chunk 使
测试可对 store 单例 setState；`services/webClient` 桩以
`globalThis.__webRequestImpl` 编程控制延迟与失败）：

- `pluginUninstallConfirm.test.mjs` 2 用例：飞行中确认/取消按钮 disabled 且
  全流程恰一次请求（红=基线可重入二次请求）；完成流程恰一次请求且弹窗关闭；
- `agentUninstallConfirm.test.mjs` 2 用例：先弹确认、确认前零请求、飞行中
  loading 禁用（红=基线无弹窗直接发起卸载）；取消不发请求且弹窗关闭。

适用范围：插件详情页卸载弹窗 busy 透传、专家卸载入口确认拦截；不改变
`handleUninstall`/`uninstallDefinition` 行为契约与后端接口。
