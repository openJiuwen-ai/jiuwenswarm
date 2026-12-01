---
id: B_20261202_0036_slash-command-plain-notice
title: 侧边栏输入 /plan、/fork 显示红色 COMMAND_UNKNOWN 错误
type: B
modules:
  - packages/jiuwenswarm-office-addin
files:
  - packages/jiuwenswarm-office-addin/src/conversationModel.ts
  - packages/jiuwenswarm-office-addin/src/copy.ts
  - packages/jiuwenswarm-office-addin/src/conversationModel.test.ts
designs: []
design_note: 侧边栏把一轮失败映射为提示的既有方式不变，只新增一种普通提示。无独立设计文档，取舍记录在本文。
author: zhiwen
author_email: sunshinehzw@gmail.com
---

# 侧边栏对不支持的斜杠命令显示普通提示

## 现象与影响

关联 [Issue #7363](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7363)。在 Office 侧边栏输入 `/plan` 或 `/fork`，显示红色"出错了：COMMAND_UNKNOWN"，看起来像程序故障。

## 关联设计与当前契约

`/plan`、`/fork` 是网页端输入框自己的本地操作，不发给后端。侧边栏没有这些操作，原样当作消息发出；后端不认识这个斜杠命令，以 `chat.error` 拒绝，错误文本就是 `COMMAND_UNKNOWN`。侧边栏的 `failureNotice` 把一轮失败映射为提示：已知错误码给对应文案，其余显示红色"出错了：<原因>"。

## 根因与修复决策

根因：侧边栏把"命令在这里不可用"当作执行故障显示。

修复决策：`failureNotice` 遇到错误码或错误文本为 `COMMAND_UNKNOWN` 时，以普通提示（`tone: 'info'`）结束这一轮，文案"侧边栏不支持这个命令，直接用文字说明你想做什么就行。"。它不进入已知故障表，不提供重试或新建对话的操作。

未采用的方案：在侧边栏实现 `/plan`、`/fork`（侧边栏没有对应的界面，超出本次修复范围）；在侧边栏发送前拦截所有斜杠开头的输入（会误拦后端支持的命令）。

## 回归证据与适用范围

- `conversationModel.test.ts` 新增用例：后端以 `COMMAND_UNKNOWN` 拒绝时显示普通提示并结束本轮。修复前该用例得到"出错了：COMMAND_UNKNOWN"。
- 真机（Mac Excel / Word）：修复前发 `/plan` 显示红色错误；修复后 `/plan`、`/fork` 都显示灰色普通提示。
