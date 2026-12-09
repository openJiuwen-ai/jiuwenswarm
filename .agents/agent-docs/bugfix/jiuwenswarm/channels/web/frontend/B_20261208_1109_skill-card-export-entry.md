---
id: B_20261208_1109_skill-card-export-entry
title: 「我的技能」卡片缺少导出入口（仅详情页可导出）
type: B
author: zhuxiangju

modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/skillCardExport.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 常规前端缺陷修复，复用既有统一资产导出（assets.export）与详情页菜单约定，无独立 D 文档。
---

# 「我的技能」卡片缺少导出入口（仅详情页可导出）修复记录

## 现象与影响

对应问题：[GitHub #14581](https://github.com/openJiuwen-ai/jiuwenswarm/issues/14581) / [GitCode #7883](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7883)。

- 「我的技能」详情页的「更多」菜单有「导出」，列表卡片的「更多」菜单只有「编辑」「卸载」，两处入口不一致，用户必须先进入详情才能导出技能。

## 关联设计与当前契约

- 统一资产导出由 `handleExportSkill()` 调用 `assets.export`，再通过短效链接保存；错误按 `ASSET_*` 契约码映射到 i18n。
- 详情页约定：`skillpack` 类型不展示导出（一期资产适配器仅支持 skill，否则必定返回 `ASSET_EXPORT_FORBIDDEN`）；管理员托管（`adminManaged`）的技能不展示该菜单。

## 根因与修复决策

### 根因
卡片菜单（`renderMySkillCard`）在统一资产导出接入详情页时未同步补充导出项。

### 修复决策与备选取舍
- **采用方案**：在卡片「更多」菜单中新增「导出」项，复用 `handleExportSkill` 与既有 `skills.actions.exportSkill` 文案；沿用详情页的显隐与禁用规则（`skillpack` 隐藏、导出进行中禁用），并保持在 `!adminManaged && !batchSelecting` 菜单内，不放宽权限。
- **拒绝备选**：在卡片上新增独立的导出图标按钮——会增加卡片操作区密度，且与详情页「更多」菜单的交互约定不一致。

## 回归证据与适用范围

- 候选分支：`fix/skill-card-export`（基于 `upstream/develop` `afcdb3fe5`）
- 环境：Windows 11，Node.js
- 前端定向测试：`npm run test:skill-card-export`（3/3 通过；回退 `index.tsx` 后 2 个用例失败，证明用例锁定了卡片导出行为）。
- 未验证范围：未在浏览器中手动点击验证真实导出下载；该用例为源码契约测试，导出流程本身沿用详情页已有实现。

## 防错模式与资料同步

- 同一资产操作在详情页与卡片提供入口时，应复用同一处理函数与显隐规则，避免新增能力只接入单侧。

## 遗留与后续

无。
