# A2UI 生成式界面

A2UI 是 JiuwenSwarm 的可选生成式界面能力，目前仅 Web channel 原生支持。它让 Agent 在适合表单、确认、结构化详情、多结果比较等场景时输出标准化 UI 消息，由 Web 前端渲染为可交互组件。

## 模块位置

后端 A2UI 代码位于 `jiuwenswarm/server/runtime/a2ui/`。该能力依附 AgentServer 的运行时响应链路，不作为 `jiuwenswarm/` 顶层通用模块存在。

前端渲染代码位于 `jiuwenswarm/channels/web/frontend/src/features/a2ui/`。Web 前端只在渲染 assistant message 和发送交互事件时接入 A2UI。

## 与主模块的关系

| 模块 | 接入点 | 责任 |
| --- | --- | --- |
| `server/runtime/a2ui` | A2UI 后端实现 | 配置解析、Web channel 策略、协议 prompt、响应解析、schema 校验、repair/finalization |
| `agents/harness/common/rails` | response prompt rail | Web channel 且功能开启时注入 A2UI runtime prompt；非 Web channel 或关闭时移除 |
| `server/runtime/agent_adapter` | Agent 输入输出适配 | Web channel 将 A2UI client event 转换为模型可读 prompt，并在完整 assistant response 返回前执行 finalizer |
| `gateway/message_handler` | 消息出口 | 保留兼容 hook；非 Web channel 不执行 A2UI fallback 或 renderer 逻辑 |
| `gateway/channel_manager/web` | Web 配置 API | 暴露 A2UI 总开关，不暴露协议内部参数 |
| `channels/web/frontend/src/features/a2ui` | Web A2UI feature | 解析 `<a2ui-json>` block、注册 renderer、渲染组件、包装 action event、补齐 choice 默认值 |
| `channels/web/frontend/src/hooks/useWebSocket.ts` | 通用传输 hook | 仅提供 `sendStructuredChatContent`，不导入 A2UI feature 代码 |

## 端到端链路

1. Web 用户发送自然语言消息。
2. Agent prompt rail 在 Web channel 且 A2UI 开启时注入 A2UI runtime prompt。
3. 模型在适合场景输出文本和 `<a2ui-json>...</a2ui-json>` block。
4. AgentServer finalizer 校验完整 assistant response；必要时调用 repair prompt 修复。
5. Web 前端解析 assistant message 中的 A2UI block 并渲染组件。
6. 用户点击按钮或提交表单时，前端把 A2UI client event 包装为结构化 chat content。
7. 后端在 Web channel 把该事件转换为模型可读 prompt，进入下一轮对话。

非 Web channel 不进入上述 A2UI 链路：不注入 A2UI prompt，不把结构化 A2UI client event 转换为模型 prompt，不执行 A2UI response finalizer，也不做 A2UI 文本 fallback。它们继续走普通文本/Markdown 对话流程。

## 配置

默认配置位于 `jiuwenswarm/resources/config.yaml`：

```yaml
a2ui:
  enabled: false
  protocol_version: "0.8"
  stream_validation_enabled: true
  non_web_fallback_enabled: false
```

可通过以下方式控制：

- Web 配置页：`A2UI` 顶层开关。
- 用户工作区配置：修改 `config.yaml` 中的 `a2ui.enabled`。
- 环境变量：`JIUWENSWARM_A2UI_ENABLED=false` 或 `true`。

A2UI 默认关闭，需要显式开启后才会向 Web channel 注入 A2UI prompt 并执行 response finalizer。

`non_web_fallback_enabled` 是兼容旧配置的保留字段；当前 A2UI 为 Web-only，非 Web channel 始终 bypass A2UI。

旧的 `JIUWENCLAW_A2UI_*` 环境变量在本 PR 更新后不再支持，弃用时间线为 2026-06-04 起移除兼容；A2UI 运行时覆盖项统一使用 `JIUWENSWARM_A2UI_*` 前缀。

## Chart 声明式图表

A2UI 0.8 项目 Catalog 在 Basic 组件之上增加 `Chart`，用于销售趋势、任务统计、资源监控和产品比较等结构化数据场景。Chart 仍是 `surfaceUpdate` 中的组件，不新增顶层消息、HTTP/WebSocket 接口或 client event。

首阶段支持：

- `line`：折线图；
- `bar`：横向柱状图；
- `column`：纵向柱状图。

### 字段与限制

| 字段 | 契约 |
| --- | --- |
| `type` | 必填，`line`、`bar` 或 `column` |
| `title` | 可选，`{ "literalString": "..." }` 或 `{ "path": "/report/title" }` |
| `categories` | 必填，`{ "literalArray": ["..."] }` 或 `{ "path": "/report/categories" }` |
| `series` | 必填，`{ "literalArray": [{ "name": "...", "data": [1, 2] }] }` 或 `{ "path": "/report/series" }` |
| `xAxis` / `yAxis` | 可选，仅支持 `show: boolean` 和 literal/path 形式的 `title` |
| `legend` | 可选，boolean 或 `{ "show": true, "position": "top" }`，position 也可为 `bottom`；默认显示在顶部 |
| `height` | 可选像素高度，默认 320，范围 200–640 |

统一边界如下，前端和后端都会校验：

- 每图最多 8 个系列、2000 个 categories、每系列 2000 点，合计最多 10000 个数值点；
- title 最长 256 字符，category、系列名和轴标题最长 128 字符；
- 数值必须有限，不能是 boolean 或数值字符串，绝对值不超过 `1e15`；
- 系列名必须非空且互不重复；非空系列的数据长度必须与 categories 一致；
- 没有任何可绘制数据点（空 categories、零系列或全部空数据系列）是合法空态；坏 path、缺失数据、长度不一致或超限会拒绝当前 Chart，不静默截断或补点。

### 字面量多系列示例

以下对象可作为 `surfaceUpdate.components` 中 `component` 为 `Chart` 的组件属性：

```json
{
  "type": "line",
  "title": { "literalString": "季度销售趋势" },
  "categories": { "literalArray": ["Q1", "Q2", "Q3", "Q4"] },
  "series": {
    "literalArray": [
      { "name": "企业版", "data": [120, 168, 204, 260] },
      { "name": "团队版", "data": [80, 112, 146, 190] }
    ]
  },
  "xAxis": { "show": true, "title": { "literalString": "季度" } },
  "yAxis": { "show": true, "title": { "literalString": "销售额" } },
  "legend": { "show": true, "position": "top" },
  "height": 360
}
```

将 `type` 改为 `bar` 可得到横向柱状图，改为 `column` 可得到纵向柱状图。

### 数据绑定与动态更新

`title`、`categories`、`series` 和轴标题可以从所属 surface 的数据模型读取。动态 `series` 的数据形状与 `literalArray` 内容一致：

```json
{
  "type": "column",
  "title": { "path": "/report/title" },
  "categories": { "path": "/report/categories" },
  "series": { "path": "/report/series" }
}
```

后续 `dataModelUpdate` 更新同一个 surface 的 `/report` 数据时，Web 会重新校验并生成图表视图，复用已创建的图表实例。不同消息和 surface 的数据模型保持隔离。完整的字面量及 path + `dataModelUpdate` 权威消息位于 `jiuwenswarm/server/runtime/resources/a2ui/examples/0.8/`。

### 安全、降级与导出

Chart 不开放原始 ECharts `option`、任意 HTML、JavaScript、函数、可执行 `formatter`、`renderItem`、远程脚本或图表点击 action。标题、分类和系列名只作为文本处理；tooltip 和图例交互不会发送后端 action。

Web 使用官方 ECharts 按需模块和动态加载。空数据不加载图表运行库；非法输入显示局部错误，运行库加载或渲染失败时对有效数据显示文本摘要，不影响同一 surface 的其他组件。组件支持主题、容器 resize、可访问文本摘要及历史恢复。

分享长图通过现有 `data-share-image-render-state` 协议等待首次绘制，正常绘制完成或 2 秒有界兜底后结束等待；空态和错误也会结束等待，避免运行库未发送完成事件时永久阻塞。

### 发布兼容

Chart 采用前后端配套发布：先部署带 Chart renderer 的 Web，再部署会生成 Chart 的后端。旧 Web 对未知组件可能显示空内容，首阶段不支持新旧前端混部，也不提供运行期 Catalog 能力协商。A2UI 总开关和非 Web channel 行为不变。

## 依赖版本

后端 SDK 依赖固定为 `a2ui-agent-sdk==0.2.1`，用于保证可重复构建。升级 SDK 时应在同一次变更中更新依赖锁、重新运行协议校验测试，并验证 Web renderer 构建。

Web Chart 使用官方 `echarts@6.1.0`（Apache-2.0），并通过 `package-lock.json` 锁定实际依赖。升级时应重新检查浏览器兼容性、依赖安全、白名单 option 适配和异步构建产物。

## 边界原则

- A2UI 是可选能力，关闭或配置读取失败时不应影响普通文本/Markdown 流程。
- A2UI 的 channel 支持策略由 `jiuwenswarm.server.runtime.a2ui.integration.is_a2ui_channel` 统一定义；当前只有 `web` 返回 true。
- 后端宿主代码只调用 `jiuwenswarm.server.runtime.a2ui.integration` 的薄门面，避免直接依赖协议、repair、schema 等细节。
- WebSocket hook 保持通用结构化消息能力，不导入 A2UI 类型或 renderer。
- Web A2UI 逻辑留在 `channels/web/frontend/src/features/a2ui/`，不散落到通用组件或传输层。
- 非 Web 渠道不感知 A2UI：不需要理解 A2UI renderer、schema、client event 或 fallback 细节。

## 测试覆盖

相关测试位于：

- `tests/unit_tests/a2ui/`
- `tests/system_tests/test_a2ui_system_flow.py`
- `tests/ui_e2e/a2ui_chart_report.py`（确定性真实浏览器 fixture，不是完整模型/Gateway 对话）
- `jiuwenswarm/channels/web/frontend/scripts/test-a2ui-action-defaults.mjs`

常用验证命令：

```powershell
uv run pytest tests/unit_tests/a2ui tests/system_tests/test_a2ui_system_flow.py -q
cd jiuwenswarm\channels\web\frontend
npm run build
npm run test:a2ui-chart
node scripts/test-a2ui-action-defaults.mjs
```

在仓库根目录运行确定性真实浏览器 Chart 套件（需本机 Chrome/Chromium 和前端依赖）：

```bash
uv run python tests/ui_e2e/a2ui_chart_report.py --report-dir .local/a2ui-chart/browser
```

该套件记录实际浏览器版本和本机性能观察，不代表 Chrome/Chromium 107 或真实模型/Gateway 对话已验证。
---

## 返回导航

- [返回文档首页](../README.md)
- [返回项目首页](../../README_CN.md)