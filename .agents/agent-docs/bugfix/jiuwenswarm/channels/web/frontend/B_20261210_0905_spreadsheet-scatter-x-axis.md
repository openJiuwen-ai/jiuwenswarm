---
id: B_20261210_0905_spreadsheet-scatter-x-axis
title: 工作簿预览把散点图的 X 值画成等距分类
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules: [jiuwenswarm/channels/web/frontend]
files:
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/SpreadsheetPreview.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/spreadsheetPreviewModel.ts
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/spreadsheetWorkbookParser.ts
  - jiuwenswarm/channels/web/frontend/tests/spreadsheetPreview.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/fixtures/scatter-x-values.xlsx
designs: []
design_note: 沿用工作簿预览对已有散点图的支持，按文件记录的坐标和绘图样式还原数据。
---

# 工作簿预览把散点图的 X 值画成等距分类

在 Web 产物面板打开包含 XY 散点图的 Excel 工作簿。对于三组数据 (0, 2)、(1, 4)、(100, 6)，前两个点应该靠得很近，第二段水平距离是第一段的 99 倍。原预览按行号分配等宽空间，还会为仅标记的系列画出折线。如果同一行只有 X 或 Y，单元格引用各自跳过空值后，两个系列甚至可能把不同行的坐标配在一起。

预览现在保留引用区域内各行的位置，仅绘制两个坐标均有效的数值对。各系列使用自己的 X 值和共同的横轴范围。系列是否绘制标记或连线由工作簿中的散点图样式和系列设置决定。

下图显示同一份工作簿在修复前（左）和修复后（右）的实际图表输出。

![仅标记的散点图在预览修复前等距且多出一点，修复后按数值间距显示三个点](B_20261210_0905_spreadsheet-scatter-x-axis.png)

日期横轴按工作簿采用的 1900 或 1904 日期系统换算坐标，刻度按日期格式显示。只有文本标签的系列保留原行序号和间距，全空的 X 引用不产生额外的点。

前端目录运行 `npm run test:spreadsheet-preview`。用例读取同一份 XLSX 文件，经过工作簿解析器和真实绘图组件，验证横向间距、仅标记系列、各系列各自的 X 区域以及引用范围内的空单元格。第二张数值散点图验证了相同的 (1, 4) 在两个系列中落到同一位置。日期测试比较了工作表直接引用和图表缓存，并覆盖两个日期系统。
