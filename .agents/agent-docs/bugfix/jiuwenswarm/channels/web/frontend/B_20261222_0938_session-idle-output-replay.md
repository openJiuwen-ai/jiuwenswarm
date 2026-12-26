---
id: B_20261222_0938_session-idle-output-replay
title: 已结束的单智能体会话在回放旧输出后又显示运行中
type: B
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/tests/sessionInput.test.mjs
designs: []
design_note: 沿用运行时快照和带版本号的处理状态作为会话状态依据，保持现有消息回放协议。
author: xiaoxd16
author_email: xiaoxundong@huawei.com
---

# 已结束的单智能体会话在回放旧输出后又显示运行中

## 现象与根因

[openJiuwen/jiuwenswarm Issue #8633](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8633) 报告单智能体任务结束后仍显示运行中。重连时，前端先收到空闲快照，再收到回放的文本、思考内容或工具调用。`restoreForegroundProcessing` 将旧输出当成了正在执行的新任务。如果后续没有新的结束通知，会话就一直转圈。

## 修复与验证

按会话同时保存最近接受的版本号和处理状态。已确认空闲时，回放帧仍能补齐内容，但不再恢复运行状态。新快照可以重置版本基线。实时输出、版本更新的运行通知和没有明确结束状态的历史恢复仍沿用原有处理逻辑。

在 Web 前端目录执行 `npm run test:session-input`。新增用例覆盖空闲快照后三类输出回放，以及空闲通知后先补发旧文本再收到实时文本。检查补发的文本可见、会话保持空闲，以及下一次真实输出或运行通知能恢复处理状态。四例在原实现上均失败，修复后均通过。
