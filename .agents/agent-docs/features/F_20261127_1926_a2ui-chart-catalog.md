---
id: F_20261127_1926_a2ui-chart-catalog
title: A2UI 声明式 Chart Catalog 与 Web 渲染器实施记录
type: F
author: liaoqiwang
author_email: liaoqiwang@huawei.com
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/channels/web/frontend
  - scripts
  - tests
  - docs
files:
  - jiuwenswarm/server/runtime/a2ui/project_catalog.py
  - jiuwenswarm/server/runtime/a2ui/protocol.py
  - jiuwenswarm/server/runtime/a2ui/validator.py
  - jiuwenswarm/server/runtime/a2ui/text_formatter.py
  - jiuwenswarm/server/runtime/resources/a2ui/chart_catalog.json
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartViewModel.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartOption.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartRuntime.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartEcharts.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/chartTheme.ts
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/chart/ChartWithDefaults.tsx
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/A2UIMessageContent.tsx
  - jiuwenswarm/channels/web/frontend/src/features/shareImageExport.tsx
  - tests/ui_e2e/a2ui_chart_report.py
  - tests/electron/share_image_export.integration.cjs
  - jiuwenswarm/channels/web/frontend/scripts/test-a2ui-interaction-guards.mjs
  - jiuwenswarm/channels/web/frontend/tests/shareImageUpload.test.mjs
  - docs/zh/A2UI.md
  - docs/en/A2UI.md
designs:
  - D-20261127-1722-a2ui-chart-catalog
---

# A2UI 声明式 Chart Catalog 与 Web 渲染器实施记录

日期：2026-11-27；最终复核：2026-11-30。

## 1. 实际交付范围

在 A2UI 0.8 `surfaceUpdate` 中新增 `Chart`，支持 `line`、横向 `bar`、纵向 `column`、多系列、标题、categories、坐标轴标题与显隐、图例、200–640px 受控高度、literal/path 数据绑定和 `dataModelUpdate`。没有增加第五种顶层消息、HTTP/WebSocket 接口、client event 或独立默认开关，也没有修改非 Web channel、Markdown/Mermaid 或 ArtifactsPanel。

长期字段、安全边界和生命周期不变量见 `S_03_a2ui-chart-component`；本文只记录实现取舍、验证证据和未覆盖项。

## 2. 后端与协议实现

- `project_catalog.py` 深拷贝 SDK BasicCatalog provider 结果，只合并项目 `Chart` fragment，并设置稳定项目 Catalog ID。`protocol.py` 只注册这一份“Basic + Chart”Catalog，避免 SDK 在无能力信息时选择第一个 Basic Catalog 而丢失 Chart。
- schema、prompt、repair 和 finalization 复用同一项目 Catalog；没有复制维护整份 Basic Catalog，也没有修改 `.venv` 中 SDK。
- JSON Schema 负责结构和静态约束，`validator.py` 负责有限数值、boolean 排除、重复/空白系列名、总点数、跨字段长度及当前响应可解析的 path。前后端均不截断、不补点。
- A2UI `valueMap` 数组只接受 canonical、连续 `"0"` 到 `"n-1"` 键。`"00"`、全角数字和超长数字键按非法输入拒绝，避免 KeyError 或 Python 大整数转换限制导致校验崩溃。数组字段上下文中的空 Map/空对象规范化为空数组。
- repair/timeout 文本 fallback 输出有界 Chart 摘要：categories 最多 8 项，每系列最多 8 个数据预览，每行最长 240 字符，超出显式 `...`；`total_points` 统计完整 literal series，不把预览样本当成总数。
- 两份权威示例覆盖 literal 多系列和 path + `dataModelUpdate`，并由现有协议校验入口加载。

## 3. Web 渲染与生命周期

数据流保持为：

```text
Chart JSON → schema/语义校验与 path 解析 → ChartViewModel
→ React Chart 外壳 → 白名单 option 适配器 → ECharts
```

- 新增官方 `echarts@6.1.0`，不使用 React wrapper。`chartRuntime.ts` 维护单 Promise、失败清缓存和测试 loader override；动态入口 `chartEcharts.ts` 内使用静态命名导入，仅注册 LineChart、BarChart、Grid、Title、Tooltip、Legend 和 CanvasRenderer。
- 初版动态 namespace import 会让 Rollup 保留 Pie/Scatter/Map 等未使用导出；改为上述入口后，生产 Chart chunk 不再包含这些未使用图表名称。
- `chartOption.ts` 是唯一 ECharts option 适配器。tooltip 固定 `richText`，不接受原始 option、formatter、函数、renderItem、HTML、URL 或点击 action。禁用交互、只读和导出时关闭 animation、tooltip、legend selectedMode 和系列交互。
- ViewModel 使用稳定 signature，等价输入和无关 surface 更新不重复 `setOption`。真实更新复用同实例，以 `replaceMerge: ['series', 'xAxis', 'yAxis', 'legend', 'title']` 替换全部可变的组件族，删除标题、移动图例或切换类型/轴方向不会残留旧配置；ResizeObserver 只 resize 当前实例。
- 动态 import 使用 generation/cancelled 防护；卸载、deleteSurface、错误和 setOption 失败路径均解除监听并 dispose，晚到 Promise 不得初始化或更新已失效实例。
- `A2UIMessageContent.tsx` 将 surface React key 固定为 part + surfaceId，消息哈希仅作为 ErrorBoundary resetKey，避免数据更新重挂载整个 surface。
- empty/非法输入不加载 ECharts；有效数据运行库失败时显示有界文本/表格摘要。根节点提供 `role="img"`、aria 摘要及中英文可见状态。

## 4. 分享导出修正

- Chart 首帧进入分享 pending，有效绘制完成、empty、error 和 summary 均结束等待；真实更新重新 pending。另加按代次隔离的 2000ms 有界兜底，运行库始终不发 `finished` 时也不会永久阻塞。更新、错误和 dispose 会清理计时器。
- A2UI SDK 对子元素使用 `all: revert`。原分享样式快照遇到 `all` 会抛 `share_image_all_style_unsupported`；现改为展开该元素的实际 computed properties，既不跳过 reset 外观，也不拒绝整个导出。
- Electron 初版导出中 Chart 只有 124 CSS px，原因是 flex chat row 中 canvas 没有固有 inline size，bubble 按内容收缩。新增仅匹配含 Chart bubble 的 `.chat-bubble-wrapper:has(.a2ui-chart) { width: 100%; }`，没有改其他 Markdown 消息。
- 加强后的集成断言已实测通过：Chart root 为 656 CSS px，canvas 为 1312×640，`renderState=complete`，采样非透明像素为 1444；短图 PNG 和长图 ZIP 均真实生成。
- 集成观测仅对包含 Chart 的 synthetic short 会话执行；403/404 等导出错误立即返回，避免在销毁窗口上等待未 settled 的 Promise。real-history 模式不再错误要求历史必须包含 Chart。

## 5. 验证证据

### 5.1 自动化与真实浏览器

| 验证 | 实际结果 |
| --- | --- |
| `uv run pytest tests/unit_tests/a2ui tests/system_tests/test_a2ui_system_flow.py tests/unit_tests/channels/web/test_share_image_export.py -q` | 302 passed，72.87s |
| `npm run test:a2ui-chart` | 36/36 passed，覆盖 ready 无 `finished` 的 2100ms 回归、实例复用、title 移除、图例双向切换、类型换轴、零系列空态、码点长度、import 停滞兜底、dispose、异步卸载、resize、隔离和错误降级 |
| `npm --prefix jiuwenswarm/channels/desktop/electron run test:share-image:integration` | passed；Electron 43.7.6，含 Chart 全宽至少 600 CSS px 的加强断言 |
| `tests/ui_e2e/a2ui_chart_report.py` | 6/6 passed；真实浏览器 151.0.7922.34，无 pageErrors/consoleErrors |
| 前端 TypeScript/Vite production build | passed；Chart 为独立异步 chunk |
| Electron unit | 12/12 passed |
| `scripts/test-a2ui-interaction-guards.mjs` | passed；生成模块改到 frontend `node_modules/.cache` 临时目录后，React bare import 可正常解析 |
| Web `npm run test:share-image` | 64/64 passed；修正 dev harness 会话根目录和异步任务创建状态 202 的既有夹具偏差 |
| Chromium 107 完整 Chart 浏览器套件 | 6/6 passed；实际版本 107.0.5304.18，报告在 `.local/a2ui-chart/browser-chromium-107/` |
| frozen A2UI verifier | PyInstaller `dist/workswarm/workswarm` 构建成功；包内执行 `scripts/verify_a2ui_bundle.py` 通过 Basic + Chart、schema 和 examples 校验 |
| 真实模型/Gateway/Web 对话 | `deepseek-flash` 在实际会话 `web_1a2204b8363_bec4314d98b6` 生成双系列 column Chart；canvas 非空、aria 为 2 系列/8 点、分享 complete，截图人工复核通过 |
| 既有前端定向回归 | feature config 2、history restore 8、Markdown 36、spreadsheet 16、presentation 16、i18n 6、web build base 8 通过；action-defaults 和 team A2UI render path 静默成功 |

真实浏览器 case 覆盖三类图真实 canvas、Markdown/Mermaid/多 Chart 混合、连续更新 canvas 身份复用、多 surface/消息隔离、deleteSurface、历史恢复像素一致、empty/error/malformed JSON、真实 tooltip 像素变化、主题、resize、中文 aria、移动端无组件级横向溢出、恶意文本不执行及 10000 点上限。

本机确定性 fixture 的性能观察：100 点首绘 28.0ms/更新 29.1ms，1000 点首绘 29.1ms/更新 28.5ms，10000 点首绘 35.9ms/更新 25.2ms，均复用 canvas。这些数字不是 SLA，也不代表真实模型/Gateway 端到端时延。报告位于未跟踪的 `.local/a2ui-chart/browser/`。

### 5.2 构建产物与完整服务

- 生产主入口 `main-CQBCnduv.js` 为 6,505,050 bytes，gzip 1,889,606；基线主入口为 6,491,911 bytes，gzip 1,885,334，增加 13,139 bytes。
- `chartEcharts-C9qYmUQP.js` 为 539,319 bytes，gzip 182,686，是独立异步 chunk。完整服务新建会话首页没有请求该 chunk。
- `make build` 在本机失败：脚本 `uv sync` 后调用 `.venv/bin/python -m pip`，但 uv 环境没有 pip。没有为 Chart 修改构建脚本。
- 随后沿脚本相同的无隔离构建路径执行 `python -m build --wheel --sdist --no-isolation`，wheel 和 sdist 均成功。`workswarm-0.2.9b5-py3-none-any.whl` 为 43,163,006 bytes，sdist 为 42,158,271 bytes；逐一检查两种包均含 Chart schema 和两份 examples。
- `make restart-debug` 首次停止旧服务时报告 resident Worker shutdown incomplete；确认旧进程退出后执行 `UV_FROZEN=1 make start-debug` 成功。
- Web UI `http://localhost:5173` 返回 200，Gateway 19001 和 AgentServer 18092 返回 WebSocket 预期的 426。真实浏览器打开生产构建并跳转 `/chat/new`，页面可见且无 pageErrors；截图和 JSON 在 `.local/a2ui-chart/full-service-smoke.*`。控制台有一条 `topic_starters.get failed: 请求已取消`，没有把它隐去或归因于 Chart。

### 5.3 依赖检查

生产依赖 `npm audit --omit=dev` 报告既有依赖树共 19 项：4 low、7 moderate、8 high；`echarts` 和 `zrender` 未命中 advisories。未执行 `npm audit fix --force`，不能据此声称整个依赖树无漏洞。原始输出在 `.local/a2ui-chart/npm-audit-production.json`。

## 6. 交付前复查与二次修复（2026-11-30）

交付前对工作区改动做了一轮完整复查，确认并修复以下问题：

- `chartOption.ts` / `ChartWithDefaults.tsx`：`setOption` 的 `replaceMerge` 扩展为 `['series', 'xAxis', 'yAxis', 'legend', 'title']`，title 组件改为始终显式输出并以 `show` 控制显隐；修复实例复用时删除标题、切换图例位置、line/column↔bar 换轴三类旧配置残留。
- `ChartWithDefaults.tsx`：2000ms 分享兜底计时器移到动态 import 之前安装，运行库加载始终不返回时不再永久 pending（加载完成后仍按原语义为本次 setOption 重新武装兜底）；签名 memo 补充带理由的窄域 `react-hooks/exhaustive-deps` 豁免（lint 以 `--max-warnings 0` 运行）。
- `chartViewModel.ts`：title/category/系列名长度统一按 Unicode 码点计数（`[...text].length`），与后端 Python `len` 及 JSON Schema `maxLength` 对齐，65 个 emoji 一类的合法输入不再被前端误拒；非空 categories + 零系列归入空态，不再加载运行库画空坐标轴；每系列点数上限在容器物化/排序与逐点复制之前前置检查。
- `chartTheme.ts`：主题观察器 attributeFilter 补齐 `data-color-mode`、`data-webui-appearance`、`data-webui-background`，与 `WebUIThemeProvider.tsx` 实际切换属性一致，主题/外观切换后图表颜色能正确刷新。
- `shareImageExport.tsx`：`all: revert` 展开的属性名与节点无关，改为首次展开后缓存，避免每个命中节点重复枚举全部 computed properties。
- `tests/ui_e2e/a2ui_chart_report.py`：运行状态判定纳入 `consoleErrors`（404 噪音在采集时已过滤）；`async_playwright().start()` 移入 try/finally，驱动启动失败不再泄漏 Vite fixture server 进程。

已知限制：Electron 集成测试中观测线程与导出窗口销毁存在理论竞态——inspection 在 renderState complete 即 resolve，先于截图与窗口销毁，实际窗口期极小，保留现有实现不额外加同步。

修复后验证：`npm run test:a2ui-chart` 36/36（新增 9 条回归）；`npm run test:share-image` 64/64；interaction guards 与 feature config 通过；前端 TypeScript + Vite 生产构建通过，Chart 仍为独立异步 chunk；真实浏览器套件（Chrome 151.0.7922.34）6/6 通过且零 consoleErrors（新失败判定生效）；Electron 43.7.6 分享集成通过（含 Chart 的 3 个导出均 complete、canvas 1312×640）。本轮修订未重跑 Chromium 107 套件（本机 chromium-1028 已被清理，本轮未重新安装），此前的 107 结果对应修订前代码；本轮改动只使用 ES2020 之前语法与既有 ECharts API，但据实不声明 107 已复核。

## 7. 剩余边界

- `make build` 的本机 pip 问题仍按上节事实保留，本次通过直接 wheel/sdist 构建和独立 frozen 构建完成验证，没有顺带修改构建脚本。
- frozen verifier 证明 A2UI Catalog、schema 和 examples 能从真实 frozen 可执行文件加载，不等同于完整桌面应用所有能力的验收。
- 真实模型验证覆盖一次确定性的双系列 column 请求，不构成多模型、多提示词或模型输出稳定性 SLA。
- 内存协议 system test 和 JSDOM + fake ECharts 不作为像素证据；像素结论来自 Chrome 151、Chromium 107、真实模型 Web 会话和 Electron 集成。
- 构建脚本产生的 `uv.lock` 镜像 URL 差异已在用户确认后恢复，最终该文件无工作区差异。
- 没有提交、推送或创建 PR；`.local/`、日志、覆盖率、截图和构建产物不作为源码交付。
