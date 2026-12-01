---
id: D-20261130-1537-a2ui-chart-phase2
title: A2UI Chart 第二阶段设计方案（类型扩展、数据增强与群聊降级）
slug: a2ui-chart-phase2
status: approved
stage: proposals
author: liaoqiwang
author_email: liaoqiwang@huawei.com
reviewers: [user]
created: 2026-11-30
updated: 2026-11-30
domain: protocol
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/agents
  - jiuwenswarm/channels/web/frontend
  - tests
  - docs
tags: [a2ui, chart, echarts]
scope: A2UI Chart 第二阶段——扩展现有 Chart 契约，新增 pie/scatter/area 类型与 stacked 修饰符，支持点级 null 与数值字符串，群聊分支增加显式 skip 与有界降级。
related: [D-20261127-1722-a2ui-chart-catalog]
approved-date: 2026-11-30
type: D
files: []
---

# A2UI Chart 第二阶段设计方案

## 1. 设计定位与阅读说明

本文记录 A2UI Chart 第二阶段的开发前方案、取舍与确认结论。一阶段方案见 D-20261127-1722-a2ui-chart-catalog；长期有效契约由 S_03_a2ui-chart-component 维护；实施结果与偏差由后续 F 文档归档。

评审记录：2026-11-30 经计划评审通过（类型扩展、数据能力增强、工程与兼容增强三主线，不含图表点击 action）。同日实现启动前，用户明确决策：当前版本尚未对客户发布，不存在新旧版本兼容负担，**取消运行期 Catalog 能力协商与 v1/v2 双 catalog 设计**，直接扩展现有单一 Chart 契约，不写兼容性代码。本文按该决策修订。

## 2. 背景与目标

一阶段（develop@393f4919f）交付 line/bar/column 三类型，并在契约中显式排除饼图、散点图、点级 null、数值字符串。二阶段目标：

1. **类型扩展**：pie、scatter、area 与 stacked 修饰符（需求文档 A2UI_CHART_FEATURE_REQUEST.md 点名饼图、散点图为后续方向）。
2. **数据能力增强**：点级 null（断线/缺柱）、数值字符串归一。
3. **群聊分支**：显式 skip + 有界降级（原"工程与兼容增强"中的能力协商部分经上述决策取消）。

## 3. 契约设计

### 3.1 新类型与修饰符

| 类型 | 数据形状 | 关键规则 |
| --- | --- | --- |
| `pie` | 复用 categories（切片标签）+ 恰好 1 个 series（0 个为合法空态），等长 | 拒绝 null；接受数值字符串；xAxis/yAxis 允许出现但忽略；stacked=true 拒绝 |
| `scatter` | data 元素为 `[x, y]` 二元对；categories 必须为可解析的空数组 | 拒绝 null；系列间不要求等长；stacked=true 拒绝 |
| `area` | 与 line 完全相同 | 支持 stacked |
| `stacked: boolean` | 顶层修饰符，默认 false，仅 bar/column/area | line/pie/scatter 上 stacked=true 拒绝（显式 false 允许）；前端固定 `stack: 'a2ui-total'`，不开放分组名 |

校验分派总表：

| 规则 | line/bar/column/area | pie | scatter |
| --- | --- | --- | --- |
| categories | string[] ≤2000 | 同左 | 必须为空数组 |
| series 数 | ≤8 | 0（空态）或恰好 1 | ≤8 |
| 点形状 | number / 数值字符串 / null | number / 数值字符串 | [num,num] 对 |
| 长度匹配 | 每系列 == categories 数 | series[0] == categories 数 | 无 |

### 3.2 点级 null 语义

line/area 断线（不输出 `connectNulls`）、bar/column 缺柱、stacked 位置不贡献高度；pie/scatter 拒绝 null。null 占位计入点数 limits。空态判定改为"无可绘制点"：全 null 系列为合法空态，不加载 ECharts。

### 3.3 数值字符串归一（前后端严格同界）

接受正则（S_03 登记为唯一事实源，两侧测试逐字共用同一 case 表）：

```text
^[+-]?([0-9]+(\.[0-9]+)?|\.[0-9]+)([eE][+-]?[0-9]+)?$
```

整串匹配、无空白填充；接受 `"123"`、`"-1.5"`、`".5"`、`"1e3"`、`"+2.5E-2"`；拒绝空串、带空白串、十六进制、下划线/千分位、`Infinity`/`NaN`（任意大小写）、非 ASCII 数字（Python `\d` 会匹配全角数字而 JS 不会，统一用 `[0-9]` 消除分歧）、含杂质串、超长（>32 字符）及解析后非有限或 |v|>1e15 的串。bool 仍拒绝。归一发生在前端 ViewModel（ECharts 只见 number|null）；后端只校验不改写消息。

## 4. 群聊分支：显式 skip + 有界降级

完整 A2UI 渲染需在群聊链路重建 prompt 注入、finalizer、流式缓冲、surface 状态与历史回放语义，体量接近独立特性，列为后续候选。本期：

1. 实现时先验证群聊 member 调用是否现状已注入 A2UI prompt（风险点：`group_org_bootstrap.py` L2313 channel 回退为 "web"）。
2. 群聊 member 调用入口显式注入 `JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY`，使"群聊不出 A2UI"成为契约而非巧合；若现状已注入则属行为修复，F 文档明示。
3. `group_service.py` 消息持久化/广播点对 member content 过 `format_content_for_channel(content, "group")`，落库与回放均为有界文本摘要。
4. 前端 `GroupMessageContent.tsx` 保持 Markdown-only 不变。

## 5. 非目标与已放弃方案

- 图表点击 action、原始 ECharts option、可执行 formatter、HTML/远程脚本：维持一阶段安全边界。
- **运行期 Catalog 能力协商、v1/v2 双 catalog**：2026-11-30 用户决策取消——版本未发布、无兼容负担，避免过度设计。若未来出现新旧前端混部需求，可再按需引入。
- donut 变体、name/value 对切片结构、时间轴 categories：契约面扩张与价值不成比例。
- 群聊完整 A2UI 渲染：列为后续候选。

## 6. 验证计划

- 翻转用例：validator 的数值字符串拒绝用例、三类型参数化（扩为五+scatter 单列）、pie 作为未知类型的拒绝用例（改用 radar）；前端 pie 拒绝用例翻转。
- 新增：六类型校验全套（pie 单系列/null 拒绝/scatter 空 categories/[x,y] 形状/stacked 分派/数值字符串边界矩阵/null 计入上限）、path 绑定下数值字符串与 null、群聊 skip 与落库摘要。
- 回归入口：`tests/unit_tests/a2ui`、`test:a2ui-chart`、`test:share-image`、Electron 分享集成、interaction-guards、生产构建（单异步 chunk）、真实浏览器套件（含类型热切换像素断言）、wheel/sdist 与 frozen verifier。
- 风险：类型热切换（pie 无轴/scatter 双 value 轴）的 replaceMerge 残留需 e2e 像素实证；数值字符串规则跨语言 parity 由同一 case 表保证；群聊 skip 若改变现状行为属修复性质，F 文档明示。
