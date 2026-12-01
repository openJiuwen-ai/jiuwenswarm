# DeepSeek Harness 与 JiuwenSwarm 能力映射

本文用于转换前建立语义映射，不是两端 API 的固定对照表。框架文档可能滞后于实现，事件名、参数、槽位和可用 Ops 也会随版本变化；每次转换都要记录目标版本，并用对应版本的源码、公开导出和直接测试复核。本文与实际实现冲突时，以目标运行环境的代码和可执行行为为准。

## 1. 证据顺序

### DeepSeek Harness

1. 目标插件固定版本的 manifest、Host／Client 入口、测试和发布包。
2. 目标 DSH 版本的[官方开发文档](https://deepseek-harness.github.io/deepseek-harness/en/develop/basic/)与[官方仓库](https://github.com/deepseek-ai/deepseek-harness)。事件重点核对 Cordis 事件页，工具核对 Tool 页，界面核对 Slots、Web Client 与右侧栏说明。
3. README、安装说明、截图和市场介绍只补充产品意图；与固定版本源码冲突时不能覆盖源码事实。

### JiuwenSwarm

1. 用户指定的源码；未指定时，按[源码获取规则](../../jiuwen-system-plugin-dev/references/source-reading.md#1-按域选择并复用稀疏缓存)下载并查询 Swarm、Core 或 Gateway 的 `develop` 分支。
2. 同一 `develop` 分支的公开代码、类型、登记入口、直接测试和文档：Core 的 `openjiuwen/core/events/docs/`、`openjiuwen/core/extension/docs/`，Swarm 的 `jiuwenswarm/extensions_v2/docs/`，Gateway 的 `agent_gateway/extensions_v2/docs/`。
3. 设计、feature 和 spec 用于理解边界，不能单独证明能力已经实现。安装时用目标环境的实际代码和行为核对差异；发现差异时如实记录，不把阅读缓存切换到任意发布 Tag，也不以文档覆盖可执行结果。

## 2. 先区分事件语义

DSH 的 Cordis 事件不只有一种调用语义：`emit` 偏广播，`bail`／`serial` 会按结果停止，`waterfall` 把结果沿监听器传递，持久 session 事件又有独立的观察入口。JiuwenSwarm 以平台预登记事件、Matcher 和有顺序的 Handler 链为核心；Handler 通过 `await next_handler(event)` 继续下游，也可以在合法输出契约内短路或加工下游结果。

因此不能只按事件名称映射。每一项都要回答：

- 谁触发，何时触发，一次处理哪个对象；
- 是广播、首个结果、顺序短路、流水线加工，还是持久事件观察；
- 监听／Handler 的优先顺序、错误和取消如何传播；
- 是否必须继续默认链，返回值的类型和副作用是什么；
- 卸载、重载和会话结束时怎样清理。

## 3. 能力映射表

| DSH 概念 | JiuwenSwarm 中的候选 | 转换时必须核对 |
| --- | --- | --- |
| `apply(ctx)` 与 Cordis dispose | `create_extension()`、`register(registrar)`、包加载／重载／卸载 | 注册何时生效，资源是否由宿主回收，插件还需清理什么 |
| `ctx.on(...)` | `register_event_handler(...)` + Matcher | 目标事件是否已由平台登记并在真实业务中触发；系统插件不能自造宿主事件 |
| `emit` 广播 | 已登记事件的 Handler 链或专用通知路径 | Jiuwen 链通常不是无返回值广播；是否允许多个 Handler 都执行 |
| `bail`／`serial` 短路 | 不调用 `next_handler` 并返回合法事件输出 | 短路是否会跳过 CORE 默认动作或其他插件；返回类型是否满足事件契约 |
| `waterfall` | 调用 `next_handler(event)`，再加工下游结果，或按事件契约修改输入 | 不要假设可任意改 event；核对事件对象、输出 Validator 和默认链方向 |
| session 持久事件 | Swarm 的 session 事件、上下文／历史／store 能力 | 事件、历史记录和持久存储不是同一概念；核对作用域和重放语义 |
| Cordis service 注入 | Handler 的 `ops`、公开 Facade 或宿主上下文 | 只使用公开 Ops；不保存本次 `ops` 或 `next_handler` 给以后调用 |
| Tool 注册与 `execute`／`render` | 目标版本已有 tool 事件／Ops、MCP 发布或业务事件 | 区分模型可见工具、插件主动调用和模型看到的渲染结果 |
| MCP bundle／client | 包根 `mcp.json`，或 `ops.mcp.register/connect/call` | 声明与动态登记、传输、鉴权、连接、Agent 可见性、调用和清理分别验证 |
| Config Schema | manifest、宿主设置／配置事件、插件自己的受控存储 | 配置来源、校验、密钥边界、动态更新和重载行为 |
| profile／session state | 插件实例状态、`ops.state`、`ops.store` 或 Swarm session 能力 | 临时状态与持久状态分离；会话、用户、包和应用作用域不能混用 |
| slot register／inject | WebUI contribution、已有槽位、组件目录和 `ui.ready` | 精确槽位、scope、实例键、最大实例数、挂载时机和卸载清理 |
| 会话右侧栏／全局侧栏 | 会话面板槽位或应用级入口／面板 | 位置和作用域是产品行为；不能因为都能放内容就随意替换 |
| Host RPC | 对应 domain 的事件、Ops、WebUI 上下行协议 | 请求身份、session／connection 目标、状态码、超时和重试 |
| 定时器、子进程、网络 | 宿主已有事件／Ops、运行服务或受控外部依赖 | 权限、生命周期、探活、退出清理和跨环境可达地址 |

表中的“候选”不是承诺。实际名称和支持范围必须从目标版本确认。

## 4. Jiuwen 事件与 Ops 的关键边界

- 事件类型和 CORE Handler 由平台登记；外部系统插件通常只登记 USER Handler，不能通过新增 Bus、Registry 或 `ops.build` 补平台能力。
- `next_handler(event)` 表示继续当前选中链。插件可在调用前处理、调用后包装结果或按契约短路，但要保证默认动作执行次数正确。
- Ops 由平台在当前 Handler 上下文中构建。一次 `ops.*` 调用可能触发另一条事件链；不要把它理解为普通工具函数，也不要让同名调用形成递归。
- MCP 的 `connect` 可能把工具发布给当前 Agent，`call` 是插件主动调用且不等于模型工具调用。`mcp.json` 只声明服务，通常不代表服务已经连接或健康。
- 具体事件、Matcher 和 Ops 的入口按[系统插件源码索引](../../jiuwen-system-plugin-dev/references/source-reading.md#2-集中搜索再批量读取必要上下文)查找；MCP 细节见 [MCP 开发说明](../../jiuwen-system-plugin-dev/references/mcp-development.md)。

## 5. UI 映射不是组件替换

把原插件界面写成以下结构，再选择 Jiuwen 槽位：

```text
可见入口位置 → 作用域 → 触发动作 → 容器／面板 → 内容状态 → 核心操作 → 反馈
```

至少记录入口是否属于应用、任务或当前会话，是否随会话切换，原布局使用的层级、间距、主题色和图标，以及加载、空白、错误和断连状态。按钮、文本、容器和标签只是表达这些结构的组件；组件能渲染不代表入口和交互已经等价。具体槽位、组件最小示例和主题规则见 [前端开发说明](../../jiuwen-system-plugin-dev/references/frontend-development.md)。

## 6. 映射完成条件

在 `CAPABILITY_CHOICES.md` 中保留下表后再实现：

| 原行为与证据 | DSH 语义 | Jiuwen 事件／Ops／槽位 | 继续或短路 | 运行依赖 | 验证动作与预期 | 差异 |
| --- | --- | --- | --- | --- | --- | --- |

只有“来源固定、语义明确、目标能力在当前环境存在、真实触发入口明确、核心效果可验证”才算完成映射。未确认的文档推断必须标记为待核验，不能直接写进系统插件。
