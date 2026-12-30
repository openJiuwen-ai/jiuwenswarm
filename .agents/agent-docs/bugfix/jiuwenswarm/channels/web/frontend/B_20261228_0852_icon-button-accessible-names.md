---
id: B_20261228_0852_icon-button-accessible-names
title: 聊天区图标按钮缺少可访问名称
type: B
author: xiaozouwyx
author_email: 552408653@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx
  - jiuwenswarm/channels/web/frontend/tests/inputAreaPermissionMerge.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/messageActionsA11y.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 仅补 aria-label 属性与回归用例，不改交互、布局或状态逻辑。
---

# 聊天区图标按钮缺少可访问名称

## 现象与影响

输入栏的发送/停止按钮和消息下方的复制、朗读按钮是 icon-only 按钮，仅带 `data-tooltip` 提示。`useAdaptiveTooltip` 只绑定 hover/focus 事件，不写 `aria-label` / `aria-describedby`，图标本身又带 `aria-hidden`，因此读屏软件拿不到可访问名称（按钮被读成空名）。同文件已有的麦克风按钮、分叉按钮都带 `aria-label`，说明这是遗漏而非约定。

## 关联设计与当前契约

无独立设计。沿用同文件既有约定：`aria-label` 与 `data-tooltip` 文案同源，均取自已存在的 zh/en i18n key，不新增文案。

## 根因与修复决策

- `InputArea.tsx` 发送/停止按钮补 `aria-label={showStop ? t('chat.stop') : t('chat.send')}`（`landingSubmitting` 时 `showStop` 为假，落到发送文案）。
- `MessageItem.tsx` 复制按钮补 `aria-label={copied ? t('chatUi.copied') : t('chatUi.copyMessage')}`，朗读按钮补 `aria-label={isPlaying ? t('chatUi.stopReading') : t('chatUi.readMessage')}`。
- 未给按钮加 `role`/`aria-pressed` 等额外语义：按钮已有 `type="button"`，本次只解决“无可访问名称”这一缺口。

## 回归证据与适用范围

- 在 `tests/inputAreaPermissionMerge.test.mjs` 新增 `send and stop buttons expose an accessible name`：忙碌态断言停止按钮 `aria-label` 为 `chat.stop`，输入草稿后断言发送按钮为 `chat.send`。
- 新增 `tests/messageActionsA11y.test.mjs`（`npm run test:message-actions-a11y`）在 jsdom 渲染 `MessageItem`，断言复制/朗读按钮的 `aria-label` 与 zh 文案一致。
- 红绿证据：移除 `MessageItem` 的 `aria-label` 后新用例失败（取到 `null`），恢复后 1/1 通过；`send and stop buttons...` 通过。
- 该测试文件另有 4 个既有失败（`enterprise composer keeps only upload...`、`precreated team session...`、`editing a queued skill with a same-name literal...`、`actual Owner composer remains disabled...`），在未改动的 `github/develop` 上同样失败，与本次改动无关。
- 未验证范围：真实读屏软件（VoiceOver/NVDA）朗读效果未实测。

## 防错模式与资料同步

icon-only 按钮必须带可访问名称：文案优先复用 `data-tooltip` 同源 key，新增按钮时用 jsdom 断言 `aria-label`。本次不改 i18n 文件（所有 key 已存在）。

## 遗留与后续

无。
