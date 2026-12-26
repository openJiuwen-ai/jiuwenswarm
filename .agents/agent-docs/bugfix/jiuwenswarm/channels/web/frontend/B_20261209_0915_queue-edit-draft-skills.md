---
id: B_20261209_0915_queue-edit-draft-skills
title: 编辑排队任务后下一条消息携带旧草稿技能
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules: [jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts
  - jiuwenswarm/channels/web/frontend/scripts/test-input-area-permission-merge.mjs
  - jiuwenswarm/channels/web/frontend/tests/inputAreaPermissionMerge.test.mjs
designs: []
design_note: 队列编辑恢复任务正文及原有技能标签，附件仍须经确认舍弃。
---

# 编辑排队任务后下一条消息携带旧草稿技能

在 Web 聊天中排队一条仅含文档的任务，再通过输入框的“技能”菜单为当前草稿选择技能。点击队列项的“编辑”，确认舍弃附件后输入框看似已清空。此时直接按回车，编辑器仍会发送旧技能。如果排队任务同时有正文，直接按回车会把旧技能带入这段正文。

队列编辑会用任务正文替换编辑器内容，旧的技能标签随之消失。原实现保留了会话的技能选择，两份草稿的纯文本均为空时还会保留标签位置。现在，带有已选技能的任务入队时也保存编辑器原文、技能选择和标签位置。确认编辑时以该任务的选择替换当前草稿，按原位置还原标签。手工输入的 `{{skill:名称}}` 保留为普通文本。取消编辑时，原草稿和队列项均保留。

回归用例同时挂载队列卡片和输入框，覆盖取消和确认舍弃附件、选中和手写同名技能、在正文中恢复标签以及忙碌时再次入队。在前端目录运行 `npm run test:input-area-permission-merge -- --test-name-pattern="editing a queued (document|skill)"`。
