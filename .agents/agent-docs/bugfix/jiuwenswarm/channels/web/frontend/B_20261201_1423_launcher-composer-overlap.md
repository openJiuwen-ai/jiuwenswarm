---
id: B_20261201_1423_launcher-composer-overlap
title: 应用形态悬浮启动器遮挡会话输入框的发送按钮与模型选择器
type: B
author: weixin_44262710
author_email: waiti518@163.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/features/webui/presentation/PresentationLauncher.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webui/presentation/launcherState.ts
  - jiuwenswarm/channels/web/frontend/src/utils/presentationLauncherObstacle.ts
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
designs: []
design_note: 复用悬浮启动器既有的视口约束与拖动持久化契约，新增基于控件自标记的角位避让，不改拖动位置语义。
---

# 应用形态悬浮启动器遮挡会话输入框的发送按钮与模型选择器

## 现象与影响

GitCode #7349 / GitHub #13397（0.2.10 exe，前端）：调整客户端窗口尺寸后，会话输入框
右下角的发送按钮与模型选择器被「切换应用形态」悬浮启动器压住，输入框卡片右下角也被
启动器覆盖。窗口缩窄或右侧面板收起后，聊天列占满底部整行，输入框右缘与启动器的默认
右下角锚点重合，发送按钮位于启动器下方，鼠标点击先命中启动器，消息无法直接发送。

## 关联设计与当前契约

用户文档 `docs/zh/application-presentation.md` 约定：悬浮启动器默认位于右下角，可拖动
到视口任意位置，松手后坐标写入 `localStorage`，窗口缩放时重新约束回视口内。该契约只
约束启动器自身的视口边界，没有规定它与页面控件的重叠关系；输入框侧也没有感知启动器
的机制，两者此前各自按自身布局定位。

## 根因与修复决策

`PresentationLauncher.css` 以 `position: fixed; right: 24px; bottom: 18px; z-index: 40`
固定启动器，而 `.chat-input-container`（输入框卡片）在聊天列变宽时同样落到视口右下角。
启动器没有避让逻辑，输入框也不知道需要为它让位，二者因此重叠；仅在右侧面板仍占据
右下角时，输入框右缘才被挤到启动器左侧，问题不显现。

修复决策：启动器保持悬浮与拖动语义，仅对「未被用户拖动过的默认角位」做避让。

- 输入框卡片声明 `data-presentation-launcher-avoid`，并在挂载、卸载和尺寸变化时通过
  `jiuwen-presentation-launcher-obstacles` 窗口事件通知启动器重新测量
  （`src/utils/presentationLauncherObstacle.ts`）。
- `launcherState.getLauncherAvoidBottom` 在默认角位与任一自标记控件相交时，返回把启动器
  抬到最高重叠控件上方的 `bottom` 偏移；没有重叠、控件未到达右下角或上方空间不足时
  返回 `null`，继续使用 CSS 默认角位。
- `PresentationLauncher` 用首次测得的右/下边距还原默认角位（避免避让后自身位置参与
  计算导致来回抖动），窗口 resize 与控件事件触发重算；用户拖动后的位置（`position`
  非空）不参与避让，保持原坐标与持久化行为。
- 输入框与启动器之间通过共享工具模块交换属性名和事件名，不新增全局状态或跨组件引用。

## 回归证据与适用范围

2026-12-01 验证：

- `npm run test:application-presentation`：68 项通过（原 66 项 + 新增 2 项）。新增覆盖
  几何避让的纯函数规则（相交、最高重叠、上方空间不足、横向不相交），以及组件在窗口
  resize 后上移、移除控件后恢复默认角位的回归。
- `npx tsc --noEmit`：通过。
- Chromium 真实浏览器验证（仓库 presentation 演示宿主，临时移除其 `transform` 包裹以
  使 `position: fixed` 相对视口）：默认 `bottom=782`；模拟输入框占满底部（`top=640`）后
  启动器 `bottom=628`，位于控件上方；控件加高（`top=500`）后 `bottom=488`；控件只占左侧
  时启动器保持 `bottom=782`；移除控件后恢复 `bottom=782`。截图保存在仓外验证目录。
  该验证用带 `data-presentation-launcher-avoid` 的模拟控件复现输入框占位，未启动完整
  AgentServer/插件环境。
- `npm run test:chat-layout-reference` 在本基线仍有 3 项既有失败（页面布局与 jiuwenmate
  相关源码断言），与本次改动的文件无关，未计入通过。
