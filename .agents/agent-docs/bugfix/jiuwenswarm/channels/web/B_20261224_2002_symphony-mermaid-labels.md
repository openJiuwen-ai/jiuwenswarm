---
id: B_20261224_2002_symphony-mermaid-labels
title: 编排流程图遇到带引号的节点标签时回退为源码
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/features/tool-events/toolEventNormalizer.ts
  - jiuwenswarm/channels/web/frontend/tests/toolEventNormalizer.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 修复既有编排工具结果的前端展示，沿用 planned_graph 数据格式，无独立设计。
---

# 编排流程图遇到带引号的节点标签时回退为源码

## 现象与根因

从 `a8b54e0305` 开始，前端用 `JSON.stringify` 将节点标签写入 Mermaid 圆角节点。
当任务要求打印 `"hello from symphony"` 时，Mermaid 11.15.0 把反斜杠后的双引号当作标签结束符，
报 `got 'STR'`，界面回退显示源码。单独移除字体配置仍能复现。

## 修复决策

在 `plannedGraphToMermaid` 内处理显示文本，保留原始工具结果、节点标识和连线。
普通标签沿用短语法。含特殊字符的标签采用圆角节点属性和文本模式，通过 YAML 的 Unicode 转义推迟解码，
避免引号、反引号、实体、指令及方向声明被提前解析。尖括号和与号按 SVG 文本渲染规则编码。
直接替换成 `#quot;` 虽能通过解析，但在当前 `htmlLabels: false` 配置下会显示实体名称。

换行和控制字符折叠为空格，空白标签回退到节点 ID。Mermaid 会把路径中的字面量 `\n` 和 `\N` 当换行，
故仅在图中插入 U+2060 防止拆行。从 SVG 复制此类路径时可能带有该不可见字符。

## 回归证据

基于 `fd468ae658` 工作树，Node 25.3.0、Mermaid 11.15.0。原实现未通过带引号任务等六组用例。
修复后在前端目录运行以下测试。

- `npm run test:tool-event-normalizer` 通过 30 项。使用项目渲染器生成 SVG，JSDOM 仅模拟尺寸，校验文本、节点与边数。
- `npm run test:tool-group-display` 通过 12 项。另用带引号任务核对历史回放与实时事件生成相同的图。
- `npm run test:markdown-renderer` 通过 37 项。无头 Chrome 通过 Markdown 组件加载原例、实体、伪指令、方向声明、Windows 路径，五例均渲染单节点，忽略折行空白及 U+2060 后文本一致。

快进到上游 `b4966783d9` 后重跑同三组测试，分别通过 30、15、37 项，历史回放与实时事件输出仍然一致。
在 `releases/0.2.12` 基线 `fab8d97bf8` 回合 [#9026](https://gitcode.com/openJiuwen/jiuwenswarm/issues/9026) 的修复，重跑上述三组测试，分别通过 30、12、37 项。
未运行完整桌面会话。升级 Mermaid 或调整标签渲染配置时需复验 SVG 文本和结构。

下图在同一 Chrome 测试页中通过 MarkdownRenderer 分别加载 develop 基线和修复版本生成的单节点流程图。

![带引号节点修复前后的渲染结果](B_20261224_2002_symphony-mermaid-labels.png)
