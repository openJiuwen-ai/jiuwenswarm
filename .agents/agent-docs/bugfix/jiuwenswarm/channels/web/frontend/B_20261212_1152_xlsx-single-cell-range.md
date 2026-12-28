---
id: B_20261212_1152_xlsx-single-cell-range
title: XLSX 产物预览因单个单元格的条件格式而加载失败
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/spreadsheetPreviewModel.ts
  - jiuwenswarm/channels/web/frontend/tests/spreadsheetPreview.test.mjs
designs: []
design_note: 修复既有 XLSX 预览对单格引用的解析，沿用现有工作簿模型和条件格式规则。
---

# XLSX 产物预览因单个单元格的条件格式而加载失败

## 现象与定位

在 B2 和 B3 都填入 9，仅对 B2 设置大于 5 时填充浅红色的条件格式。点击聊天中的 XLSX 产物，整个工作簿预览失败，其他工作表也无法查看。将工作表 XML 中的 `sqref="B2"` 改成 `sqref="B2:B2"`，同一版本就能打开文件。

`applyConditionalFormats` 按空白拆分规则的作用范围，逐项调用 `parseCellRange`。该函数原来强制要求冒号和终点，单格引用会抛出 `Invalid spreadsheet range: B2`，导致预览 Worker 中断整本解析。

## 修复决策

让冒号和终点作为一整体可选，省略时以起点作为终点。沿用现有的行列校验和条件格式计算，保留对残缺、零行和反向范围的拒绝。直接跳过单格规则会丢失原有高亮，无法满足预览要求。

## 回归证据

- 在前端目录执行 `npm run test:spreadsheet-preview`。加入回归后，修复前 23 项通过、2 项失败，修复后 25 项通过。覆盖绝对引用、无效范围和 `B2 B4:B5` 混合引用，验证中间的 B3 不着色。
- Windows 10、Chrome 158，使用隔离会话和同一份本地工作簿。WorkSwarm 0.2.10 打包前端及 develop 基线均报错。修复后从产物卡片可打开工作簿，B2 显示浅红色，B3 不着色，另一工作表可打开。
