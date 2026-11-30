---
id: D-20261127-1722-a2ui-chart-catalog
title: A2UI 声明式 Chart Catalog 设计方案
slug: a2ui-chart-catalog
status: in-development
stage: active
author: liaoqiwang
author_email: liaoqiwang@huawei.com
reviewers: [user]
created: 2026-11-27
updated: 2026-11-27
domain: protocol
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/channels/web/frontend
  - scripts
  - tests
  - docs
tags: [a2ui, chart, echarts, data-binding]
scope: 扩展 A2UI 0.8 项目 Catalog 与 Web 渲染器，支持声明式折线图、横向柱状图和纵向柱状图；不改变传输消息、client event、默认开关或非 Web channel。
related: []
approved-date: 2026-11-27
type: D
files: []
---

# A2UI 声明式 Chart Catalog 设计方案

## 1. 设计定位与阅读说明

本文记录 A2UI Chart 的开发前协议、模块边界、兼容约束和验证计划。实际实现、设计偏差、执行结果与遗留由关联 feature 归档；长期有效契约由 spec 维护。

## 2. 背景、目标与范围

### 2.1 背景与问题

现有 A2UI 已支持布局、文本、图片和表单，但没有通用数据图表。经营分析、任务统计和资源监控只能退化为文字、表格、Mermaid 或静态图片，无法复用 A2UI 的 surface 数据绑定、主题和错误隔离。

已核实的实现约束包括：

- 服务端 `A2uiSchemaManager` 在客户端没有能力信息时默认选择第一个 Catalog，因此不能只并列注册 Basic 与 Chart 两份 Catalog。
- Chart 属于 `surfaceUpdate` 内的组件，不是第五种顶层消息。
- Web 当前 surface ErrorBoundary 同时使用消息哈希作为 React `key` 和 `resetKey`，会使 `dataModelUpdate` 重挂载整个 surface，阻断图表实例复用。
- 旧 Web 对未知组件静默返回空内容，不能据此宣称新旧前端天然兼容。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 模型生成销售趋势或产品比较 | 无声明式 Chart | 渲染 `line`、横向 `bar`、纵向 `column`，支持多系列和 tooltip/图例 |
| `series`、`categories` 或标题使用 path | 无 Chart 绑定 | 从所属 surface 数据模型解析，并随 `dataModelUpdate` 更新 |
| 连续更新同一 Chart | 不适用 | 保留实例，通过受控 `setOption` 更新，不整 surface 重挂载 |
| 空数据、非法数据或运行库失败 | 不适用 | 显示局部空态、明确错误或文本摘要，不影响同 surface 其他组件 |
| 历史恢复、多消息和多 surface | 无 Chart 恢复 | 复用原始消息与 namespace，恢复相同图表且数据互不串扰 |
| 分享长图包含异步 Chart | 通用等待机制不认识 Chart | 通过现有 pending/complete 协议等待首绘，空态和错误不阻塞导出 |
| A2UI 关闭或非 Web channel | 保持现状 | 不注入额外提示词，不改变既有输出与交互 |

### 2.3 本次范围与非目标

本次包含项目 Catalog、Chart Schema 和语义校验、prompt/repair/finalization 复用、文本降级、Web 渲染与生命周期、权威示例、资源打包、中英文文档及分层测试。

本次不包含原始 ECharts `option`、HTML、JavaScript、函数、可执行 `formatter`、`renderItem`、远程脚本、Chart 点击 action、独立图表开关、运行期 Catalog 能力协商、Markdown/Mermaid/ArtifactsPanel 改造、群聊 Markdown-only 分支扩展及非 Web channel 改动。

## 3. 设计约束、假设与待决问题

- 已确认约束：保持 A2UI 0.8 四类顶层消息、HTTP/WebSocket、client event、现有组件和默认开关不变；所有 Chart 输入按不可信数据处理。
- 技术选型：使用官方 `echarts`，优先评估并锁定 6.1.0，按需从 `echarts/core` 动态加载 CanvasRenderer；不使用 React wrapper，不增加 Vite manualChunks。
- 发布约束：Web 先、后端后配套发布；首阶段不承诺新旧前端混部。
- 验证前提：目标浏览器为 Chrome/Chromium 107+；若只有新版浏览器，必须明确 107 未实测。
- 待决问题：无阻塞实现的问题。依赖兼容、安全及 frozen 包结果在实施验证中据实记录。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```text
A2UI Chart JSON
  → Catalog JSON Schema + 应用层语义校验 / Web 数据路径解析
  → ChartViewModel
  → React Chart 组件
  → 白名单 ECharts option 适配层
  → 按需加载的 ECharts
```

服务端只注册一个“Basic + Chart”项目 Catalog，使正常 prompt、repair 和 finalization 共享相同契约。Web 先构造完全规范化的 ViewModel，再生成有限 option；模型输入不得直接进入 ECharts。

### 4.2 关键决策

#### D-01 合并项目 Catalog

- 选择：深拷贝 Basic Catalog provider 的加载结果，合并项目 Chart fragment，并设置稳定项目 `catalogId`。
- 依据：避免默认选择丢掉 Chart，也避免复制维护整份 Basic JSON 或修改 SDK。
- 代价：项目 Catalog ID 与 Basic 不同；首阶段通过配套发布处理，不扩张能力协商协议。

#### D-02 规范化 ViewModel 与白名单 option

- 选择：前端独立解析 literal/path、默认值、Array/Map/object 和运行时数据，再仅生成本设计允许的 option。
- 依据：同时满足动态绑定、安全、可测试性和后续 ECharts 升级隔离。
- 代价：首阶段不开放任意 ECharts 能力；新增能力需显式扩展契约和适配层。

#### D-03 实例复用与受控更新

- 选择：稳定 surface React key，消息哈希仅用于 ErrorBoundary reset；ECharts 实例保存在 ref，数据变化使用 `setOption(..., { replaceMerge: ['series'] })`。
- 依据：避免数据更新销毁 canvas、异步状态错挂和旧系列残留。
- 成立条件：卸载、输入代次和异常路径均有确定性清理。

#### D-04 复用分享 pending 协议

- 选择：Chart 首帧声明 `data-share-image-render-state="pending"`，首次绘制、空态或错误结束 pending。
- 依据：复用现有通用导出等待，不在 rasterizer 中耦合图表实现。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| 并列 Basic/Chart Catalog / D-01 | 少写合并代码 | 默认只选择第一份，Chart prompt 和校验不可靠 | SDK 默认选择语义改变且经兼容验证 |
| 透传 ECharts option / D-02 | 快速获得完整图表能力 | 违反声明式、安全和长期兼容边界 | 另有经确认的安全协议与隔离机制 |
| 每次更新重建实例 / D-03 | 简化 diff | 造成闪烁、额外开销和异步清理竞争 | 受控更新被证明无法满足契约 |
| 分享专用 Chart 等待器 / D-04 | 针对图表定制等待 | 与现有 pending 协议重复，增加跨模块耦合 | 通用协议无法表达必要状态 |

## 5. 详细设计

### 5.1 组件契约

Chart 只出现在 `surfaceUpdate` 的组件树中：

| 字段 | 契约 |
| --- | --- |
| `type` | 必填，`line` / `bar` / `column`；`bar` 横向，`column` 纵向 |
| `title` | 可选，`{ literalString }` 或 `{ path }` |
| `categories` | 必填，`{ literalArray: string[] }` 或 `{ path }` |
| `series` | 必填，`{ literalArray: Array<{ name: string, data: number[] }> }` 或 `{ path }` |
| `xAxis` / `yAxis` | 可选对象，仅开放 `show: boolean` 和支持 literal/path 的 `title` |
| `legend` | boolean 或 `{ show?: boolean, position?: 'top' | 'bottom' }`，默认显示、顶部 |
| `height` | 可选像素高度，默认 320，范围 200–640 |

空 `categories` 与空 `series` 为合法空态。非空系列的数据长度必须与 categories 一致；系列名非空且互不重复。缺失绑定、非法数据、长度不一致或超限均拒绝整个 Chart，不补点、不截断、不渲染部分结果。

统一限制：

- 每图最多 8 系列、2000 categories、每系列 2000 点、总点数 10000。
- title 最长 256 字符；category、系列名和轴标题最长 128 字符。
- 数值必须有限，排除 boolean，绝对值不超过 `1e15`。
- 后端校验字面量及当前响应可解析的 path；前端对每次运行时解析结果再次执行同等校验。

### 5.2 服务端责任

- 新增项目 Catalog provider 与 Chart Schema 资源，在 `A2UIProtocolSpec` 初始化时替换 Basic Catalog。
- `validate_a2ui_messages()` 先执行 SDK Schema 校验，再执行现有模板语义与新增 Chart 语义校验。
- prompt 仅增加简短 Chart 选择规则，完整字段由 Catalog 和权威示例提供；repair 使用同一 Catalog。
- 文本降级只输出有界标题、系列名和数据摘要，不生成可执行内容。
- 项目 Schema 和示例必须进入 wheel、sdist 与 frozen 资源收集，frozen verifier 检查选中 Catalog 同时包含 Basic 与 Chart。

### 5.3 Web 责任与状态

新增私有模块：

| 模块 | 责任 |
| --- | --- |
| `types.ts` | Chart 本地协议类型、规范化 ViewModel 和结果状态 |
| `chartViewModel.ts` | literal/path 解析、容器规范化、默认值、边界校验、空态和稳定签名 |
| `chartOption.ts` | 唯一 ViewModel → 白名单 ECharts option 适配器 |
| `chartRuntime.ts` | 单 Promise 动态 import、按需注册、失败清缓存和一次性模块注册 |
| `chartTheme.ts` | 语义 CSS token、受控调色板和有限主题监听 |
| `ChartWithDefaults.tsx` | loading/empty/error/ready、aria、实例生命周期和分享 readiness |

轻量 Chart 外壳在 `applyOverrides()` 注册，ECharts 仅在外壳内部异步加载。空态和非法输入不加载运行库。有效 ViewModel 在运行库失败时显示文本/表格摘要；非法输入只显示明确错误。

生命周期状态：

| 状态 | 进入条件 | 离开条件与资源处理 |
| --- | --- | --- |
| empty | 有效空数据 | 数据非空后进入 loading；无 ECharts 实例 |
| error | 非法数据、动态加载/init/setOption 失败 | 新有效输入或消息 reset 后重试；清理 observer 和实例 |
| loading | 非空有效数据等待运行库 | 代次有效且 init 成功后进入 ready；卸载或过期 Promise 不得修改状态 |
| ready | option 已提交 | 监听 finished 后完成分享 pending；更新复用实例，卸载幂等 dispose |

`ResizeObserver` 只 resize 当前实例。主题和 ViewModel 更新不得无意重建实例。禁用交互或导出时关闭动画、tooltip、legend selectedMode 和系列交互，且不产生后端 action。

根布局复用 `hostWeightStyle()`，处理 `min-width: 0`、受控高度、响应式、局部错误和中英文文案；提供 `role="img"`、可访问摘要和 `a2ui-chart-*` testid。

### 5.4 安全与隔离

- JSON Schema 禁止额外模型字段；语义层与 ViewModel 拒绝非法容器、非有限数值和超限数据。
- 所有标题、分类和系列名只作为文本进入受控 tooltip/aria，不使用 `dangerouslySetInnerHTML`。
- tooltip 使用固定 `richText`，禁止可执行 formatter；不开放 URL、HTML、脚本和图表事件绑定。
- namespace 只修改 surfaceId，不改数据路径；每个 surface 独立解析数据。
- ErrorBoundary 只隔离单个 surface；Chart 内部错误只降级当前组件。

### 5.5 历史与导出

历史恢复继续使用原始 A2UI content 和现有 messageId namespace，不新增持久化格式。分享导出复用 `waitForShareImageDocumentRendering()`；首帧 pending，首次 setOption 并完成绘制后 complete，empty/error 同样 complete，避免空白首绘和永久等待。

## 6. 影响面与实施设计

| 实施项 | 模块 / 文件或符号 | 修改内容 | 必要前置 / 验证产物 |
| --- | --- | --- | --- |
| I-01 | `server/runtime/a2ui/`、项目 resources | 项目 Catalog、Schema、语义校验、prompt、文本摘要和示例 | Schema/validator/prompt/finalization 测试 |
| I-02 | `frontend/src/features/a2ui/` | ViewModel、option、runtime、React 生命周期、registry、稳定 key、interaction context | Node/jsdom 测试和真实浏览器 fixture |
| I-03 | `package.json`、lock、样式、i18n | ECharts 依赖、异步 chunk、主题与中英文文案 | 构建、首屏网络与 bundle 记录 |
| I-04 | `pyproject.toml`、`MANIFEST.in`、`scripts/` | 项目资源打包和 frozen verifier | wheel/sdist 检查，frozen 按环境执行 |
| I-05 | tests、docs、specs、features | 协议、恢复、导出、安全、性能、回归和长期文档 | 验证矩阵、实际结果与未覆盖项 |

## 7. 兼容与迁移

- 已有 A2UI 消息、持久化 history、transport 和 client event 不变。
- Web 先发布并具备 Chart renderer 后，后端再开始生成 Chart；不声称旧 Web 能显示新组件。
- A2UI disabled 和非 Web channel 不注入 Chart prompt，不回退改变原有文本行为。
- 回退后端可停止生成 Chart；已持久化 Chart 消息仍需由配套 Web 读取，旧 Web 的未知组件空内容属于明确兼容限制。

## 8. 验证设计与通过条件

| 验证 ID | 场景 / 输入 | 验证入口 | 预期结果 / 通过条件 | 层级与环境 |
| --- | --- | --- | --- | --- |
| CHART-V-01 | 三类 Chart、literal/path、多系列 | pytest Schema/validator/prompt/system tests | 合法消息通过，同一 Catalog 贯穿 prompt/repair/finalization | Python 单元与内存系统测试 |
| CHART-V-02 | 长度不一、重复名、NaN/Infinity/boolean、超限、坏 path | pytest 与 ViewModel 测试 | 拒绝当前 Chart，不截断、不补点、不影响其他组件 | 前后端边界测试 |
| CHART-V-03 | repair、timeout、混合文本、split tag、无效 JSON、多成员 | finalizer/response/Team/system tests | 复用既有修复与文本降级，不跨成员或 surface 串扰 | Python 测试 |
| CHART-V-04 | 连续 dataModelUpdate、deleteSurface、快速卸载、resize | jsdom fake runtime + 真实浏览器 | 同一挂载只 init 一次，更新 replaceMerge series，无晚到写入和泄漏 | Web 自动化 |
| CHART-V-05 | 历史、多 surface、namespace、空态、局部错误 | Node 与真实浏览器 fixture | 恢复一致、数据隔离、错误局部化 | Web 自动化 |
| CHART-V-06 | 恶意标题/标签、原始 option/HTML/URL | Schema、ViewModel、浏览器测试 | 无脚本执行、无任意 DOM/远程请求，模型字段不透传 | 安全测试 |
| CHART-V-07 | 主题、中英文、长标签、负数、全零、图例、tooltip、响应式 | 真实 Chrome fixture | 文本和图形正确，交互不派发 action，aria 可读 | 本机 Chrome |
| CHART-V-08 | 100/1000/10000 总点和超限输入 | 真实浏览器性能记录 | 记录首绘、更新、长任务和内存；超限拒绝且页面可操作 | 本机 Chrome，非通用 SLA |
| CHART-V-09 | 分享长图含 ready/empty/error Chart | 浏览器导出与 Electron 集成 | ready canvas 非空且正确；所有状态结束 pending | 本机浏览器/Electron |
| CHART-V-10 | 未使用 Chart 的首屏和 Chart 页面 | Vite build + 网络检查 | ECharts 独立异步 chunk，首屏不请求；记录主包/chunk/gzip | 构建产物 |
| CHART-V-11 | 禁用 A2UI、非 Web、Markdown/Mermaid/表格等既有路径 | 既有回归套件 | 行为不变 | 既有自动化 |
| CHART-V-12 | wheel/sdist/frozen 与完整调试服务 | build、资源检查、frozen verifier、restart-debug | 项目资源可加载，真实构建产物 smoke 正常 | 本机；未执行项明确记录 |
| CHART-V-13 | Chrome/Chromium 107 核心场景 | 指定旧版本浏览器套件 | 核心用例通过并记录版本 | 若环境缺失则标未覆盖，不用新版替代声明 |

jsdom 不证明 canvas 像素，内存 system test 不证明真实模型/Gateway/浏览器端到端；真实模型对话、frozen 和 Chrome 107 仅按实际执行结果记录。

## 9. 设计风险与已知限制

| 风险 / 触发条件 | 影响 | 应对措施 | 核实方式 |
| --- | --- | --- | --- |
| ECharts 目标版本不满足 Chrome 107 或依赖审查 | 技术选型需调整 | 安装前核对官方包；必要时选择经审查兼容版本，不静默改变协议 | 包元数据、构建和浏览器验证 |
| 动态导入晚于卸载或新输入 | 错误挂载、状态污染 | generation/cancelled 防护，统一 cleanup | 可控 Promise 与快速切换测试 |
| 新旧前端混部 | 旧端 Chart 空白 | 明确 Web 先、后端后的发布要求 | 发布文档与真实版本核对 |
| 大点集影响主线程 | 交互卡顿或内存上涨 | 总量上限、按测数据记录，不截断伪造结果 | 100/1000/10000 点浏览器测量 |

已知限制：首阶段只有三种笛卡尔图，无点级 null、数值字符串、点击 action、原始 option 或运行期能力协商；10,000 点是接受上限，不是无条件性能 SLA。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-11-27 | user | Chart 协议、安全边界、ECharts 选型、生命周期、兼容发布与验证矩阵 | approved | 用户批准完整实施计划，按该方案进入开发；ECharts 版本兼容和实际验证结果仍须据实记录。 |

## 11. 参考与交接

- 关联设计：无；这是独立新决策，不替代既有 A2UI 消息或渲染契约。
- 开发交接：按 CHART-V-01 至 CHART-V-13 实施；先冻结 Schema/示例，再完成服务端和 Web，最后同步 spec、用户文档与 feature。
- 关联实施归档：尚无。
