---
id: B_20261214_0918_designer-mention-scroll
title: 设计模式使用方向键时保持高亮素材可见
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/features/designer
files:
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerChatPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerMentions.ts
  - jiuwenswarm/channels/web/frontend/tests/designerMentions.test.mjs
designs: []
design_note: 恢复现有键盘选择的可见性，沿用素材过滤、排序、数量上限和插入规则。
---

## 复现与影响

设计模式画布上有 8 个名称不同的素材。在对话框输入 `@`，按 7 次下键。列表最多高 260 像素，最后一项落在可视区下方。此时按回车会插入看不见的素材，用户无法在确认前核对名称。[GitCode openJiuwen/jiuwenswarm Bug #8055](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8055)

![同一画布输入 @ 并按 7 次下键，右侧可看见高亮的最后一项](designer-mention-scroll.png)

## 根因与处理

方向键原本只更新选中下标。焦点留在输入框，浏览器不会自动滚动候选列表。现在在面板更新选项后，比较选中行与列表内边缘的位置。选中行被遮挡时，只调整列表自身的滚动距离。整行可见时保持原位置。上下循环选择仍按原有顺序执行。

## 回归验证

- 在本地 Chrome 加载实际设计对话面板和样式，用固定的 8 个文本素材复现。开发分支上第 8 项完全不可见，修复后候选列表下滚 66 像素，整行可见。上下循环、回车确认、过滤后按 Tab、Esc 关闭、输入法组合期间按键和鼠标选择均已验证，键盘导航时焦点仍在输入框，页面没有滚动。
- `npm run test:designer-mentions` 通过 7 项，覆盖上下边界、部分遮挡、已可见行及缺失选项。`test:designer-entry`、`test:ime-composition`、`test:designer-materials`、`test:designer-graph-lock`、`test:i18n-locales` 通过 59 项，TypeScript 类型检查通过。
- 已发布的 `v0.2.10` 关闭了设计对话的素材提及入口，本次验证和修复针对 `develop`。
