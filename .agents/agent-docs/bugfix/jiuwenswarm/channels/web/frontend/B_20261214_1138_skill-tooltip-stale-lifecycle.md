---
id: B_20261214_1138_skill-tooltip-stale-lifecycle
type: B
title: 悬停中卸载的合成按钮把 fixed tooltip 永久留在屏幕上
author: gunner_heart

date: 2026-12-14
designs: []
design_note: 按既定缺陷修复队列（第二轮盲区检视批7 B-L9②）执行，无新增设计文档。
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillPanelWidgets.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillDetailView.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/skillSynthesizeTooltipLifecycle.test.mjs
---

# 悬停中卸载的合成按钮把 fixed tooltip 永久留在屏幕上

## 现象与影响

技能详情页的「合成新版本」按钮（仅技能经验页签渲染）悬停时会在按钮上方弹一条固定定位的说明 tooltip。当用户悬停在按钮上时按钮被卸载（键盘 Tab+Enter 切页签、Esc 关闭详情等路径），tooltip 永久残留在屏幕上：它 `position: fixed`、`pointer-events: none`（不挡交互）、且没有任何自消机制，只能靠刷新页面消除。

## 根因与修复决策

根因是 tooltip 状态与按钮的生命周期脱节。tooltip 坐标状态提升在 SkillPanel 顶层（`index.tsx` 的 `synthesizeTooltip` state），渲染点也在面板层（`{synthesizeTooltip && <TopAnchorTooltip .../>}`），清除完全依赖按钮的 `onMouseLeave`。按钮被卸载后 DOM 元素不复存在，浏览器不再向它派发鼠标事件，`onMouseLeave` 永远不会触发；而面板层的渲染条件只看 state 非 null，于是悬浮层一直渲染。触发面窄（需要「悬停中卸载」的时序），但一旦发生就是常驻的视觉残留。

修复决策：把状态生命周期收回按钮本身。新增 `SynthesizeNewVersionButton`（SkillPanelWidgets.tsx）——按钮与 tooltip 同组件渲染，tooltip 坐标收在该组件的 local state；按钮因页签切换/详情关闭被卸载时组件随之卸载，React 自动丢弃 state，tooltip 与组件一同消失。清除不再依赖 mouseleave 是否触发，从机制上消除「状态与按钮脱节」。随之拆掉面板层的 state、渲染点与 props 透传（`setSynthesizeTooltip` prop 从 SkillDetailView 接口移除，index.tsx 的 `TopAnchorTooltip` import 一并清理），SkillDetailView 里按钮替换为新组件，行为（悬停出现/移开消失/禁用态不弹）保持不变。

## 回归证据与适用范围

- 新增 `npm run test:skill-synthesize-tooltip`（tests/skillSynthesizeTooltipLifecycle.test.mjs，3 用例）：①悬停出现 tooltip、mouseleave 清除；②悬停中组件被卸载（`root.render` 替换为空节点，等价于切页签卸载按钮）tooltip 一并消失——旧实现该时序下残留；③源码守护：SkillPanel/index.tsx 不再含 `synthesizeTooltip`（state/渲染点/prop 全清）、SkillDetailView 不再含 `setSynthesizeTooltip`。红绿双向：红证 stash 三个源文件打基线（旧码无新组件，行为用例因 `createElement(undefined)` 崩、守护断言因旧码含残留字符串红，0/3）→ 修复后 3/3 绿。
- 回归：`test:skill-marketplace` 7/7、`test:skill-panel-races` 12/12、`test:skill-install-toast` 3/4（唯一红为上游既有：守护断言期望的 display name 优先级顺序与 EnterpriseSkillSourcePanel 源码现状漂移，stash 基线复核同红，与本改动无涉）、`npx tsc --noEmit` 0 错误。
- 适用范围：仅技能详情页合成按钮的 tooltip 实现方式变化；`TopAnchorTooltip` 组件本身与 DocToSkillModal 既有用法不变。用户可见行为：悬停出现/移开消失与原来一致，新增保证是按钮卸载时 tooltip 不再残留。
