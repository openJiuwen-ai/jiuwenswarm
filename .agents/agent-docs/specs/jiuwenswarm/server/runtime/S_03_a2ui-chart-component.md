---
id: S_03_a2ui-chart-component
title: A2UI Chart 组件契约
type: S
author: liaoqiwang
author_email: liaoqiwang@huawei.com
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/a2ui/project_catalog.py
  - jiuwenswarm/server/runtime/a2ui/protocol.py
  - jiuwenswarm/server/runtime/a2ui/validator.py
  - jiuwenswarm/server/runtime/resources/a2ui/chart_catalog.json
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartViewModel.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartOption.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartRuntime.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartEcharts.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartTheme.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/ChartWithDefaults.tsx
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/A2UIMessageContent.tsx
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/a2ui.css
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/rendererRegistry.tsx
  - jiuwenswarm/channels/web/frontend/src/features/shareImageExport.tsx
---

# A2UI Chart 组件契约

最近修订日期：2026-11-30。

## 1. 范围与事实源

本契约适用于 A2UI 0.8 项目 Catalog 中的 `Chart` 及 Web renderer。Chart 是 `surfaceUpdate` 组件，不是新的顶层消息；不改变 `beginRendering`、`surfaceUpdate`、`dataModelUpdate`、`deleteSurface`、transport 或 client event。

机器可读结构定义位于 `jiuwenswarm/server/runtime/resources/a2ui/chart_catalog.json`。服务端通过单一“Basic + Chart”项目 Catalog 提供 prompt、校验和 repair，不能并列注册后依赖客户端能力信息选择 Chart。

本契约不管 Markdown/Mermaid、ArtifactsPanel 文件预览、非 Web channel 或运行期 Catalog 能力协商。

## 2. 组件数据契约

| 字段 | 类型 / 默认值 | 约束与语义 |
| --- | --- | --- |
| `type` | 必填 string | `line` 折线图、`bar` 横向柱状图、`column` 纵向柱状图、`pie` 饼图、`scatter` 散点图、`area` 面积图 |
| `title` | 可选 value spec | 仅 `{ literalString }` 或 `{ path }`，解析结果为 string，最长 256 字符 |
| `categories` | 必填 value spec | 仅 `{ literalArray: string[] }` 或 `{ path }`，最多 2000 项，每项最长 128 字符；scatter 必须解析为空数组 |
| `series` | 必填 value spec | 仅 `{ literalArray: Series[] }` 或 `{ path }`，最多 8 个系列；pie 必须恰好 1 个系列（0 个为合法空态） |
| `stacked` | 可选 boolean，默认 false | 仅 `bar`/`column`/`area` 支持；`line`/`pie`/`scatter` 上 `stacked: true` 非法（显式 false 合法） |
| `xAxis` / `yAxis` | 可选 object | 仅 `show: boolean` 和支持 literal/path 的 `title`；轴标题最长 128 字符；pie 忽略轴配置 |
| `legend` | 可选 boolean/object，默认 `{ show: true, position: "top" }` | object 仅允许 `show` 和 `position`；position 为 `top` 或 `bottom` |
| `height` | 可选 integer，默认 320 | 像素高度，范围 200–640 |

`Series` 仅含：

- `name`：必填、非空且在同一 Chart 内唯一的 string，最长 128 字符；
- `data`：必填数组，最多 2000 点。line/bar/column/area/pie 的点为有限 number、数值字符串或 null（pie 不允许 null），长度必须等于 categories 数量；scatter 的点为 `[x, y]` 二元数组（元素为有限 number 或数值字符串，不允许 null），系列间长度独立、与 categories 无关。

每个 value spec 必须且只能包含一种来源。字面量和 path 不得同时出现；path 必须能在所属 surface 数据模型中解析为所需类型。运行库后续每次解析都重新执行相同校验，不能因初次消息已通过后端校验而放宽。

A2UI `valueMap` 数组使用连续 `"0"` 到 `"n-1"` 数字键。前端兼容 Array、Map 和数字键普通对象；普通非空 object 不能冒充数组。按数组字段解析的空 Map/空对象表示空数组。scatter 点对自身也可经 valueMap 编码，按同一数组归一规则解析。

数值必须是有限 number，排除 boolean，绝对值不得超过 `1e15`。数值字符串是二阶段起接受的点表示，前后端唯一事实源为正则 `^[+-]?([0-9]+(\.[0-9]+)?|\.[0-9]+)([eE][+-]?[0-9]+)?$`：整串匹配、不做空白填充，最长 32 字符，解析后必须有限且绝对值不超限；正则使用 `[0-9]` 而非 `\d`，因为 Python `re` 的 `\d` 匹配全角数字而 JavaScript 不匹配，两侧必须对同一输入集一致。归一只发生在前端 ViewModel（ECharts 只看到 number 或 null）；后端只校验不改写消息。

点级 null 仅 line/bar/column/area 接受：line/area 渲染为断线，bar/column 渲染为缺柱，stacked 位置不贡献高度；null 占位计入点数上限。总点数不得超过 10000。没有任何可绘制数据点（空 categories、零系列、全部空数据系列或全 null 系列）是合法空态；非空系列不得补点、截断或接受长度不一致。文本长度按 Unicode 码点计数，与后端 Python `len` 和 JSON Schema `maxLength` 一致，前端不得按 UTF-16 code units 误拒。

## 3. 不变量

1. **I-1 单一 Catalog：** 默认选中的项目 Catalog 同时包含 Basic 组件和 `Chart`；正常 prompt、repair prompt、finalization 和权威示例使用同一结构定义。
2. **I-2 前后端同界：** 后端与 Web 对类型、文本长度、系列数（含 pie 恰好一个系列）、分类数（含 scatter 空 categories）、单系列点数、总点数、有限数值、数值字符串正则、null 可用类型、stacked 类型分派、重复系列名和跨字段长度执行同等限制；非法输入拒绝整个当前 Chart。
3. **I-3 白名单适配：** 只有规范化 `ChartViewModel` 能进入 ECharts option 适配器。模型不能提供原始 option、额外样式、函数、可执行 formatter、renderItem、HTML、URL 或事件处理。
4. **I-4 surface 隔离：** path 只从所属 surface 数据模型解析；messageId namespace 不改变 path，也不能让不同消息或 surface 共用数据。
5. **I-5 实例复用：** 等价 ViewModel 和无关 surface 更新不得重复 `setOption`；真实数据变化在同一挂载周期复用实例，并 replace-merge `series`、`xAxis`、`yAxis`、`legend`、`title` 五个组件族，删除标题、移动图例或切换图表类型/轴方向不得残留旧组件配置。
6. **I-6 异步清理：** 卸载、deleteSurface、输入过期和错误边界接管后，晚到的动态 import 不得初始化实例或更新状态；observer、事件监听和实例必须对称释放，dispose 幂等。
7. **I-7 局部失败：** 空态和非法数据不加载 ECharts；非法数据只显示当前 Chart 错误，有效数据的运行库失败可显示有界文本/表格摘要，不能导致整页失败。
8. **I-8 导出完成：** Chart 首帧声明分享 pending；首次有效绘制、empty 或 error 后必须结束 pending。更新或失败重试期间重新等待，不能沿用上次完成状态。运行库未发出完成事件、或动态加载始终未返回时，以当前代次的 2000ms 有界兜底结束等待；兜底计时器在加载开始前安装，下一次更新、错误或 dispose 必须清理该计时器。
9. **I-9 Web-only：** A2UI disabled 和非 Web channel 不注入 Chart prompt，不加载 Chart runtime，也不改变既有文本/Markdown 链路。

## 4. 校验与错误语义

后端先执行 SDK JSON Schema 和完整性校验，再执行模板与 Chart 应用语义校验。schema 负责字段结构、枚举和静态上限；语义校验负责有限数值、重复名称、总点数、跨字段长度和当前响应中的绑定值。

以下情况均视为当前 Chart 非法：必填字段缺失、未知字段、未知类型、同一 value spec 多来源或无来源、坏 path、错误绑定类型、非法数值、重复或空系列名、长度不一致及任何超限。后端通过既有 validation/repair/finalization 失败路径处理；Web 显示局部错误，不渲染部分“看似正确”的图。

repair、timeout 或文本降级中的 Chart 摘要必须有界，只包含文本标题、绑定说明、系列名和有界数据预览，不生成可执行内容。

## 5. 渲染与资源生命周期

| 状态 | 进入条件 | 行为与资源 |
| --- | --- | --- |
| `empty` | 有效空数据 | 显示空态，不初始化 ECharts，分享状态 complete |
| `error` | 非法数据 | 显示局部错误，不初始化 ECharts，分享状态 complete |
| `loading` | 非空有效数据等待运行库或本次更新 | 首帧 pending；异步代次失效后不得提交结果 |
| `ready` | 当前 option 已提交且实例有效 | 使用同实例 resize/update；绘制完成后分享 complete |
| `summary` | 有效数据但加载、init 或 setOption 失败 | 显示有界摘要，清理不再有效的实例，分享 complete |

ECharts 通过单 Promise 动态加载，失败后清除缓存以允许重试；动态入口 `chartEcharts.ts` 内使用静态命名导入，只注册 LineChart、BarChart、PieChart、ScatterChart、Grid、Title、Tooltip、Legend 和 CanvasRenderer，以便生产构建 tree-shake 并生成独立异步 chunk。`line`/`area` 映射 LineChart（area 附加 `areaStyle`），`bar`/`column` 共用 BarChart 并交换 category/value 轴，`pie` 映射 PieChart（无轴、tooltip 按 item 触发、切片取 categories 标签），`scatter` 映射 ScatterChart（双 value 轴）。pie 在复用实例上仍下发 `show: false` 的轴组件，保证从直角坐标类型热切换后旧轴不残留。stacked 映射为固定 `stack: 'a2ui-total'`，契约不开放分组名。

禁用交互、只读或导出时关闭动画、tooltip、legend selectedMode 和系列交互。tooltip 使用固定 richText；tooltip 与图例操作不派发后端 action。

React surface key 必须跨 `dataModelUpdate` 稳定；消息哈希只用于清理既有 ErrorBoundary 错误状态，不得重挂载整个 surface。

## 6. 安全、历史与分享

- 标题、分类、系列名和轴标题只作为文本处理；React 摘要不得使用 `dangerouslySetInnerHTML`。
- 不开放远程脚本、危险 URL、原始 HTML、图表点击 action 或模型提供的事件回调。
- 历史恢复使用原始 A2UI content 和现有 namespace，不新增持久化格式。
- 分享长图复用 `data-share-image-render-state` 通用等待协议，不把 ECharts 生命周期耦合进 rasterizer。
- 分享样式快照遇到 A2UI SDK 的 `all: revert` 时，必须展开为对应元素的实际 computed properties，不能直接跳过或拒绝整个导出。
- 含 Chart 的 chat bubble wrapper 使用受控全宽规则，避免 flex 行因 canvas 无固有 inline size 而收缩；该规则不改变其他 Markdown 消息。
- 根节点提供 `role="img"`、可访问名称/摘要和稳定 testid；可见及无障碍文案维护中英文资源。

## 7. 适用限制与兼容性

不支持 donut 变体、name/value 对切片结构、时间轴 categories、原始 ECharts option、可执行 formatter、图表点击 action 或运行期 Catalog 能力协商（版本未对客户发布，无新旧兼容负担；二阶段按用户决策取消 v1/v2 双 catalog 设计，直接扩展单一 Catalog）。10000 点是接受上限，不是无条件性能 SLA。

群聊 channel 只渲染 Markdown：群成员在团队装配期被钉住 skip_a2ui（不注入 A2UI prompt），消息发布点把残留的 A2UI 载荷降级为有界文本摘要；群聊完整 A2UI 渲染列为后续候选。

发布采用 Web 先、后端后配套顺序。旧 Web 可能把未知 Chart 渲染为空内容，不承诺新旧前端混部。既有 A2UI 消息、组件、默认开关和非 Web 行为保持兼容。

## 8. 关联依据与验证索引

- 设计：[D-20261127-1722-a2ui-chart-catalog](../../../../designs/active/D-20261127-1722-a2ui-chart-catalog/design.md)（一阶段）、[D-20261130-1537-a2ui-chart-phase2](../../../../designs/proposals/D-20261130-1537-a2ui-chart-phase2/design.md)（二阶段：类型扩展、null 与数值字符串、群聊降级）。
- 权威示例：`jiuwenswarm/server/runtime/resources/a2ui/examples/0.8/`。
- 后端检查入口：`tests/unit_tests/a2ui/`、`tests/system_tests/test_a2ui_system_flow.py`。
- Web 检查入口：`npm run test:a2ui-chart`、受影响 A2UI/i18n/分享回归、生产构建及 `uv run python tests/ui_e2e/a2ui_chart_report.py --report-dir .local/a2ui-chart/browser` 真实浏览器 fixture。
- 分享桌面检查入口：`tests/electron/share_image_export.integration.cjs`。
- 打包检查入口：wheel/sdist 资源检查和 frozen 环境 `scripts/verify_a2ui_bundle.py`。

验证结果、实际浏览器版本和未覆盖项由关联 feature 记录；测试入口存在本身不表示已通过。
