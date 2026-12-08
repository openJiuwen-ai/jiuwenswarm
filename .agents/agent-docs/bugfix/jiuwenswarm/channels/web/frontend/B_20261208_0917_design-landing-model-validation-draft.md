---
id: B_20261208_0917_design-landing-model-validation-draft
title: 设计欢迎页在模型校验期间丢失编辑
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules: [jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/scripts/test-input-area-permission-merge.mjs
  - jiuwenswarm/channels/web/frontend/tests/inputAreaPermissionMerge.test.mjs
designs: []
design_note: 修复沿用设计欢迎页首条提示一次提交的既有交互约定。
---

# 设计欢迎页在模型校验期间丢失编辑

在设计欢迎页发送提示时，前端要先查询模型是否可用。模型服务尚未返回时，原输入框仍可编辑。此时将提示改成另一段文字，校验成功后仍会提交点击时的原文，并清空当前输入框。若在等待时切换会话，发起校验的回调还可能提交原文并清空新会话的草稿。

`designLandingGateRef` 已经可以拦住重复点击，但模型校验开始时尚未创建会话，输入框因此没有进入处理状态。现在输入框和发送按钮在查询期间复用设计首发已有的处理状态。配置缺失时恢复编辑，原稿保留；校验成功时再次确认当前会话、工作模式与输入内容，只有仍属于这次提交的草稿才会发送和清空。

附件卡可以独立于正文发生变化。校验通过时逐项核对当前附件和点击发送时的附件，避免提交已删除的文件或清掉新选的附件。用户可确认当前草稿后重新发送。

回归用例挂载实际 `InputArea`，在发送后暂缓 `multimodal.models.list` 的回答。覆盖校验通过只发一次、模型缺失保留原稿、切换会话、外部替换正文，以及附件新增、删除、同名替换、外部清空与保持原样。可在前端目录运行 `npm run test:input-area-permission-merge -- --test-name-pattern="design landing protects"`。
