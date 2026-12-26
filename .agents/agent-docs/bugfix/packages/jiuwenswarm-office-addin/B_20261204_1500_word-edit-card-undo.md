---
id: B_20261204_1500_word-edit-card-undo
title: Office Word 中"直接修改"的建议卡片点撤销报"edited since"，撤不回
type: B
modules:
  - packages/jiuwenswarm-office-addin
files:
  - packages/jiuwenswarm-office-addin/src/wordPassage.ts
  - packages/jiuwenswarm-office-addin/src/fakeWord.ts
  - packages/jiuwenswarm-office-addin/src/docEditReview.test.ts
designs: []
design_note: 建议卡片用书签记下改动范围、撤销时按书签恢复的既有方式不变，只修正书签覆盖的范围。无独立设计文档，取舍记录在本文。
author: zhiwen
author_email: sunshinehzw@gmail.com
---

# Word 建议卡片的书签范围漏掉改动

## 现象与影响

关联 [Issue #7690](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7690)。Office Word 中，侧边栏给出修改建议，选"直接修改"应用后，点卡片上的「撤销」，卡片报 "the changed words were edited since; change them back in the document"，原文没有恢复。WPS 文字中同样的操作能撤销。

## 关联设计与当前契约

应用一张卡片时，`replacePassage` 写入新文字，返回改动所在的范围；`docEditReview` 在这个范围上打书签，并记下改动后的文字。撤销时读书签内的文字：直接修改的卡片，文字与记下的一致才换回原文，不一致说明用户之后改过，就不动并提示；作为修订的卡片，拒绝书签内的修订。

## 根因与修复决策

根因：`replacePassage` 返回的范围从插入前取的一个空范围（第一个目标的起点，段后新增时为终点）延伸到最后一次插入的末尾。Word 会把正好位于插入点的空范围推到新插入文字之后，于是返回的范围漏掉了第一处改动，书签内的文字和记下的不一致，撤销就报"edited since"。实机打印书签文字：段后新增一段时书签为空；两处替换时书签只含第二处。

修订模式还有一个同源问题，旧代码就有：Word 把被删除的旧文字放在新插入文字之后，书签终点取插入文字的末尾，最后一处改动的删除修订落在书签外，撤销后残留一条删除修订。

修复决策：插入前先取最后一个替换目标的终点，并保存每次 `insertText` 返回的范围；返回的范围取这些范围的并集（起点、第一次插入、最后一次插入的末尾、被替换文字的终点）。新范围包含旧范围，WPS 下原来的范围本就正确，取并集后不变。

`fakeWord` 的 `edit()` 同时按 Word 的行为移动位于插入点的空范围，原有的撤销用例因此能复现这个问题。

## 回归证据与适用范围

- `docEditReview.test.ts` 新增"段后新增一段再撤销"用例。只改 `fakeWord`、不改 `wordPassage` 时，原有的两个撤销用例和新增用例共 3 个失败，症状与实机一致；加上修复后侧边栏前端全部 523 个用例通过，`tsc` 通过。
- 真机（Mac Word，侧边栏从本地开发服务加载）：修复前，单处替换和段后新增两种卡片"直接修改"后点撤销，都报 "edited since"。修复后，段后新增、单处替换、两处替换三种卡片"直接修改"后点撤销，原文恢复，卡片显示「已撤销」；修订模式下两处换词的卡片"作为修订"后点撤销，两处都恢复，没有残留修订。
- WPS 只跑了 `wpsWriter.test.ts` 的修订应用和撤销用例，未在 WPS 真机复测。
