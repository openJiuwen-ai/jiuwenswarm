---
id: B_20261217_0457_designer-mention-count-cap
title: 画布素材超过 8 个时，@ 候选列表丢失多余素材
type: B
author: alexbhyeo
author_email: yeo.boon.hong@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/features/designer
files:
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerMentions.ts
  - jiuwenswarm/channels/web/frontend/tests/designerMentions.test.mjs
designs: []
design_note: 直接修复 [GitCode #8125](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8125)（GitHub #15141），无独立设计；范围仅限移除 filterMentionOptions 的硬编码数量上限。[[B_20261214_0918_designer-mention-scroll]] 的 design_note 曾把这一数量上限当作既有规则沿用，本次确认它本身就是缺陷并移除，不影响该文档描述的键盘可见性修复。
---

# 画布素材超过 8 个时，@ 候选列表丢失多余素材

## 现象与根因

[Issue #15141](https://github.com/openJiuwen-ai/jiuwenswarm/issues/15141)（GitCode #8125）报告：Design 模式画布上有 9 个素材，在对话框输入 `@` 后，候选列表只显示 8 个，第 9 个素材完全无法通过 `@` 引用。

根因是 `designerMentions.ts` 的 `filterMentionOptions` 对匹配结果硬编码 `.slice(0, MAX_MENTION_OPTIONS)`（`MAX_MENTION_OPTIONS = 8`），不论 query 是否为空都生效；画布上第 9 个及之后的同类素材因此被静默截断，而不是因为不匹配查询词。这个上限在引入时没有任何说明注释，且与候选菜单本身的设计相矛盾：菜单容器 `.designer-chat-panel__at-menu` 已设置 `max-height: 260px; overflow-y: auto`，并且专门有 `revealMentionOption` 在方向键选择时把高亮项滚动进可视区（[[B_20261214_0918_designer-mention-scroll]] 修复的正是这个滚动可见性问题）——菜单从设计上就是要支持比可视区更多的候选项，靠滚动浏览，而不是靠截断列表。因此这个数量上限只是一个遗留的、过低的人为限制，没有对应的产品约束支撑。

## 修复

移除 `MAX_MENTION_OPTIONS` 常量和 `filterMentionOptions` 里的 `.slice(...)` 调用，改为返回全部按 query 匹配的候选项，不再有任何数量上限。菜单的滚动容器与方向键高亮滚动逻辑不变，继续承担"候选项多于可视区"时的展示职责。

## 验证

单元测试（`npm run test:designer-mentions`，9/9 全部通过）：

- 新增 `filterMentionOptions offers every labelled node, not just the first eight`：构造 9 个同类资产节点的图，断言 `mentionOptions` 返回全部 9 项、空 query 下 `filterMentionOptions` 同样返回全部 9 项——直接复现并回归 #8125/#15141 报告的场景。
- 既有用例（标签过滤、改名同步、BGM 节点等）均未受影响。

关联回归检查：`npm run test:designer-materials`（11/11）、`npm run test:designer-canvas-nodes`（22/22），确认未触碰素材库与画布节点命名逻辑；`npx tsc --noEmit` 全量类型检查通过（exit 0）；`npm run build` 生产构建未见因本次改动产生的新错误。

本次改动不引入新的用户可见文案，无需同步 `zh.json`/`en.json`。无可用浏览器自动化工具，未能在真实浏览器中逐步操作截图验证；以上均为单元测试、类型检查与构建层面的验证，供人工在真实服务上补充端到端确认。
