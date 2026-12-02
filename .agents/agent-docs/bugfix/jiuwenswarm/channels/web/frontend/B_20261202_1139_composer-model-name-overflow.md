---
id: B_20261202_1139_composer-model-name-overflow
title: 过长模型名称撑破输入框操作行并挤压发送按钮
type: B
author: weixin_44262710
author_email: waiti518@163.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css
  - jiuwenswarm/channels/web/frontend/tests/chatLayoutReference.test.mjs
designs: []
design_note: 纯前端弹性布局缺陷修复，约束模型选择器宽度并固定图标按钮尺寸，不新增组件或状态。
---

# 过长模型名称撑破输入框操作行并挤压发送按钮

## 现象与影响

GitCode #7349 / GitHub #13397 的同类表现：会话输入框下方操作行中，模型选择器显示较长
模型名称时，选择器没有按可用宽度截断，而是以完整名称撑开操作行；右侧发送按钮作为同一
flex 行的可收缩项被压到小于设计尺寸，图标和点击热区一起变小。窗口越窄、右侧面板越宽时
越明显。与 PR !11406 修复的「应用形态启动器覆盖发送按钮」是同一页面区域的两个独立根因。

## 关联设计与当前契约

输入框工具栏 `.chat-input-toolbar` 左侧为弹性区域，右侧 `.chat-input-actions` 承载模型
选择器、麦克风、发送等固定尺寸操作按钮。模型名称展示使用 CSS 省略号（`overflow: hidden;
text-overflow: ellipsis; white-space: nowrap`），契约是长名称在模型选择器内部截断，不改变
操作按钮的尺寸与位置。窄于 300px 时既有容器查询会把模型标签折叠为图标。

## 根因与修复决策

`.chat-model-selector` 是 `inline-flex` 纵向容器且 `align-items: flex-start`，其子项
`.chat-mode-select` 因交叉轴不拉伸而按内容宽度（max-content）布局；选择器内部触发按钮的
`max-width: 100%` 因此只能相对内容宽度计算，省略号永远不会触发。超长名称使整个操作行
溢出，`.chat-input-btn` 又没有禁止收缩，发送按钮被 flex 压缩。

同时，左侧控制组 `.chat-input-toolbar-left` 的 `flex: 1 1 0` 把 flex 基准设为 0；当右侧
操作组按内容把行占满时，左侧基准不参与收缩，被压到 0px。其子控件不再受容器约束，向右侧
溢出并覆盖模型选择器，形成 issue 标题所述「图标相互重叠」。

修复决策：

- 给 `.chat-model-selector .chat-mode-select` 补 `max-width: 100%`，让模型选择器被
  `.chat-input-actions` 的可用宽度约束，触发按钮与标签随即按需截断。规则限定在
  `.chat-model-selector` 下，避免左侧模式/权限选择器也被压成 0。
- 给基础类 `.chat-input-btn` 补 `flex: 0 0 auto`，保证麦克风、发送等图标按钮在空间不足
  时保持设计尺寸。
- 将 `.chat-input-toolbar-left` 改为 `flex: 0 1 auto`，保留内容基准并参与同比收缩；左侧
  模式/权限标签按各自宽度省略，不再溢出到右侧操作组。
- 不修改模型名称的生成逻辑，也不在 JS 侧截断字符串，展示层统一交给 CSS 省略号。

## 回归证据与适用范围

2026-12-02 验证：

- 先加 `chatLayoutReference.test.mjs` 回归断言（模型选择器必须有 `max-width: 100%` 且
  规则限定在 `.chat-model-selector` 下、`.chat-input-btn` 必须有 `flex: 0 0 auto`、
  `.chat-input-toolbar-left` 必须为 `flex: 0 1 auto`、标签保持省略号），修改前该用例失败。
- 修改后 `npm run test:chat-layout-reference`：新增用例通过；文件内仍为 3 项既有失败
  （对话侧栏宽度、工具面板、员工会话布局的源码断言），与本次改动的选择器无关，基线同样
  失败，未计入通过。
- 用真实 `ChatPanel.css` 与输入框工具栏 DOM 结构（附件、模式、权限、模型选择器、发送）
  在 Chromium 中验证 520/460/420/380/360/340/320/300/280px 九档容器宽度：修改前 420px 档
  容器 `scrollWidth=512`、模型选择器 483.7px、标签 430px 未截断、发送按钮仅 23.2px，且
  左侧控制组被压到 0px 后权限控件与操作组重叠；修改后各档均无横向溢出、无控件重叠，
  左侧控制组按比例收缩并省略标签，发送按钮保持 32px，300px 及以下按既有容器查询隐藏
  左侧标签。
  该验证使用仓外静态 DOM + 真实样式文件，未启动完整 AgentServer/插件环境；完整服务上的
  效果需在客户端窗口缩放场景复核。
