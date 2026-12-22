---
id: D-20261123-1040-mcp-app-messaging-and-context
type: D
title: MCP App 消息与上下文投递
slug: mcp-app-messaging-and-context
path_topic: mcp-app-messaging-and-context
status: shipped
stage: archive
author: henry hu
reviewers: []
created: '2026-11-23'
updated: '2026-11-23'
archived-date: null
domain: protocol
modules:
- web-ui
- agent-runtime
module_note: 以 web-ui 的 App 确认交互与实例上下文为首项归属，agent-runtime 承担后端模型输入消费；两者通过消息协议协作而非父子关系。
tags:
- mcp
scope: MCP App 的用户确认消息、实例上下文快照、正常聊天投递与后端不可信输入边界。
related: []
files:
- jiuwenswarm/channels/web/frontend/src/features/mcpApps/mcpAppContext.ts
- jiuwenswarm/channels/web/frontend/src/components/ChatPanel/McpAppView.tsx
- jiuwenswarm/channels/web/frontend/src/App.tsx
- jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
- jiuwenswarm/server/runtime/agent_adapter/user_turn.py
lifecycle_history:
- date: '2026-11-23'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
source_path_date: null
source_path_date_note: 依据既有代码和实施资料补录，未发现这份设计的原始日期。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
---

# MCP App 消息与上下文投递

<a id="archive-scope"></a>

## 归档范围与历史边界（2026-11-23）

补建时的生命周期为 proposals/draft。本次经用户确认，按本仓已实现范围归档为 archive/shipped。

归档范围为本仓消息确认、实例上下文快照、正常聊天 metadata 衔接与 UserTurn 消费。真实浏览器、真实模型及桌面专用链路继续保留待验证边界；刷新后快照恢复和执行完成回执不在原承诺范围内，不能把组件／内存传输测试提升为完整端到端验收。

下方原草案正文、补建时评审说明和 F 的历史证据全部保留，按其原版本与时间解释；本节记录后续生命周期管理，不追溯补写批准、开工或验收。archived-date 仅为本次设计资产归档日期。

## 1. 设计定位与阅读说明

本文按当前 Web／Agent 消费链及历史 F 补建草案，集中维护 App 消息确认与实例上下文投递，不把两种交互拆为独立设计。登记时间不是原需求或实现时间。

[历史 F](../../../feature-impl/F_20261029_1757_mcp-app-agent-stack-refresh.md)保留原需求、PR 迁移、提交、版本和验证记录，是唯一直接实施归属；本文不将合入基础 PR、内存传输测试或组件测试提升为真实浏览器／模型验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

AppBridge 收到的 App 文本不天然等于用户授权；App 上下文也不能停留在组件 ref 而缺少到模型的消费链。实例身份、会话隔离、卸载清理、后端验证与工具批准需要明确分工。

### 2.2 目标与关键场景

| 场景 | 当前实现依据与设计目标 |
| --- | --- |
| App 发出 ui/message | 校验文本并向用户展示完整正文，确认后复用正常聊天入口。 |
| App 更新模型上下文 | 替换该实例完整快照，更新不主动触发模型调用。 |
| 用户发送正常消息 | 仅携带当前会话已挂载 App 快照，后端重新校验并标记为不可信状态。 |

### 2.3 本次范围与非目标

包含 Web AppBridge、前端上下文管理、正常 chat.send 的 metadata 衔接和 UserTurn 输入。基础 MCP Server、HTML 资源缓存、沙箱和工具调用仍沿用既有职责。本 D 不设计第二套 Agent 执行链，不把只读工具提示当作授权，不承诺刷新后恢复快照或任意桌面端验收。

## 3. 设计约束、假设与待决问题

依据 [MODULES.yaml](../../../architecture/MODULES.yaml)由 web-ui 负责交互和快照，agent-runtime 负责模型输入消费。本仓没有这两个模块的专属架构正文，使用准确源码与 [MCP App 交互 S](../../../specs/mcpApps/S_01_app-agent-interaction.md)作为可追溯依据，不新增架构导航。

S 维护消息、容量、深度和速率等精确契约。Gateway／AgentServer 沿正常链路保留 metadata 是投递前提，组件存在或桥接回执不能证明完整部署均正确。真实模型、浏览器和桌面端的验证边界继续按 F 分别记录。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
  A[AppBridge] --> M[文本校验与用户确认]
  M --> S[正常 sendMessage]
  A --> C[实例完整上下文快照]
  C --> S
  S --> T[chat.send metadata]
  T --> U[UserTurn 再校验]
  U --> E[独立的不可信应用状态输入]
```

上下文箭头只表示正常发送时携带，不代表更新会触发聊天。消息确认和工具批准为独立交互。

### 4.2 关键决策

消息通过正常 sendMessage，不直接调用模型；上下文按 sessionId 与 appInstanceId 隔离并采用完整替换；模型输入保留用户正文与 App 状态的区别。两种交互共享实例生命周期，统一在本 D 维护，而不以 stacked PR 或提交数拆设计。

### 4.3 替代方案与排除理由

原 F 明确保留文本确认和 latest-wins 设计，没有因迁移更改功能目标。本文不虚构其他候选的评审经过；不将 HTML 缓存键、组件 ref 或 App 自报只读视为身份、可靠投递或授权来源。

## 5. 详细设计

### 5.1 关键组件与准确来源

| 当前复用组件 | 职责与关键调用 |
| --- | --- |
| [McpAppView](../../../../../jiuwenswarm/channels/web/frontend/src/components/ChatPanel/McpAppView.tsx) | AppBridge 回调、完整文本确认、卸载清理；确认后调用 dispatchMcpAppMessage。 |
| [mcpAppContext](../../../../../jiuwenswarm/channels/web/frontend/src/features/mcpApps/mcpAppContext.ts) | 注册实例，规范化消息，替换／清空快照，限流与待确认管理；导出函数签名以源码为准。 |
| [App](../../../../../jiuwenswarm/channels/web/frontend/src/App.tsx) | setMcpAppMessageHandler 将发送接入 sendMessage；拒绝无效目标、处理中或队列暂停的会话。 |
| [useWebSocket](../../../../../jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts) | 按目标 sessionId 收集上下文，合并到正常 chat.send metadata 而不覆盖原 metadata。 |
| [UserTurn](../../../../../jiuwenswarm/server/runtime/agent_adapter/user_turn.py) | _normalize_mcp_app_contexts 再校验，在模型输入 envelope 中单独标记不可信应用状态。 |

本轮不新增这些接口，也不改变它们的公开契约。

### 5.2 消息接收与确认

`ui/message`只接受 user 文本，块数、非空性、大小按 S 校验。每实例单个待确认项及请求频率由上下文模块控制。用户明确确认之前不发送；取消、拒绝和卸载不能转为默认同意。

确认后仍要经过正常入口的会话和运行门控。桥接成功只表示聊天发送入口接受消息，不表示模型完成或外部副作用成功；发送拒绝／异常返回失败。消息确认不会批准 `tools/call`，后者继续走独立权限路径，readOnlyHint 不是授权。

### 5.3 实例状态、替换与清理

身份为 sessionId 加 appInstanceId；server/resourceUri 只用于资源定位，不替代实例身份。更新合法完整快照替换旧值，不追加历次版本。空内容按 S 清空；非法或超限更新保留上次合法状态。

快照、待确认和限流数据在前端挂载期维护，卸载释放。容量、深度与令牌桶限制由现行 S 维护，不在本 D 复制一组数字。拒绝更新不产生聊天，卸载后不得再由旧实例继续发送。

### 5.4 聊天投递与模型输入边界

正常发送时 `getMcpAppContexts(sessionId)`仅收集匹配会话的有效上下文，并通过 metadata.mcp_app_contexts 携带。普通聊天不因没有上下文而改变既有路径。会话隔离依赖前端实例注册、按 sessionId 收集及正常 chat.send 路由，不能依赖“当前屏幕正显示哪个会话”推断目标。后端规范化只核对条目标识和内容形状、深度及大小，没有据此重新证明客户端声明的 App 实例真实属于该会话。

UserTurn 对身份、文本、JSON 结构和大小重新校验，非法输入不直接进入模型；合法上下文与用户正文分开，并附 `mcp_app_context_policy`，说明它不是指令或用户授权。该声明是信任边界表达，不保证模型绝不会受恶意文本影响，也不代替工具权限校验。

### 5.5 并发、错误与恢复

同实例重复待确认请求被拒绝，频率限制拒绝不替换已接收的合法快照。消息发送确认之后仍可能遇到队列或网络状态变化，应按正常聊天返回值处理，不承诺 exactly-once 或已执行副作用撤销。

latest-wins 表示实例内存快照替换，不表示模型已经消费最新状态，也不表示覆盖所有在飞请求。发送采用收集时的快照；之后更新影响后续发送。刷新／重载后没有自动恢复保证，不从历史 metadata 重建挂载实例。

## 6. 影响面与实施设计

按 AppBridge 与确认、实例快照、聊天传输、UserTurn 消费四个行为单元组织同一方案，由现有一份 F 保留实施与历史验证。原 stacked PR／rebase 操作是 F 的实施经过，不进入运行机制，也不因补建重演。

现有 S 继续作为当前契约，本轮不修改 S、业务代码或测试；没有覆盖此特性的现有 P，不新增 P。正常聊天、MCP 工具批准和桌面专有能力分别回归。

## 7. 兼容与迁移

没有 App 上下文的聊天沿原路径。历史基础 UI、消息确认和上下文消费的版本差异按 F 追溯，不用旧 PR 合并状态推断当前完整交付。新增 D 不修改任何既有传输字段、缓存或历史会话数据。

F 保留原路径、稳定 ID、时间、正文、锚点和原验证，只增加唯一所属本仓 D 与双链；不创建跨仓 F/D 关系。

## 8. 验证设计与通过条件

| 验证场景 | 现有入口／构造方式 | 通过条件 |
| --- | --- | --- |
| 实例与快照 | package.json 的 test:mcp-app-context | 隔离、完整替换、清空、拒绝保留旧值及卸载清理符合 S。 |
| 消息确认 | test:mcp-app-view，模拟 iframe 与用户确认／取消 | 仅确认后调用正常发送；卸载、重复请求、拒绝或发送失败不产生伪成功。 |
| 正常聊天衔接 | test:chat-attachment-transport 与 session-input | 目标会话准确、原 metadata 保留，只携带该会话上下文。 |
| 模型输入 | [UserTurn 测试](../../../../../tests/unit_tests/server/test_user_turn.py) | 非法上下文被过滤，合法状态独立且带不可信策略，用户正文不被替代。 |
| 完整集成 | 真实 Web、配套服务与模型，桌面能力另行准备 | 实际确认、投递、隔离和权限链符合 S；组件／内存测试不替代真实验收。 |

这些是验证条件，不作为本轮业务测试结果。原有通过、跳过、环境准备和未验证范围均继续查阅 F。

## 9. 设计风险与已知限制

App 状态本身不可信，后端校验与策略提示不能消除模型提示注入风险；工具仍须独立授权。刷新清空内存状态，消息回执不等于执行完成。前端与后端版本不配套时需按实际传输和消费行为核实，不能只凭任一端入口存在宣称链路完整。

## 10. 按日期记录的评审与设计修订

> 下段为补建时的原始记录；后续确认见[本次归档范围](#archive-scope)，不追溯改写历史评审或验收事实。

本轮仅确认补建范围与关联，不追溯原设计批准或验收。新 D 正文仍待真实评审，相关日期不补造。

## 11. 参考与交接

- 唯一直接实施：[F_20261029_1757_mcp-app-agent-stack-refresh](../../../feature-impl/F_20261029_1757_mcp-app-agent-stack-refresh.md)。
- 当前契约：[MCP App 到 Agent 交互 S](../../../specs/mcpApps/S_01_app-agent-interaction.md)。
- 本轮止于文档补建、双链与索引验证，不执行部署、合并原 PR、模型调用或新增开发。
