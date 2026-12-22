---
author_note: 原稿正文及署名信息完整保留；结构化作者待核实，不在迁移时推断。
designs: null
author: null
files: []
type: F
title: 会话内长消息折叠设计方案
design_note: 历史原稿无已登记本仓 D 声明，保留未知状态；正文方案依据保持。
legacy_id: F_03_message-collapse
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；固定 Git 原稿见 migration_revision / migration_blob。
path_topic: message-collapse
path_date: '2026-12-05'
modules: []
id: F_20261205_message-collapse
migration_previous_sources:
- migration_source: jiuwenswarm/docs/features/F_03_message-collapse.md
  migration_revision: 334c7e38a8123a24ea4d74da7678aec4b58f1491
  migration_blob: 1e97e9c0fac8d9fa111a2b375fb593dda7f1aa1e
  migration_sha256: 10dd0ae4ebe7b4e5966a8fb3b61e16936a483f6b49a72a4f7630c3f3257db57c
migration_source: jiuwenswarm/docs/features/F_03_message-collapse.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: 1e97e9c0fac8d9fa111a2b375fb593dda7f1aa1e
migration_sha256: 10dd0ae4ebe7b4e5966a8fb3b61e16936a483f6b49a72a4f7630c3f3257db57c
---

# 会话内长消息折叠设计方案

## 1. 元信息

| 项 | 值 |
| --- | --- |
| 建档日期 | 2026-12-05 |
| 最近修订 | 2026-12-17（剥离同批合入的会话内搜索，仅保留折叠/展开） |
| 范围 | 前端 `jiuwenswarm/channels/web/frontend/src/components/ChatPanel/`（`CollapsibleMessage`、`MessageItem`、`MessageList`、`ChatPanel.css`）、`i18n/locales/{zh,en}.json`、`features/shareImageExport.{tsx,css}` 与历史预览 `FileViewer`；纯前端交互，无后端协议变更 |
| 方案成熟度 | 已确认 |
| 计划条目 | 无独立计划；本 feature 维护进度与验收依据 |
| 设计依据 | 需求评审-一期申报.md 需求 3；`MessageItem.tsx` |
| 关联 feature | 无 |
| 验证摘要 | 代码完成；`tsc`/`build` 通过；组件单测 `npm run test:collapsible-message` 5/5 通过；真实 UI 联调待浏览器人工 |
| Refs | #5242（消息折叠） |

## 2. 背景、目标与范围

### 2.1 背景与问题

用户输入过长时刷屏影响下次查看，希望长内容消息默认收起、可展开查看。前端基于 React 18 + TS + Tailwind + Vite，消息数据前端完整持有，属于纯前端交互改动。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 用户发送超长文本（>200 字） | 长文本完整展开刷屏 | 默认收起（6 行截断），点“展开”看全文，点“收起”收回 |
| 短消息（≤200 字） | 完整展示 | 不变（无折叠按钮） |

### 2.3 本次范围与非目标

- 本次包含：长用户消息气泡默认收起（6 行截断）与收起/展开切换；导出长图与历史文件预览等静态/只读场景禁用折叠，保持完整内容展示。
- 本次不包含：会话内搜索、消息编辑按钮、全局搜索及其他对话区交互改动。

## 3. 设计约束、假设与待决问题

- 已确认约束：纯前端，不改后端协议；复用现有 i18n（`chatUi.*`）；不动 `Message` 类型。
- 关键假设：以纯文本长度作为是否需要折叠的判定依据。

## 4. 总体方案与设计取舍

### 4.1 方案概览

新增 `CollapsibleMessage` 组件，包裹用户气泡文本；按 `length > 200` 判定是否可折叠，折叠态用 `-webkit-line-clamp: 6` 截断，按钮切换展开/收起。

```mermaid
flowchart TD
  A[MessageItem 用户气泡] --> B{displayContent.length > 200?}
  B -- 是 --> C[CollapsibleMessage<br/>默认收起 6 行]
  B -- 否 --> D[原样渲染]
  C --> E[展开/收起 按钮]
```

### 4.2 关键决策

#### D-01 折叠阈值 200 字符、截断 6 行

- 选择与依据：200 字符以上明显刷屏；6 行覆盖大多数视口高度。阈值常量化便于调整。
- 代价与成立条件：极宽视口下 6 行可能偏多，且按字符数判定不等于实际溢出——可接受，后续可按渲染高度判定。

### 4.3 替代方案与排除理由

| 候选 | 关键差异 | 拒绝原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 按渲染后 scrollHeight/clientHeight 判定 | 更贴合实际溢出 | 需额外测量与重排观察，复杂度更高 | 字符阈值误判明显时 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

- `CollapsibleMessage`：纯展示组件，自持 `expanded` state，按 `length` 判定折叠；`disableCollapse` 为真时直接渲染 children，不加 clamp、不渲染 toggle。
- `MessageItem`：用户气泡文本包裹 `CollapsibleMessage`，透传 `disableCollapse`。
- `MessageList` / `ChatTimelineList`：透传 `disableCollapse`。
- 静态/只读场景（`shareImageExport` 导出长图、`AgentPanel/FileViewer` 与 `WorkspacePanel/FileViewer` 历史预览）传入 `disableCollapse={true}`；导出样式额外兜底隐藏 toggle 并取消 line-clamp。
- I-1：折叠不改变 `displayContent` 内容，仅视觉截断。
- I-2：短消息与助手消息渲染不变。
- I-3：导出与历史预览不受折叠影响，长消息完整展示且无折叠按钮。

### 5.2 关键组件定义与说明

| 组件 / 所属模块 | 职责与边界 | 关键 props |
| --- | --- | --- |
| `CollapsibleMessage` / `ChatPanel/` | 折叠/展开长文本 | `length`、`children`、`className`、`testId`、`disableCollapse` |

### 5.3 接入点

- `MessageItem.tsx`：用户气泡 `isUser` 分支（原 `chat-text` div）替换为 `<CollapsibleMessage length={displayContent.length} className="chat-text" testId="chat-panel-message-text">`。
- `ChatPanel.css`：新增 `.chat-collapsible`、`.chat-collapsible__body--clamped`、`.chat-collapsible__toggle` 样式。
- `MessageList.tsx`：`MessageListProps` 与 `ChatTimelineListProps` 新增 `disableCollapse`，`MessageList` 透传给 `ChatTimelineList`，`ChatTimelineList` 渲染 `MessageItem` 时透传。
- `shareImageExport.tsx`、`AgentPanel/FileViewer.tsx`、`WorkspacePanel/FileViewer.tsx`：静态时间线传入 `disableCollapse={true}`。
- `shareImageExport.css`：`.share-image-document .chat-collapsible__body--clamped` 取消截断、`.share-image-document .chat-collapsible__toggle` 隐藏，作为静态导出兜底。

### 5.4 配置与能力控制

- 阈值常量：`CollapsibleMessage` 内 `COLLAPSE_THRESHOLD = 200`、`COLLAPSED_LINE_COUNT = 6`。
- i18n：`chatUi.collapse`/`expand`/`collapseLinesSuffix`（zh + en）。

### 5.5 正常执行流程

1. 长用户消息渲染：`MessageItem` 传 `length` 给 `CollapsibleMessage` → 截断显示 + “展开”按钮。
2. 点“展开”：`expanded=true` → 全文 + “收起”。
3. 点“收起”：恢复 6 行截断。

### 5.6 异常处理

- 长度不超过阈值：原样渲染，无折叠按钮。
- 非用户消息：不经过 `CollapsibleMessage`，渲染不变。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

| 实施项 | 模块 / 文件 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| I-01 | `CollapsibleMessage.tsx`（新） | 折叠组件 | 无 |
| I-02 | `MessageItem.tsx` | 用户气泡接入 `CollapsibleMessage` | I-01 |
| I-03 | `ChatPanel.css` | 折叠样式 | 无 |
| I-04 | `i18n/locales/{zh,en}.json` | `collapse`/`expand`/`collapseLinesSuffix` 文案 | 无 |
| I-05 | `MessageList.tsx`、`MessageItem.tsx` | `disableCollapse` 透传链 | I-01、I-02 |
| I-06 | `shareImageExport.tsx`、`AgentPanel/FileViewer.tsx`、`WorkspacePanel/FileViewer.tsx`、`shareImageExport.css` | 导出/历史预览禁用折叠 + 样式兜底 | I-05 |
| I-07 | `tests/collapsibleMessage.test.mjs`、`package.json` | 组件单测与 `test:collapsible-message` 脚本 | I-01、I-05 |

### 6.2 文档同步

- spec：无契约变化（前端内部交互）。
- 用户文档：折叠为自明交互，无需文档改动。

## 7. 验证设计、执行记录与结论

### 7.1 验证设计与通过条件

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| F03-V-01 | 超长用户消息（>200 字） | 渲染 MessageItem | 默认 6 行截断 + “展开”按钮 | 单测 / 真实 UI |
| F03-V-02 | 点展开/收起 | 切换 | 全文/截断切换正确 | 真实 UI |
| F03-V-03 | 短消息（≤200 字） | 渲染 | 无折叠按钮 | 单测 / 真实 UI |
| F03-V-04 | 导出长图 / 历史预览含 >200 字用户消息 | `disableCollapse` 渲染 | 完整展示且无折叠按钮/clamp | 单测 / 真实 UI |

### 7.2 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-05 / 类型检查 | 前端 Node + TS | `npx tsc --noEmit -p tsconfig.json` | 通过（exit 0） | 无 |
| 2026-12-05 / 生产构建 | 前端 Node + Vite | `npm run build` | 通过（exit 0；chunk 体积 warning 为既有） | 无 |
| 2026-12-17 / 剥离搜索后类型检查 | 前端 Node + TS | `npx tsc --noEmit` | 通过（exit 0） | 无 |
| 2026-12-18 / 组件单测 | 前端 Node + jsdom | `npm run test:collapsible-message` | 5/5 通过：长消息默认折叠、toggle 展开/收起、短消息无按钮、`disableCollapse` 原样渲染、MessageItem 接入断言 | 无 |
| 2026-12-18 / 类型检查 | 前端 Node + TS | `npx tsc --noEmit` | 通过（exit 0） | 无 |
| 2026-12-05 / F03-V-01..03 真实 UI | — | 浏览器操作 | 未执行 | 待浏览器人工联调 |

### 7.3 验证结论

- 已证明范围：代码完成；`tsc`/`build` 通过；组件单测 `npm run test:collapsible-message` 5/5 通过。
- 未覆盖：真实 UI 交互（折叠展开）需浏览器人工联调。
- 可支持的交付判断：代码完成且静态校验通过。

## 9. 风险与已知遗留

### 9.2 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 真实 UI 联调 | 待浏览器人工 | 折叠/展开实际交互未实测 | 硬刷新浏览器后发送 >200 字消息，验证默认 6 行截断 + 展开/收起，短消息无折叠按钮 |
| 按字符数判定折叠 | 沿用原实现 | 宽气泡下可能“有展开按钮但展开无变化”，短行文本可能超过 6 行却未折叠 | 后续可按渲染高度判定 |
