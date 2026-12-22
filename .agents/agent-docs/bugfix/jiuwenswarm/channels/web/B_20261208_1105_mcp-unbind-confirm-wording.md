---
id: B_20261208_1105_mcp-unbind-confirm-wording
title: 自定义连接器解绑确认弹窗飞行中翻成卸载文案修复
type: B
author: yuhaiquan

modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/McpDetailPage.tsx
  - jiuwenswarm/channels/web/frontend/tests/mcpUnbindConfirm.test.mjs
  - jiuwenswarm/channels/web/frontend/scripts/test-mcp-unbind-confirm.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 沿用 2026-08-19 按钮矩阵既定语义（解绑=disconnect 可重连、断联态卸载=delete_custom 不可逆），仅修弹窗语义来源，无独立 D。
---

# 自定义连接器解绑确认弹窗飞行中翻成卸载文案修复

## 现象与影响

自定义连接器（source==='customize' 的 MCP）详情页点击"解绑"并确认后，解绑请求飞行中确认弹窗会从"解绑{{name}}？"整体变成"彻底删除{{name}}？"＋红色"卸载"按钮，且此时按钮全部被 busy 禁用无法点击；解绑完成后弹窗自动消失，看起来像"弹出了一个点不动的卸载提示又自己没了"。对应社区 issue openJiuwen/jiuwenswarm#7472（WorkSwarm 0.2.10 exe，报告人 guanyongfan）。

影响范围仅 customize 来源的连接器：built_in 恒不进删除模式；hub 恒为卸载语义（设计如此）；preset 无此按钮。

## 关联设计与当前契约

无独立设计。依据是 `McpDetailPage.tsx` 内 2026-08-19 按钮矩阵注释与 `mcpState.ts` 状态机契约：

- "解绑"（已连接态）走 `mcp.disconnect`（清凭证、保留定义可重连）；自定义 MCP 断联后同一按钮位切成"卸载"，走 `mcp.delete_custom` 彻底删除。
- 卡片态派生 `deriveCardState`：busy 优先，`busyMap[name]` 有值即返回 `'connecting'`；`deriveMcpAvailability` 定义 `linked = (cardState === 'connected')`。

## 根因与修复决策

根因是确认弹窗把"用户正在确认的操作"这一语义交给了实时派生状态：弹窗的 title / message / confirmLabel / onConfirm 四项全部读当下 `isDeleteMode`，而 `isDeleteMode = !isPreset && (isHub || (isCustomize && !linked))`。`handleUnbind` 一调用，store 的 `disconnect` 在任何 await 之前同步置 `busyMap[name]='disconnect'`，`cardState` 翻成 `'connecting'`，`linked` 随即为 false——请求还在飞行中、`isDeleteMode` 就已经翻转，已打开的弹窗被重渲染成删除语义，配合 `busy` 禁点形成"点不动的卸载弹窗"，`finally` 关弹窗后"自动消失"。

附带隐患：飞行中 `onConfirm` 已被实时派生换成 `handleDelete`，仅靠 `busy` 禁点才没有把解绑二次确认变成真删除。

修复决策：弹窗语义在打开那一刻定格。`confirmUnbind` 布尔态升级为 `confirmUnbindMode: 'unbind' | 'delete' | null`，按钮 `onClick` 打开弹窗时按当下 `isDeleteMode` 快照取值，弹窗四项全部读快照（`isDeleteConfirm`），不再读实时派生。断开完成后右上角按钮按实时 `isDeleteMode` 变"卸载"仍维持原设计。

考虑过并拒绝的备选：改共享派生链（如 `deriveMcpAvailability` 在 busy='disconnect' 时不翻转 `linked`）——`linked` 还被"会话使用"置灰、断联 banner、默认装备开关等多处消费，影响面大；且修的是"派生值在飞行中的中间态"，语义不如快照直接。

PR #11933 人工检视（owen_20251203，Unresolved）补充指出：快照只解决文案与动作偷换，弹窗打开期间连接态被后台改写（多窗口同开、后台刷新落盘、stdio 进程掉线）时，确认仍会在 `handleUnbind` 实时守卫（`!linked`、`cardState === 'connecting'`）处静默无操作、弹窗滞留；反向 mode='delete' 而实时已重连，继续确认会删掉已连接的连接器。采纳检视建议的"不一致即自动关窗"方向：新增 effect 在非飞行（busy 为 false）时检测快照 mode 与实时 `linked` 互斥并关窗；飞行中不介入——disconnect 自身会把 linked 翻成 false，此刻关窗等于把原 bug 换成"弹窗中途消失"；`handleUnbind` 守卫保留作纵深防御。关窗后页面立即渲染断联/重连 banner，状态变化自解释，未加额外 toast；检视给出的另一方案"禁用确认"需为 ConfirmDialog 增设禁用+提示槽位与双语 key，改动面更大，未采用。

PR #11933 二次检视（atomgit-bot，High Priority）指出首版关窗 effect 的 hub 误伤：hub 恒为卸载语义（`isDeleteMode` 与 `linked` 无关），已连接的 hub 连接器走"卸载"是设计内路径，且详情页 `uninstallPackage`（`mcp.uninstall`）是全目录唯一入口——`mode==='delete' && linked` 不限定来源会把该弹窗在打开瞬间关死，整条 hub 卸载路径失效。修正：delete 互斥关窗限定 `connector?.source === 'customize'`；判定用 `connector?.source` 而非局部变量 `isCustomize`，因其声明在 early return 之后，hooks 必须全部位于 return 之前（实测踩过 TDZ：`Cannot access 'isCustomize' before initialization`）。

## 回归证据与适用范围

- 新增回归测试 `tests/mcpUnbindConfirm.test.mjs`（脚本 `test:mcp-unbind-confirm`，esbuild 打包 McpDetailPage + connectorStore + webClient stub，node:test）：
  - 用例 1（主回归）：解绑飞行中标题保持 "Disconnect demo-echo?"、不出现 "Permanently delete"、不触发 `mcp.delete_custom`；基线（回退为实时派生）在该断言转红。
  - 用例 2：飞行中重复点确认不重入、不触发删除。
  - 用例 3：取消路径——取消关闭弹窗且不发任何请求，取消后重新打开时快照按当下连接态重新定格。
  - 用例 4（反向覆盖）：断联态"卸载"弹窗打开即删除语义、确认走 `mcp.delete_custom`、成功后 onBack——快照不破坏既有删除设计。
  - 用例 5：弹窗打开期间连接态被后台改写（PR #11933 检视意见）——快照与实时不一致时自动关窗且零请求，双向覆盖（解绑弹窗遇断开、删除弹窗遇重连）；红基线为快照修复但未关窗的 300106a2f5（弹窗滞留、确认可点无动作）。
  - 用例 6：已连接 hub 连接器卸载（PR #11933 二次检视意见）——删除语义弹窗正常打开不被关掉、确认走 `mcp.uninstall`（唯一入口）、成功后 onBack；红基线为未限定 customize 的 4011896ca4（弹窗打开即被关掉，`uninstallCalls` 恒 0）。
- 红绿对照：修复后 6/6 绿；将 `isDeleteConfirm` 临时改回跟随实时 `isDeleteMode` 后，用例 1/2 正好挂在"飞行中文案保持解绑"断言上，用例 3/4/5/6 保持绿。
- 相邻测试回归：`test:plugin-uninstall-confirm`（2/2）、`test:connector-store-uninstall-guard`（1/1）、`test:connector-store-silent-refresh`（3/3）、`test:pending-connector-flow`（4/4）、`test:cli-auth-modal`（18/18）全绿。
- 真实 UI 验证（dev_1208 工作区 + Vite dev 5173 + 本地网关，demo-echo stdio 自定义连接器）：MutationObserver 埋点记录弹窗标题变化，修复后全程仅一条记录"解绑demo-echo？"，飞行中按钮 busy 禁用、完成后弹窗关闭、右上角按设计变"卸载"；修复前同点位埋点抓到 3 次连续采样均为"彻底删除demo-echo？"且按钮禁用。
- 未验证范围：企业版预置连接器与 hub 来源连接器路径（本次改动不触及它们的行为分支，测试 3 覆盖断联态语义）。
- 既有无关失败：`test:connector-store-friendly-errors`（2 例）在不含本次改动的基线上同样失败（store 打包产物模块加载期 TypeError），与本修复无关，未处理。

## 防错模式与资料同步

可复用模式：**确认弹窗的语义必须在打开时刻快照，不读随请求飞行翻转的实时派生状态**；对称地，弹窗的 onConfirm 也随快照定格，避免飞行中确认动作被偷换。本次已落在 `McpDetailPage.tsx` 内注释（state 声明处 + 弹窗 JSX 处），同文件 2026-08-19 按钮矩阵注释保持有效。同类写法可对照 `tests/pluginUninstallConfirm.test.mjs`（B-M7，卸载确认弹窗 busy 防重入）。

## 遗留与后续

- 解绑失败时弹窗同样在 `finally` 中无条件关闭，详情页无错误态（仅列表层 toast 兜底，store `error` 消费点在 `ConnectorMarket/index.tsx`）；失败是否应保留弹窗供重试待产品确认，未在本次范围内处理。
- `test:connector-store-friendly-errors` 的模块加载期失败需单独定位（疑似该测试自身的 jsdom/stub 环境问题），与本修复无关。
