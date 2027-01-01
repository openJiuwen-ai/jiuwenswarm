---
id: D-20261230-0311-conversation-query-navigator
type: D
title: 对话历史 Query 快速定位设计方案
slug: conversation-query-navigator
status: draft
stage: proposals
author: huangyuzhe
author_email: huangyuzhe6@huawei.com
author_pending: true
reviewers: []
created: 2026-12-30
updated: 2026-12-31
domain: core
modules: [jiuwenswarm/channels/web/frontend]
tags: [webui, chat, timeline, plugin, conversation-navigator]
scope: 在个人版 Web 聊天页提供「对话定位」侧边工具：列出当前会话的用户历史 query，点击后定位并高亮对应消息。界面由内置页内 WebUI 插件实现，宿主新增通用的会话 query 读取与时间线定位能力。不含企业版、auto_harness 模式与群聊工作区。
related: []
files: []
---

# 对话历史 Query 快速定位设计方案

## 1. 设计定位与阅读说明

本设计响应 GitCode Issue [#9244](https://gitcode.com/openJiuwen/jiuwenswarm/issues/9244)（GitHub [#17660](https://github.com/openJiuwen-ai/jiuwenswarm/issues/17660)）：
用户与 Agent 多轮对话后想回看之前的某条提问，目前只能拖动滚动条逐屏查找。目标是在侧边提供一个工具，
直接列出用户在本会话里的历史 query，点击即可定位到对应消息。

阅读顺序：第 2 章说明问题与范围；第 4 章说明为什么采用「宿主能力 + 内置页内插件」；第 5 章是接口与定位机制的细节；
第 8 章是验收条件。本文是开发前方案，实际实施与验证结果由开发阶段的 F 实施记录维护，不回填本文。

## 2. 背景、目标与范围

### 2.1 背景与问题

已核实的当前实现（以 `jiuwenswarm/channels/web/frontend/` 当前代码为准）：

- 聊天时间线是虚拟列表。`src/components/ChatPanel/VirtualTimeline.tsx` 使用 `@tanstack/react-virtual`
  （virtual-core 3.17.8），每一行的 key 是 `getMessageRenderKey(message)`，行 DOM 带 `data-variant={key}`。
  virtualizer 实例封装在该组件内部，宿主其他部分没有办法要求它「滚动到某一行」。
- 长历史按批次渐进发布。首屏第 1 批直接渲染；其余批次由 `src/App.tsx` 的
  `startBackgroundHistoryPrefetch` 在后台取回并写入 chatStore（消息带 `historyBatchSeq`），
  但只有在用户滚到顶部时才由 `handleLoadMoreHistory` 把 `publishedBatchSeq` 加一、多发布一批。
  `src/components/ChatPanel/MessageList.tsx` 的 `ChatTimelineList` 只渲染已发布批次。
  因此「定位到很早的一条提问」不能只滚动，还要先把历史发布到那一批。
- 页内 WebUI 插件只能通过 `src/features/webuiExtensionsV2/extensionSdkTypes.ts` 中的 `WebUIOps` 使用宿主能力。
  当前没有读取会话消息的方法，也没有滚动时间线的方法。
- 右侧工作区已经支持插件页签：页内插件向 `conversation.panel.right` 槽位贡献 `Panel` 根节点即成为一个页签，
  宿主可以用 `useWebUIPanels().openPanel()` 直接展开并激活（见前端
  `src/features/webui/docs/features/F_03_plugin-panel-launcher.md`）。

issue 的设计思路是「使用插件的方式实现侧边栏工具」，并写明「涉及到的对外 API：无」。
探索结论是：插件方式可行，但必须先给宿主补两项通用能力，这一点与 issue 原文有出入，见 D-01。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 多轮对话后想回看某条提问 | 只能拖动滚动条逐屏查找 | 点击聊天头部「对话定位」按钮，右侧工作区打开页签，按顺序列出本会话每条用户 query 的预览 |
| query 较多，记不清是哪一条 | 不支持 | 在页签内输入关键字过滤列表 |
| 点击列表中的一条 | 不支持 | 时间线滚动到该条用户消息，并短暂高亮该行 |
| 被点击的提问位于尚未发布的早期历史批次 | 不支持 | 先把历史发布到该批次，再滚动并高亮 |
| Agent 正在流式回答时点击定位 | 不支持 | 视口停在目标行，不被自动滚底拉回 |
| 用户在页签打开期间发送了新提问 | 不支持 | 列表自动追加新提问，无需重新打开页签 |
| 切换到另一个会话 | 不适用 | 列表只显示当前会话的 query |

### 2.3 本次范围与非目标

- 本次包含：个人版 Web 聊天页（单 Agent 与 Team 会话）的「对话定位」入口、右侧工作区页签、
  宿主的 query 列表派生与时间线定位能力、页内插件宿主新增的 `ops.conversation.*` 能力与 `conversation.queries` 宿主会话事件、
  内置插件包及其交付，以及对应的契约与使用说明文档。
- 本次不包含：企业版（企业版不加载 WebUI 插件）、`auto_harness` 模式（该模式不启用插件页签）、群聊工作区
  （`GroupChatWorkspace`，其右侧槽位关闭了自动唤起）、助手回复的定位或搜索、跨会话的 query 搜索、
  代码评审面板与产物面板的行为变化。

### 2.4 术语与上下文

- **页内 WebUI 插件**：随应用或用户安装、在页面内以 ES 模块运行的插件，通过 `manifest.json` 的 `ui.items`
  向槽位贡献视图，用 `registrar.registerEventHandler` 处理 `ui.ready` 与组件事件，用 `ops.ui.render` 提交声明式组件树。
  入门见 `jiuwenswarm/extensions_v2/webui/README.md` 的「编写页内 WebUI 插件」。
- **内置插件**：放在 `jiuwenswarm/resources/builtin_extension_pks/<包>/` 下、首次启动自动安装并固定开启的插件，
  见 `docs/zh/extension/内置系统插件.md`。
- **已发布 / 未发布历史批次**：见 2.1。`historyPagerMeta.publishedBatchSeq` 及以下批次已进入渲染，
  `loadedBatchSeq` 及以下批次已在 chatStore 中但未必渲染。
- **query**：用户在一次会话中发送的一条提问，对应时间线上的一条 `role === 'user'` 消息行。收录规则见 5.11。

## 3. 设计约束、假设与待决问题

- 架构依据：页内插件的宿主契约以
  [S_01 WebUI 插件宿主契约](../../../specs/jiuwenswarm/channels/web/S_01_webui_plugin_host.md) 为准；
  右侧工作区插件页签的行为以前端 `src/features/webui/docs/features/F_03_plugin-panel-launcher.md` 为准。
  本设计遵循两者，只做增量。
- 已确认约束与依赖：
  - 实现路线按 issue 采用插件方式，并先形成本设计再开发（2026-12-30 与需求提出人确认）。
  - `conversation.panel.right` 槽位的根组件只能是 `Panel` 或 `Iframe`
    （`jiuwenswarm/resources/extensions_v2/webui/slots.json`）。
  - 页内插件的组件树受协议预算约束：最多 512 个节点、8 层嵌套（`src/features/webui/protocol/limits.ts`）。
  - 内置插件修改后需要完整重启应用才会更新副本（`docs/zh/extension/内置系统插件.md`）。
  - 前端规则：终端用户可见文案走 `react-i18next`；插件内文案用 `{ zh, en }` 对象；颜色只用语义主题变量；
  新增或修改的 UI 需在真实浏览器验证。
  - chatStore 中的消息按「会话运行时键」存放，团队会话的运行时键可能是 `conversationKey(sessionId, teamId)`
    而不是 `sessionId`；`historyPagerMeta` 则以 `sessionId` 为键。读取提问列表和查找定位目标时，
    必须使用与 `ChatPanel` 相同的键（`useOrganizationConversationKey(activeSessionId)`）。
- 关键假设：
  - `@tanstack/virtual-core` 3.17.8 的 `scrollToIndex` 在目标行尚未测量时会在后续测量帧继续校准偏移
    （源码中的 `scrollState` 校准逻辑）。长历史、大量未测量行下的落点精度需在真实浏览器核实（DQ-V-03）。
  - 目标 query 所在批次一定已经写入 chatStore：列表本身就从 chatStore 派生，因此不会出现「列表里有、store 里没有」。
  - 插件的 `Panel` 首帧提交后，宿主才能在 `useWebUIPanels().panels` 中发现它；头部按钮据此决定是否显示。
- 待决问题：
  - 内置插件的包标识暂定 `conversation-navigator`，视图标识暂定 `panel`。它们会写入宿主契约文档，评审时请一并确认；
    不影响方案成立，但实施前需定稿。
  - 本设计为个人版范围。企业版是否需要同等能力由产品另行决定；需要时按 4.3 的 R-01 重新评估。

## 4. 总体方案与设计取舍

### 4.1 方案概览

核心机制分三层：宿主把「当前会话有哪些用户 query」和「把时间线定位到某一行」做成两项通用能力；
内置页内插件只负责界面，通过这两项能力工作；聊天头部提供一个原生按钮直达插件页签。

```mermaid
flowchart LR
  U[用户] -->|点击头部按钮| H[ChatPanel 头部按钮]
  H -->|openPanel 展开并激活页签| P[内置页内插件 conversation-navigator]
  P -->|ops.conversation.queries| Q[宿主 query 列表派生]
  Q --> M[(chatStore 当前会话 messages)]
  P -->|ops.conversation.reveal key| R[宿主定位流程]
  R -->|发布历史到目标批次| S[(historyPagerMeta)]
  R -->|记录待定位请求| N[timelineNavigation]
  N --> V[VirtualTimeline scrollToIndex]
  V --> T[时间线滚动并高亮目标行]
  C[新提问或历史批次入库] -->|conversation.queries 宿主会话事件| P
```

箭头表示调用或数据流向。`Q` 与 `R` 是宿主内部的两个纯逻辑入口，`P` 是唯一新增的插件包；
`H` 到 `P` 复用已有的右侧面板打开请求队列。

### 4.2 关键决策

#### D-01 宿主提供通用能力，插件只负责界面

- 选择与依据：新增页内插件能力 `ops.conversation.queries()` 与 `ops.conversation.reveal(key)`，
  以及宿主会话事件 `conversation.queries`。依据是 2.1 的事实：现有 SDK 既读不到会话消息，也滚动不了时间线，
  而这两项都是与具体插件无关的通用能力。
- 代价与成立条件：这是对页内插件宿主契约的增量，需要同步 S_01 与插件作者文档，并与 issue 原文「对外 API：无」不一致，
  应在 issue 中补充说明。若将来不允许扩展宿主契约，则本特性无法以插件方式实现，只能回到 R-01。
- 实现体现：5.3 的接口定义、I-03、I-05；验证 DQ-V-05、DQ-V-06。
- 相关候选：R-02（不改宿主）被排除。

#### D-02 定位流程先发布历史批次，再滚动并高亮

- 选择与依据：收到定位请求后，宿主先按现有单批发布节奏把 `publishedBatchSeq` 推进到目标所在批次，
  再把请求交给时间线，由 `VirtualTimeline` 在目标行出现后调用 `scrollToIndex(index, { align: 'start' })`，
  并给目标行加约 1.2 秒的高亮。依据是 2.1 的渐进发布机制：未发布的批次根本不在渲染范围内。
- 代价与成立条件：一次定位可能连续发布多批历史，发布期间与现有「加载更多」一样置 `historyPrepending`，
  该期间不触发自动滚底。定位前同步把 ChatPanel 的「用户已向上滚动」标记置为真，避免流式输出时的
  ResizeObserver 在同一帧把视口拉回底部。
- 实现体现：5.2 的 `revealConversationMessage` 与 `VirtualTimeline` 新增属性；I-02；验证 DQ-V-02、DQ-V-03、DQ-V-04。

#### D-03 列表变更通知沿用 WS 订阅通道，不新增注册方法

- 选择与依据：插件用现有的 `registrar.registerWsEventHandler('conversation.queries', handler, { viewId })`
  订阅一个由宿主产生的会话事件；宿主在当前会话的 query 集合变化（新提问、历史批次入库）时投递 `{ revision }`，
  插件据此重新调用 `ops.conversation.queries()`。
- 代价与成立条件：`registerWsEventHandler` 原本只投递 Web Client 解析的真实 WebSocket 帧，这里增加了一类宿主合成帧，
  需要在文档中明确它不是服务端事件。相比新增一个注册方法，这样改动更小，且插件侧用法一致。
- 实现体现：I-03；验证 DQ-V-06。
- 相关候选：R-03（重发 `ui.ready`）被排除。

#### D-04 入口是聊天头部的原生按钮

- 选择与依据：在 `ChatPanel` 头部增加一个图标按钮，点击后调用宿主已有的 `useWebUIPanels().openPanel()`
  展开右侧工作区并激活插件页签。依据：页内插件没有展开右侧面板的能力（`WebUIOps` 中没有对应方法，
  F_03 规定打开请求由宿主发起），而该按钮是本特性唯一的用户入口。
- 代价与成立条件：宿主代码需要知道内置插件的包标识与视图标识；按钮只在插件已被发现、且处于个人版、
  非 `auto_harness`、非新建会话时显示，避免出现点了没有反应的按钮。
- 实现体现：I-04；验证 DQ-V-01、DQ-V-07。

#### D-05 query 收录规则与时间线保持一致

- 选择与依据：从 chatStore 当前会话的 `messages` 中选取 `role === 'user'` 的消息，排除时间线本来就不显示或
  不是用户提问的行（规则见 5.11），行标识直接使用时间线行 key。
- 代价与成立条件：规则以纯函数实现并有单测；若时间线日后调整用户消息的显示条件，需同步该函数。
- 实现体现：I-01；验证 DQ-V-08。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01：原生实现。在右侧工作区增加原生「对话定位」页签与头部按钮，直接读 chatStore、直接驱动虚拟列表 | 不改插件宿主契约，个人版与企业版都可用，改动最小 | 与需求提出人确认后按 issue 采用插件方式；原生实现保留为备选 | 企业版或 `auto_harness` 模式需要同等能力时 |
| R-02 / D-01：纯插件、不扩展宿主。插件只订阅真实 WebSocket 事件自行维护列表，不提供定位 | 不改宿主契约 | 页内插件读不到已恢复的历史，新提问的本地回显也没有对应帧；没有任何滚动时间线的能力，验收第 2 条无法满足 | 宿主已提供等价能力时 |
| R-03 / D-03：query 变化时由宿主对插件包重发 `ui.ready` 刷新内容 | 不新增事件类型 | 会整棵重绘插件页面并丢失搜索词等本地状态；宿主要针对特定包标识写刷新逻辑，耦合更重 | 无 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 职责 | 不承担 |
| --- | --- | --- |
| `src/features/chatTimeline/conversationQueries.ts`（新增） | 从 `messages` 派生 query 列表；维护每个会话的 query 修订号并通知订阅者 | 读取 store、渲染界面 |
| `src/features/chatTimeline/timelineNavigation.ts`（新增） | 按会话记录待定位请求，提供订阅 | 执行滚动 |
| `src/App.tsx` | `revealConversationMessage`：校验目标、发布历史批次、登记定位请求；向 `useWebUIPanels` 提供宿主绑定 | 渲染列表 |
| `src/components/ChatPanel/VirtualTimeline.tsx` | 目标行出现后滚动到该行；给目标行加高亮标记 | 决定何时发布历史 |
| `src/components/ChatPanel/index.tsx` | 头部按钮；消费定位请求并维护高亮状态；同步滚动意图标记 | query 收录规则 |
| 页内插件宿主（`webuiExtensionsV2/*`、`useWebUIPanels.tsx`） | 把宿主绑定以 `ops.conversation.*` 暴露给会话作用域的页内视图；投递 `conversation.queries` 事件 | 任何与对话定位相关的业务判断 |
| 内置插件 `conversation-navigator`（新增） | 渲染搜索框与列表；把点击转成 `ops.conversation.reveal(key)` | 读取 chatStore、操作时间线 |

关键不变量：

- INV-1：`ops.conversation.queries()` 返回的每一项的 `key` 都是当前会话时间线中对应行的 key；
  调用期间该会话仍是当前会话时，`ops.conversation.reveal(key)` 对这些 key 必须返回 `true`。
- INV-2：`ops.conversation.*` 只在 `session` 作用域的调用中存在；应用作用域与草稿作用域调用时抛出宿主的
  「当前上下文不可用」错误，与其他宿主能力一致。
- INV-3：定位流程只发布已经写入 chatStore 的历史批次，不触发向服务端抓取更多历史。
- INV-4：定位不会改变任何消息内容或会话事实；它改变的只有 `historyPagerMeta.publishedBatchSeq`、视口位置与一个短暂的高亮状态。
- INV-5：`conversation.queries` 事件只在某个会话的 query 集合实际变化时投递，流式输出的正文增量不触发。

### 5.2 关键函数定义与说明

| 函数 / 所属模块 | 完整签名与变更类型 | 职责与调用方 | 输入输出及行为约束 |
| --- | --- | --- | --- |
| `features/chatTimeline/conversationQueries.selectConversationQueries` | `(messages: readonly Message[]): ConversationQuery[]`；同步；新增 | 从消息数组派生 query 列表 | 纯函数；按 `messages` 顺序；规则见 5.11；`key` 取 `getMessageRenderKey(message)` |
| `features/chatTimeline/conversationQueries.subscribeConversationQueries` | `(sessionId: string, listener: () => void): () => void`；同步；新增 | 订阅某会话 query 修订号变化 | 修订号由宿主在检测到 query 集合变化时推进；返回取消函数 |
| `features/chatTimeline/timelineNavigation.requestTimelineReveal` | `(sessionId: string, key: string): TimelineRevealRequest`；同步；新增 | 登记待定位请求 | 同一会话只保留最新一条；带自增 `nonce` 供消费方去重 |
| `features/chatTimeline/timelineNavigation.getPendingTimelineReveal` | `(sessionId: string): TimelineRevealRequest \| null`；同步；新增 | 读取待定位请求 | 被 `settleTimelineReveal(sessionId, nonce)` 清除；`nonce` 不匹配时不清除 |
| `App.tsx` `revealConversationMessage` | `(sessionId: string, key: string): Promise<boolean>`；异步；新增 | 执行定位流程 | 目标会话不是当前会话或 `messages` 中无对应行时返回 `false` 且无副作用；否则依次登记定位请求、发布历史批次（见 5.7），返回 `true` |
| `components/ChatPanel/VirtualTimeline`（组件属性） | `revealRequest?: { key: string; nonce: number } \| null`、`highlightKey?: string \| null`、`onRevealSettled?: (key: string, nonce: number) => void`；新增 | 目标行出现在 `items` 中时滚动并回调 | 属性均可省略，省略时行为与现在完全一致 |

### 5.3 接口定义与消息契约

以下为本次新增的页内插件宿主契约草案，随实施同步到 S_01。

| 入口 / 消息 | 调用方 / 消费者 | 输入与成功结果 | 失败语义 |
| --- | --- | --- | --- |
| `ops.conversation.queries(): Promise<ConversationQuery[]>` | 会话作用域的页内插件处理器 | 无参数；成功返回当前会话全部已加载的 query（含未发布批次），按时间顺序 | 非会话作用域抛错；处理器结束后 `ops` 失效，沿用现有规则 |
| `ops.conversation.reveal(key: string): Promise<boolean>` | 会话作用域的页内插件处理器 | `key` 为 `queries()` 返回项的 `key`；成功滚动并返回 `true` | `key` 不是当前会话的 query 时返回 `false`，无副作用；非会话作用域抛错 |
| `registerWsEventHandler('conversation.queries', handler, { viewId })` | 会话视图的页内插件 | 宿主在会话 query 集合变化时调用 `handler(frame, ops)`，`frame.payload` 为 `{ session_id, revision }` | 视图卸载或切换会话后不再投递；投递由宿主直接完成，不依赖 WebSocket 连接状态（真实帧在断线后不投递，宿主事件没有这一限制） |

`ConversationQuery` 字段：

| 字段 | 类型、必填与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- |
| `key` | string，必有 | 等于时间线行 key | 定位时回传给 `reveal` |
| `id` | string，必有 | 等于 `message.id` | 消息标识 |
| `text` | string，必有 | 空白折叠为单空格；超过 120 个字符截断并追加省略号 | 供列表展示的预览 |
| `timestamp` | string，必有 | 消息的 ISO 时间 | 排序与展示 |
| `historyBatchSeq` | number，可缺省 | 缺省表示实时消息 | 所在历史批次 |
| `attachments` | number，必有，默认 0 | 不小于 0 | 随消息发送的图片与文件数量 |
| `supplemental` | boolean，必有 | — | 是否为对执行中任务的补充输入 |

### 5.5 数据模型与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 会话消息 | 当前会话的全部已加载消息，按会话隔离 | chatStore `runtimes[conversationId].messages` | 由现有流程维护，本设计只读 |
| query 列表 | 消息的派生视图，不持久化 | 每次调用 `queries()` 时重新计算 | 无需释放 |
| 待定位请求 | 每个会话至多一条，仅内存 | `timelineNavigation` | 定位被时间线消费后清除；会话删除时一并清理 |
| 插件页签与搜索词 | 页签状态由现有插件页签 store 持久化；搜索词只在插件模块内存中，按会话隔离 | 现有插件页签 store / 插件模块 | 切换会话或刷新页面后搜索词清空 |

### 5.7 正常执行流程

1. 用户点击聊天头部「对话定位」。宿主调用 `openPanel({ packageId, instanceKey })`，右侧工作区展开并激活插件页签。
2. 页签挂载后宿主向插件视图发送 `ui.ready`；插件调用 `ops.conversation.queries()` 并渲染 `Panel`：
   搜索框与按顺序排列的 query 列表。
3. 用户点击某一行。插件的 `ui.click` 处理器调用 `ops.conversation.reveal(key)`。
4. 宿主在当前会话的 `messages` 中找到该行，随即登记定位请求。`ChatPanel` 在收到请求的订阅回调里，
   与登记处于同一个调用栈，把「用户已向上滚动」标记置为真、「保持贴底」标记置为假，并把请求传给时间线。
5. 若目标行的 `historyBatchSeq` 高于 `publishedBatchSeq`，宿主循环把 `publishedBatchSeq` 加一并等待下一帧，
   直到等于目标批次；全程置 `historyPrepending`。
6. 目标行进入 `items` 后，`VirtualTimeline` 调用 `scrollToIndex` 并回调已处理；`ChatPanel` 给该行加高亮，
   约 1.2 秒后清除。

先登记请求、再发布历史，是为了在历史发布结束、自动滚底逻辑重新生效之前，聊天区已经知道用户要离开底部。
7. 期间若有新提问或历史批次入库，宿主投递 `conversation.queries`，插件重新拉取并重绘列表。

### 5.8 异常、中断与重试处理

- 目标无效：`key` 不属于当前会话（例如列表过期后用户才点击）时 `reveal` 返回 `false`，视口与历史发布状态都不变。
  插件应据此重新拉取列表。
- 发布历史期间切换会话：`historyPrepending` 只对当前显示的会话生效；流程继续推进目标会话的
  `publishedBatchSeq`，但结束时若目标会话已不是当前会话，就清除已登记的请求并返回 `false`，
  避免用户切回该会话时视口突然跳动。
- 定位请求未被消费：时间线未挂载（例如静态预览）时请求一直保留，下一次该会话的时间线挂载后消费；
  同一会话的新请求覆盖旧请求。
- 历史后台预取失败：此时 chatStore 只有部分批次，列表只覆盖已加载的 query；页面仍显示现有的
  「加载更多」重试入口，本设计不额外处理。
- 插件加载失败或未提交首帧：头部按钮不显示（I-04 的可用性判断），其余聊天功能不受影响。

### 5.9 并发与一致性

- 定位与自动滚底：两者都通过 ChatPanel 的 `userScrolledUpRef` / `stickToBottomUntilStableRef` 协调。
  `ChatPanel` 在收到定位请求的订阅回调里同步把前者置为真、后者置为假，与登记请求处于同一个调用栈；
  程序化滚动触发的 `scroll` 事件会得到相同结果，因此即使流式输出在同一帧改变了内容高度，
  ResizeObserver 也不会把视口拉回底部。请求先于历史发布登记：发布结束、`historyPrepending` 复位时，
  `ChatPanel` 会重新执行一次自动滚底判断，此时标记已经是「用户已向上滚动」，不会滚到底部。
- 定位与「加载更多」：若目标行是已发布历史中的第一行，定位后视口位于顶部，`handleScroll` 会像用户手动滚到顶一样
  再发布一批历史；虚拟列表负责保持当前行位置，不影响定位结果。
- 列表与时间线的一致性：两者都从同一份 `messages` 派生，`queries()` 与渲染在同一事件循环内读取同一 store，
  不存在跨进程副本。

### 5.11 按需专项设计

**query 收录规则**（`selectConversationQueries`）。按 `messages` 顺序选取满足以下条件的消息：
`role === 'user'`，且不同时满足以下任一排除条件：

| 排除条件 | 依据 |
| --- | --- |
| `isA2UIClientEventContent(content)` 为真 | 时间线不渲染此类消息（`features/chatTimeline/buildTurnTimeline.ts`） |
| `isCompactTaskStatus` 为真 | 仅用于恢复任务进度，不作对话展示 |
| `automation` 存在 | 心跳任务的自动轮次，不是用户输入 |
| `crossSession` 存在 | 来自其他会话的后台请求 |
| `isCommandOutput` 为真 | 斜杠命令的结果展示，不是提问 |
| `presentation === 'tool_result'` | 委派 Agent 交付的结果 |

对执行中任务的补充输入（`supplementalInput`）保留，并标记 `supplemental: true`。
从父会话继承的历史消息（`forkedFromSessionId`）在时间线上可见，因此保留。

**内置插件包结构**：

```text
jiuwenswarm/resources/builtin_extension_pks/conversation-navigator/
  manifest.json     # package.domain = webui；frontend.entry = assets/index.mjs
  assets/index.mjs  # register(registrar)：ui.ready / conversation.queries / ui.change / ui.click
  README.md
  README_EN.md
```

`ui.items` 包含一条 `web.slot.contribution`：`slot` 为 `conversation.panel.right`，`scope` 为 `session`，
`renderer` 为 `{ "kind": "webui-tree" }`。渲染树根为 `Panel`（`title` 为双语对象，`icon` 为白名单图标 `list`），
内容为纵向 `Box`：搜索 `Input`、可滚动的列表、无 query 或无匹配时的 `Empty`。每一行是一个 `Button`（`type: "text"`），
绑定 `ui.click`，`args` 携带该行的 `key`。列表最多渲染 300 行，超出时在顶部提供「显示更早」按钮，
以留在协议的节点预算内。插件调用 `ops.conversation.queries()` 失败时（例如所在界面没有提供这项能力），
显示空态并向控制台记录，不向宿主抛出异常。

**安全与授权边界**：`ops.conversation.*` 只作用于调用它的视图所在的会话，宿主以 `ops.page.sessionId`
为唯一依据，插件不能指定其他会话。`reveal` 只能改变视口位置与历史发布进度，不能修改消息或触发发送。
内置插件与其他页内插件运行在同一信任边界内，不新增权限。

## 6. 影响面与实施设计

### 6.1 实施单元与必要依赖

| 实施单元 | 模块 / 文件或符号 | 行为边界与责任 | 必要前置 / 独立验证边界 |
| --- | --- | --- | --- |
| I-01 | 新增 `src/features/chatTimeline/conversationQueries.ts`、`timelineNavigation.ts` | query 派生、修订号订阅、待定位请求 store | 无；纯函数单测（DQ-V-08） |
| I-02 | `src/App.tsx`（`revealConversationMessage`）；`src/components/ChatPanel/{VirtualTimeline.tsx, MessageList.tsx, index.tsx, ChatPanel.css}` | 发布历史批次、滚动到目标行、高亮、滚动意图同步 | I-01；虚拟列表单测与真实浏览器验证（DQ-V-02 ~ 04） |
| I-03 | `src/features/webuiExtensionsV2/{extensionSdkTypes.ts, webuiOps.ts, pageInstances.ts, pageWsEvents.ts, WebUIExtensionView.tsx, WebUIExtensionRoot.tsx}`；`src/features/webui/react/useWebUIPanels.tsx` | `ops.conversation.*` 与 `conversation.queries` 事件的接线 | I-01、I-02；页内实例与 WS 订阅测试（DQ-V-05、DQ-V-06） |
| I-04 | `src/App.tsx`、`src/components/ChatPanel/index.tsx`、`src/i18n/locales/{zh,en}.json` | 头部按钮、可用性判断、打开页签 | I-03；i18n 检查与真实浏览器验证（DQ-V-01、DQ-V-07） |
| I-05 | 新增 `jiuwenswarm/resources/builtin_extension_pks/conversation-navigator/` | 插件包：清单、入口模块、说明 | I-03；插件模块单测与重启后的真实验证（DQ-V-01、DQ-V-06） |
| I-06 | S_01 宿主契约、`jiuwenswarm/extensions_v2/webui/README.md` 与 `README_EN.md` | 契约与插件作者用法 | 与 I-03 同一变更 |

实施顺序 I-01 → I-02 → I-03 → I-04 与 I-05 → I-06。I-02 与 I-03 各自可以独立用单测验证，
但只有全部完成后才能进行第 8 章的整体验收。

### 6.2 文档同步

- spec：S_01 WebUI 插件宿主契约新增 `ops.conversation.*` 与 `conversation.queries` 宿主会话事件。
- 架构 / 模块约定：无变化。右侧工作区插件页签的既有规则（F_03）不变。
- 开发计划：无独立计划；实施记录与验收证据由后续 F 实施记录维护，关联本设计。
- 其他入口：`jiuwenswarm/extensions_v2/webui/README.md` 与 `README_EN.md` 增加用法示例；
  前端 `zh.json` / `en.json` 新增头部按钮文案 `chatUi.conversationNavigator`；内置插件自带双语 README。

## 7. 兼容与迁移

- 影响对象：已安装的第三方页内插件、既有会话、其他使用 `ChatTimelineList` 的静态视图。
- 处理策略：`ops.conversation` 是新增的命名空间，现有插件不调用则不受影响；`registerWsEventHandler`
  新增一个可订阅的事件名，不改变已有事件名的投递；`VirtualTimeline`、`ChatTimelineList`、`MessageList`
  的新属性均可省略，省略时行为与现在一致；历史发布流程复用现有的单批发布，不改变存储格式。
- 内置插件随应用首次启动自动安装，无需用户操作；回退代码后已安装的插件副本由现有的内置插件管理流程清理。

## 8. 验证设计与通过条件

验证 ID 前缀 `DQ` 对应本设计 `D-20261230-0311-conversation-query-navigator`。

### 8.1 整体验收与验证条件

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| DQ-V-01 | 个人版，已有 3 轮以上对话的会话 | 点击聊天头部「对话定位」按钮 | 右侧工作区展开并激活「对话定位」页签；列表按顺序显示每条用户 query 的预览；搜索框输入关键字后只剩匹配项 | 真实浏览器 |
| DQ-V-02 | 同上 | 点击列表最后一条 | 时间线滚动到该条用户消息所在行，该行高亮约 1.2 秒后恢复 | 真实浏览器 |
| DQ-V-03 | 会话历史超过 3 批（150 条以上消息），且早期批次尚未发布 | 点击列表中位于未发布批次的 query | 历史发布到该批次，时间线停在目标行并高亮；期间不出现视口跳动到底部 | 真实浏览器 |
| DQ-V-04 | Agent 正在流式回答 | 点击列表中较早的一条 | 视口停在目标行，后续输出不把视口拉回底部 | 真实浏览器 |
| DQ-V-05 | 页内视图分别处于会话作用域与应用作用域 | 调用 `ops.conversation.queries()` 与 `reveal()` | 会话作用域返回列表、定位成功；应用作用域抛出宿主的不可用错误 | 前端单测（页内实例测试） |
| DQ-V-06 | 插件视图已订阅 `conversation.queries` | 当前会话新增用户消息；写入一批历史；仅更新流式正文 | 前两者各投递一次事件；流式正文增量不投递 | 前端单测（WS 订阅测试） |
| DQ-V-07 | 新建会话；企业版；`auto_harness` 模式；插件未加载 | 查看聊天头部 | 不显示「对话定位」按钮，其余头部按钮不受影响 | 前端单测 + 真实浏览器（企业版按环境可用性记录） |
| DQ-V-08 | 含补充输入、心跳自动轮、跨会话后台请求、斜杠命令输出、A2UI 客户端事件的会话 | 调用 `selectConversationQueries` | 只收录真正的用户提问；补充输入带 `supplemental: true`；顺序与 `messages` 一致 | 前端单测 |
| DQ-V-09 | 在会话 A 打开页签后切换到会话 B | 查看列表 | 列表只显示会话 B 的 query；搜索词不跨会话保留 | 真实浏览器 |
| DQ-V-10 | 列表过期后点击已不存在的行 | 调用 `reveal` | 返回 `false`，视口与历史发布状态不变 | 前端单测 |

### 8.2 回归范围

既有测试套件保持通过：虚拟列表（`npm run test:virtual-timeline`）、时间线派生
（`npm run test:build-turn-timeline`）、页内实例（`npm run test:webui-page-instances`）、
WS 订阅（`npm run test:webui-ws-events`）、插件页签（`npm run test:webui-plugin-panels`）、
locale 检查（`npm run test:i18n-locales`）与 TypeScript 类型检查。真实浏览器验证需在完整重启应用后进行，
因为内置插件在重启时安装。

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| 目标行之前有大量未测量行，`scrollToIndex` 的估算偏移与实际相差较多 | 定位后目标行不在视口顶部 | 依赖 virtual-core 的 `scrollState` 校准；D-02 的高亮帮助用户确认落点 | DQ-V-03，在长历史会话中实测 |
| 插件首帧提交晚于头部按钮的首次渲染 | 按钮短暂不显示 | 可用性判断随发现结果更新，发现后自动出现 | DQ-V-01 |
| 内置插件在开发期每次修改都需重启 | 开发效率 | 界面逻辑以单测先行覆盖，再用浏览器验收 | I-05 的单测 |

### 9.2 已知设计限制

- 仅个人版、非 `auto_harness` 模式、个人版聊天页可用；企业版、群聊工作区不提供本功能。
- 列表只覆盖已写入 chatStore 的历史；后台预取失败时不含未加载批次。
- 只定位用户提问，不提供助手回复或工具过程的定位。
- 定位会顺带发布目标之前的全部历史批次，这与用户手动多次「加载更多」的效果相同，但发生得更集中。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-31 | 需求提出人（实测反馈） | 面板位置与内置插件开关 | 采纳，按反馈修订 | ①「对话定位」不作为右侧工作区页签，改为浮在对话区域右侧中部的面板：由聊天头部按钮切换、面板内关闭按钮收起，覆盖在消息之上、不挤占对话宽度；该插件的面板不再进入工作区的页签发现。② 内置 WebUI 插件可在「扩展 → 我的扩展 → 插件」查看详情并开关，开关保存在用户配置 `extensions.builtin_webui_disabled`，关闭后 WebUI 发布不再包含该插件、头部入口随之消失。第 2.2、2.3、4.2（D-04）、5.1、5.7、5.11、6.1（I-04）及第 8 章中关于「右侧工作区页签」的表述以本条为准；D-01、D-02、D-03、D-05 及 `ops.conversation.*` 契约不变。 |
| 2026-12-31 | 需求提出人（第二轮实测反馈） | 入口形态与列表高度 | 采纳，按反馈修订 | 取消聊天头部按钮与点击切换：会话有两问以上时自动在对话右侧中部显示竖向刻度导航（每个提问一个刻度，当前阅读位置的刻度加长，点击刻度即可定位），鼠标悬停或键盘聚焦时展开提问列表（仍由内置插件渲染），移开后收回；提问列表高度固定为约十条，超出部分在列表内滚动。D-04 及第 8 章 DQ-V-01、DQ-V-07 中关于头部按钮的表述不再适用；D-04 的「入口由宿主发起」改为「入口由宿主常驻呈现」。 |
| 2026-12-31 | 需求提出人（第三轮反馈） | 展开形态与横线 | 采纳，按反馈修订 | 展开的列表包含刻度：列表每一行行尾的横线由内置插件用视图样式表绘制，右缘与收起时的刻度对齐，列表像从横线里长出来；横线长度分三档：默认 10px、悬停 16px、当前阅读位置对应的提问 22px。为此宿主新增合成帧 `conversation.current_query`，`ops.conversation.queries()` 的每项新增可选字段 `active`；行高定为 28px 并与刻度间距一致，列表不显示滚动条。检视修正：5.11 的「显示更早」由一次展开更多行改为翻页（每页 300 行），整棵树始终不超过协议的 512 个节点。5.3 的字段表与宿主会话事件以本条及 S_01 为准。 |

尚未进行设计评审。2026-12-30 已与需求提出人确认实现路线（插件方式）与先形成设计文档两项前提。

## 11. 参考与交接

- 关联契约与设计：[S_01 WebUI 插件宿主契约](../../../specs/jiuwenswarm/channels/web/S_01_webui_plugin_host.md)、
  [F_03 右侧工作区插件页签](../../../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_03_plugin-panel-launcher.md)、
  [内置系统插件交付](../../../../../docs/zh/extension/内置系统插件.md)。
- 开发交接：按 6.1 的 I-01 至 I-06 实施；整体验收以第 8 章为准；待决问题见第 3 章。
  实施前需定稿内置插件的包标识与视图标识。
- 关联实施归档：尚无。
