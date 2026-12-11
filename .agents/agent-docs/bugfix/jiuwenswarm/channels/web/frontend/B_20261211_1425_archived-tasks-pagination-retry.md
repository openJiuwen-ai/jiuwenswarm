---
id: B_20261211_1425_archived-tasks-pagination-retry
title: 已归档任务加载更多失败后保留列表并重试当前页
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/archivedTasks/ArchivedTasksSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/archivedTasks/useArchivedTaskLists.ts
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/tests/archivedTasksSettings.test.mjs
designs: []
design_note: 修复归档页的分页失败恢复，沿用现有列表协议与设置页控件。
---

# 已归档任务加载更多失败后保留列表并重试当前页

## 现象与影响

在「设置 → 已归档的任务」加载两页后，如果第三页请求暂时失败，先前显示的 40 条任务全部消失。点击「重试」会回到第一页，用户需要重新翻页才能恢复进度。

[GitCode Issue #8187](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8187)

## 关联设计与当前契约

[项目与会话管理](../../../../../../../docs/zh/项目与会话管理.md#会话生命周期与项目移除)定义了 `session.archived.list` 的分页字段，前端依照已加载记录追加下一页。

## 根因与修复决策

`useArchivedTaskLists` 将首次查询与追加查询的失败合为一种状态，页面用整页错误替换列表，并将重试统一接到 `refreshLists`。现在保留失败的请求模式，追加失败时把现有错误提示放在列表下方并重试追加。首屏失败仍通过原有整页错误入口从偏移量 0 重试。现有请求代次、筛选条件与分页合并继续适用。

## 回归证据

- 在 Windows 10 22H2 以 Chrome 载入 WorkSwarm 0.2.10 打包资源及 `develop@45faf679f` 构建。同一个隔离 WebSocket 样例有 41 条会话，首次 `offset=40` 返回临时错误。两版均由 40 行降至 0 行，点击重试请求 `offset=0` 后只回到 20 行。
- 修复构建在同一浏览器和样例中保留 40 行，重试再次请求 `offset=40` 并追加第 41 行。新搜索的首屏失败仍从偏移量 0 重试，并保留搜索词。
- `npm run test:archived-tasks` 基线 1 通过、1 失败，修复后 2 项通过。回归覆盖追加错误后保留原有行、原偏移量重试并追加末页，以及初次请求失败后从偏移量 0 恢复。
- `npm run test:archived-task-grouping` 7 项通过，`npm run test:multimodal-settings` 24 项通过。

## 资料同步

中英文项目与会话管理文档均补充了归档列表的分页重试行为。
