---
id: B_20261202_0036_closed-document-rejects-messages
title: 文档关闭后，另一个文档仍能给它的对话发任务
type: B
modules:
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/server/runtime/session/session_message_service.py
  - tests/unit_tests/agentserver/test_session_message_document.py
  - tests/unit_tests/agentserver/test_session_client_app.py
designs: []
design_note: 会话间消息的既有校验链不变，在发送入口和执行前各加一项文档是否打开的检查。无独立设计文档，取舍记录在本文。
author: zhiwen
author_email: sunshinehzw@gmail.com
---

# 文档关闭后拒绝发给它的对话的消息

## 现象与影响

关联 [Issue #7356](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7356)。Excel 里打开 A、B 两个工作簿，关闭 B 后在 A 里让模型给 B 发任务。模型用之前见过的会话 id 调 `session_send_message`，平台照常投递；B 的对话在没有文档的情况下运行，把早前读到的数据当作结果回给了 A。

## 关联设计与当前契约

文档对话由客户端应用创建，会话元数据带 `client_app`，只能在它的文档连着时读写文档。客户端连接登记在 `client_attachments` 的连接目录里，文档关闭、租约过期后按会话 id 查不到连接。

`session_send_message` 在投递前按顺序校验目标会话：存在、支持 Agent 消息等，不通过时抛 `SessionMessagingError`，错误码返回给发送方。

## 根因与修复决策

根因：发送和执行时只看目标会话能否接收 Agent 消息，不看文档对话的文档是否打开。

修复决策：判定条件为目标会话属于客户端应用（`conversation_app(metadata)` 不为空）且当前没有客户端连着它，错误码 `TARGET_DOCUMENT_CLOSED`，说明要先请用户打开那份文档。普通对话不受影响。

- 发送入口：在 `UNSUPPORTED_TARGET` 检查之后、投递之前判定，命中时拒绝发送，发送方立即得知。
- 执行前：消息入队时文档开着、排队期间文档关了，也不能在无文档时运行。`_consume_target` 认领消息后、调用执行之前再判定一次，命中时该消息以 `TARGET_DOCUMENT_CLOSED` 结束为 failed，走既有的失败通知。

未采用的方案：消息先入队、等文档打开后再执行（用户无法得知任务在等待，且可能在很久以后突然执行）；只在提示词里要求模型不要给关闭的文档发消息（模型仍可能用旧 id 发出）。

## 回归证据与适用范围

- `test_session_message_document.py`：文档已关闭的文档对话拒绝消息且不入队；文档打开时的文档对话和普通对话照常接收；消息在前一条执行期间入队、随后文档关闭时，该消息以 `TARGET_DOCUMENT_CLOSED` 失败且不执行。去掉入口检查后第一条用例失败（不抛错）；去掉执行前检查后最后一条用例失败（消息照常执行成功）。
- `test_session_client_app.py` 的既有用例按 id 给文档对话发消息，现在先模拟该文档已打开。
- 真机（Mac Excel，A、B 两个工作簿）：修复前关闭 B 并等租约过期后，A 发出的任务在 B 的对话里执行；修复后发送被拒，A 告诉用户 B 没有打开，信箱里没有新消息。重新打开 B 后同样的请求正常执行。
