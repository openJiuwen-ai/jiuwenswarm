---
id: B_20261202_0036_rewording-goes-through-cards
title: Word 里要求把一段改得更简洁，直接改了正文而没有先给建议卡片
type: B
modules:
  - jiuwenswarm/office/word
files:
  - jiuwenswarm/office/word/persona/word.md
  - jiuwenswarm/office/word/tools.json
designs: []
design_note: Word 人设"改动含义的修改走建议卡片"的既有规则不变，本次只把改写措辞明确归入该规则。无独立设计文档，取舍记录在本文。
author: zhiwen
author_email: sunshinehzw@gmail.com
---

# Word 改写措辞一律走建议卡片

## 现象与影响

关联 [Issue #7376](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7376)。在 Word 侧边栏发"修改第二点核心结论的内容，改的更简洁一点"，模型调 `edit_doc_text` 直接改写了正文，用户没有机会先看建议。

## 关联设计与当前契约

Word 人设规定：改动含义的修改（改写条款、改金额或日期、增删条款）走 `propose_doc_edits`，在侧边栏显示建议卡片，由用户决定直接修改、作为修订、加为批注或跳过；机械修改（错别字、格式、编号、标点）用 `edit_doc_text` 直接写入。合同条款的修改即使用户说"不用问"也一律走卡片。

## 根因与修复决策

根因：人设和工具说明把"改写"列在含义修改里，但没有覆盖"修改""改得更简洁""润色"这类说法，模型把它们当成了机械修改。

修复决策（按讨论先只加强提示词）：

- 人设新增一段：修改已有措辞的请求是给用户审阅的建议，"修改第二点""改得更简洁一点""润色这段""rewrite this paragraph"都走 `propose_doc_edits`，不得用 `edit_doc_text`、`execute_office_js` 或 `execute_wps_js` 改写已有文字。
- `edit_doc_text` 的说明改为只用于机械修改，改写、精简、简化、润色无论用户用哪个动词都走 `propose_doc_edits`；`propose_doc_edits` 的说明补上这些情形。
- 不设"用户说直接改就直接写入"的例外。人设在合同条款与 Track Changes 两处都规定改动不因"不用问"跳过卡片，例外会与之冲突；用户在卡片上点直接修改即可。

未采用的方案：在后端拦截 `edit_doc_text` 的大段改写（难以可靠区分机械修改与改写，且会误拦合法修改）。

## 回归证据与适用范围

- 真机（Mac Word，模型 GLM-5.3-Flash，测试原话）：修复前调 `edit_doc_text` 直接改写正文；修复后连续两次都调 `propose_doc_edits`，侧边栏出建议卡片，正文不变。该验证在删去"直接改"例外句之前完成；删去的例外句不涉及这条用例。
- 这是提示词层面的修复，换模型效果可能不同。
