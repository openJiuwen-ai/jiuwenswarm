---
id: B_20261204_0252_group-chat-mention-caret
title: 群聊在草稿中间 @ 成员时忽略光标
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/features/groupChat/GroupChatWorkspace.tsx
  - jiuwenswarm/channels/web/frontend/tests/groupChatComposer.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 群聊草稿的局部交互修正，沿用现有成员提及与发送契约。
---

# 群聊在草稿中间 @ 成员时忽略光标

## 现象与根因

在 SwarmChat 群聊草稿 `麻烦 核对今晚排期` 中，将光标移到 `核` 前。键入 `@` 时，菜单只检查草稿末尾，所以不出现。点击工具栏的 `@` 并选择排期专家时，选择逻辑把提及追加到全文末尾，用户需要移回相应位置。

## 修复与契约

群聊输入框按 `textarea` 的当前光标判断 `@` 触发位置，选择成员时用 `setRangeText` 替换现有选区或光标前的触发字符。光标随原生编辑操作移到插入文本之后。

`GroupChatWorkspace` 继续使用成员 ID 记录选择，`selectedMentions` 和 `chat.send` 的 `mentions` 契约沿用原实现。中英文使用说明已同步到 `docs/zh/ai-colleague-swarmchat.md` 和 `docs/en/ai-colleague-swarmchat.md`。

## 回归证据

- Windows 10 22H2（19045），Chrome 158。使用环回服务加载安装版 WorkSwarm 0.2.9 打包资源、`develop@96e734d9165b463499ff48c6942c73f971ad45b4` 与修复构建。三者使用同一组模拟群数据。
- 安装版资源和基线构建均复现两种入口。修复构建验证工具栏点击、指定选区替换、在文中键入 `@` 后按 Enter、在末尾键入 `@` 后按 Enter，及发送的正文和成员 ID。浏览器验证止于模拟传输层。
- `npm run test:group-chat` 在只加入回归用例的基线上 45 通过、2 失败，修复后 47 通过。`test:group-chat-timeline` 9 通过，`test:jiuwenmate-mode` 3 通过。Vite 的基线和修复生产构建成功。
