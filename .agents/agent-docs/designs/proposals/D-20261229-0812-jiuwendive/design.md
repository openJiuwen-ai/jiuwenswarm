---
id: D-20261229-0812-jiuwendive
type: D
title: jiuwendive 桌面语音控制
slug: jiuwendive
status: draft
stage: proposals
author: chuangw494-boop
author_email: 363908361+chuangw494-boop@users.noreply.github.com
reviewers: []
created: 2026-12-29
updated: 2026-12-29
domain: tooling
modules: [desktop, web-ui]
files:
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/electron/preload.cjs
  - jiuwenswarm/channels/desktop/electron/jiuwendive.cjs
  - jiuwenswarm/channels/desktop/electron/jiuwendive_hud_preload.cjs
  - jiuwenswarm/channels/desktop/electron/jiuwendive_worker.py
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/features/jiuwendive/JiuwenDiveButton.tsx
  - jiuwenswarm/channels/web/frontend/src/features/jiuwendive/session.ts
  - jiuwenswarm/channels/web/frontend/src/features/taskAsr/useTaskAsr.ts
  - jiuwenswarm/channels/web/frontend/src/services/webClient.ts
tags: [electron, voice]
scope: 桌面聊天输入区、语音转写与本机桌面控制
related: []
---

# jiuwendive 桌面语音控制

[实施记录](../../../feature-impl/F_20261229_1023_jiuwendive.md) · [接口约定](../../../specs/jiuwenswarm/channels/desktop/S_02_jiuwendive.md)

## 使用场景

用户在桌面端明确开始一次，口述跨应用目标，看到实际操作，再说“把刚才的城市改成杭州”或“先停一下”。控制期间可以收起被其他窗口遮挡的聊天内容，状态和停止入口仍需可见。保留原有听写和全双工聊天功能。在普通网页、嵌入子框架和仅前端预览中隐藏控制入口。

## 选择与取舍

- **语音。** 复用 BrowserPcmCapture、SileroVad 和任务转写。可选本机 Paraformer 做中英流式识别。中间识别只更新浮条，完整语句才驱动桌面。短促的停词独立判断，以免误识别直接触发动作。先暂停当前动作，再处理改口。保留近期目标、动作和结果，取消已经过期的语音。
- **交互。** 用户无需选择窗口。主窗口负责采集，浮条不可聚焦，只有状态展示和停止能力。点击按钮后由主进程说明会话范围、音频和屏幕去向。授权随文档失效。锁屏、休眠、切换会话、退出和用户接管均会停止控制。
- **执行。** 复用 [Open Skydive 0.1.5](https://github.com/Anil-matcha/open-skydive/tree/6bfd3c241493bc6109068fadbc0887607bf60f04) 的屏幕捕获、视觉规划、动作执行及安全决策。独立进程隔离 Python 依赖，通过标准输入输出配对请求和应答，停止时只回收本次进程。放弃连接既有的全局 MCP 会话，以避免影响其他客户端的活动任务和引入常驻控制端口。
- **边界。** 只有指定的本地聊天主框架能申请开启。渲染端无法传入可执行文件或命令行。模型每次改变桌面后需要新观察。用户接管、无法确认焦点、重复提交或风险动作均有独立保护。屏幕可能包含私人信息，语音也可能来自旁人，必须允许立即停止，明确说明视觉模型的处理范围。

## 验证和评审

通过桌面事件、真实进程通信、前端语音流、故障注入和应用间回放覆盖成功与异常路径。实际桌面验收独立记录，区分系统输入、模型回放与未覆盖平台。维护者评审待进行，验收详情以实施记录为准。
