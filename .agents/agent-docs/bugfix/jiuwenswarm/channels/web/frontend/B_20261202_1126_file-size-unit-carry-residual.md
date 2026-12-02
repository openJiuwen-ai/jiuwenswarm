---
id: B_20261202_1126_file-size-unit-carry-residual
title: 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB
type: B
author: CharlesWang2030
author_email: 93426525@qq.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel
  - jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane
  - jiuwenswarm/channels/web/frontend/src/components/UpdatePanel
  - jiuwenswarm/channels/web/frontend/src/components
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel
  - jiuwenswarm/channels/web/frontend/src/features/designer/components
  - jiuwenswarm/channels/web/frontend/src/features/workspace
files:
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane/DownloadPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/components/UpdatePanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ExternalCliInstallProgress.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerAssetsPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/features/workspace/workspaceApi.ts
  - jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/updatePanel.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/workspaceStore.test.mjs
designs: []
design_note: 前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。
---

# 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB

## 现象与影响

上游 78c52b9fe 修复了 4 处文件大小格式化的单位进位问题，但仓内还有 7 处独立演化的同名函数未覆盖。字节数落在单位边界附近时显示不可能出现的读数：

- `1048575`（1 MiB - 1）显示为 `1024.0 KB` / `1024 KB`，应为 `1.0 MB`；
- `1073741823`（1 GiB - 1）显示为 `1024.0 MB` / `1024 MB`，应为 `1.0 GB`。

影响面包括应用市场安装/更新确认弹窗与详情行、桌面浏览器下载面板、产品更新进度、外部 CLI 安装进度、designer 素材面板、审批配额与工作区用量、聊天附件卡。下载/更新类进度条会动态穿过边界值，用户先看到 `1024 MB`，下一次刷新才跳成 `1.0 GB`。

## 根因

7 处实现都用「先除后判」：`while (value >= 1024) value /= 1024`。进位判定使用未取整的真值，`1048575 / 1024 = 1023.999` 未达 1024 不进位；显示时 `toFixed` 四舍五入成 1024，于是输出 `1024.0 KB`。阈值阶梯类实现（DesignerAssetsPanel、InputArea）同样在 `size < 1024 * 1024` 分支内直接输出 `1024.0 KB`。

78c52b9fe 的修法是「按取整后的数值判断进位」，但该写法只落到了 4 个文件，其余 7 处副本未同步。

## 修复决策

- 对齐 78c52b9fe 的写法，逐处改为按显示取整后的数值判断进位；
- 保留各处既有单位表与小数位数策略（0/1/2 位小数、`>=100` 取整等），只改进位判定；
- 循环类实现把位数策略提取为局部函数，在判定与渲染之间复用，避免判定与显示口径分叉；
- DesignerAssetsPanel 与 ChatPanel/InputArea 原实现到 MB 封顶，补 GB 档，边界值 `1073741823` 才能显示为 `1.0 GB`；
- 阈值阶梯类实现统一用 `Number(x.toFixed(1)) < 1024` 判定是否留在当前单位，与循环类「按取整后数值判断进位」口径一致；
- 不抽公共 util：7 处签名、单位表与位数策略各不相同，收敛会扩大回归面。

## 回归与验证

- 新增边界用例：应用市场安装确认在 `source_size = 1048575` 时显示 `1.0 MB`；更新进度在 `downloaded_bytes = 1048575`、`total_bytes = 10485759` 时显示 `1.0 MB / 10.0 MB`；`workspaceApi.formatBytes` 直接断言 `1048575 → 1.00 MB`、`1023 * 1024 + 512 → 1.00 MB`、`1073741823 → 1.00 GB`；
- `npm run test:app-market`、`test:update-panel`、`test:workspace-store`、`test:external-cli-install-state`、`test:designer-materials`、`test:chat-attachment-transport`、`test:approval-reason-display`、`test:group-chat` 全部通过；
- `npx tsc --noEmit -p tsconfig.json` 无错误；
- 正常值（512 B、2048 B、5 MiB 等）输出与修改前一致，位数策略未变。

## 遗留与限制

- 6 处实现单位表最大到 GB，1 TiB 及以上仍显示 `1024 GB`，属顶层单位饱和，与 78c52b9fe 参考实现一致，不在本次范围；
- `features/jiuwenmate/jiuwenmateApi.ts` 的 `formatSharedFileSize` 是第三种变体，消费面较窄，未纳入本次 7 处主表，如需可另行处理。
