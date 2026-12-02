---
id: B_20261202_0806_xlsx-preview-timezone
title: XLSX 产物预览保留工作簿中的日期时间
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel
files:
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/spreadsheetWorkbookParser.ts
  - jiuwenswarm/channels/web/frontend/tests/spreadsheetPreview.test.mjs
designs: []
design_note: XLSX 预览中日期序列的局部格式化修复，沿用现有预览入口和工作簿格式。
---

# XLSX 产物预览保留工作簿中的日期时间

## 现象与影响

在上海时区打开 XLSX 产物预览时，单元格和公式缓存里的 `2026-12-02 20:30` 显示成 `2026-12-03 04:30`。默认日期系统下，`hh:mm` 单元格里的 `13:45` 显示为空。排班和预约等场景会因此读错时刻或日期。 [Issue #7603](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7603)

## 根因与修复

ExcelJS 以 UTC 为基准将工作簿日期序列解码为 JavaScript `Date`。SSF 的 `Date` 输入走本地时间转换。把两者直接相连会把浏览器的时区引入工作簿的日期与时间显示。

在 `formatCellValue` 的 `Date` 分支按工作簿的 1900 或 1904 日期系统还原序列值，再交给原有 SSF 单元格格式。直接日期与公式缓存日期共用该分支。现有的数值、文本和其他单元格类型各自沿用原有分支。

## 回归证据

- 在前端目录运行 `npm run test:spreadsheet-preview`。基线 `ca15f566e` 上新增用例 2 失败，原有用例 16 通过。修复后 18 项通过，覆盖上海时区下两种日期系统的普通日期、公式缓存日期和纯时间。
- 通过 WorkSwarm 0.2.9 前端的产物文件卡片打开同一份样例工作簿。Windows 10 22H2、Chrome 158、`Asia/Shanghai` 下，安装版和基线预览 Worker 均复现。替换为修复后的 Worker 后，预览与样例工作簿的两行时间一致。 [修复前](https://raw.gitcode.com/openJiuwen/jiuwenswarm/attachment/uploads/346a8b9e-a911-4ff2-96aa-a81de27a5393/workswarm-xlsx-preview-01_worker-before.png) · [修复后](https://raw.gitcode.com/openJiuwen/jiuwenswarm/attachment/uploads/75e95a0f-4026-4df5-8ec0-2c29971bfee6/workswarm-xlsx-preview-02_worker-after.png)
