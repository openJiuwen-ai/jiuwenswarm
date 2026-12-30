---
id: D-20261230-1526-enterprise-session-authorization-mode
type: D
title: 企业版会话页「默认权限 / 完全授权」两模式移植到 develop
slug: enterprise-session-authorization-mode
status: in-development
stage: active
approved-date: 2026-12-30
author: yuzengjie01
author_email: yuzengjie@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
domain: security
modules: [agent-harness, agent-server, web-ui]
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/session_authorization.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permission_runtime.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permission_compose.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permissions_config_rpc.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/server/dispatch.py
  - jiuwenswarm/server/handlers/permissions.py
  - jiuwenswarm/server/management/authorization.py
  - jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/PermissionWarningDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/config/chatConfig.tsx
  - jiuwenswarm/channels/web/frontend/src/features/enterprisePermission/enterprisePermissionState.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
tags: [permissions, enterprise]
scope: 企业版会话级授权模式的存储、宿主裁决、RPC 与会话页入口在 develop 的落地，以及配套的网关路由
related: []
---

# 企业版会话页「默认权限 / 完全授权」两模式移植到 develop 设计方案

## 1. 设计定位与阅读说明

本文说明把 issue #6954 的能力落到 develop 的依据、范围与取舍。能力的判定规则不在本文重复定义：
当前有效契约见规约 [S_01_session-authorization-mode](../../../specs/jiuwenswarm/agents/harness/common/rails/permissions/S_01_session-authorization-mode.md)，
实际实现与验证记录见实施记录
[F_20261205_1846_enterprise-session-permission-mode](../../../feature-impl/F_20261205_1846_enterprise-session-authorization-mode_enterprise-session-permission-mode.md)。

## 2. 背景、目标与范围

### 2.1 背景与问题

已核实的事实（2026-12-30）：

- issue #6954 要求企业版会话页提供「默认权限 / 完全授权」两档：完全授权减少常规操作的重复确认，
  但危险操作仍然确认，权限护栏不关闭。
- 该能力已在 dev-stable 合入（!11673，提交 `3bcd109de3`）。develop 上没有这次提交，也没有等价实现。
- develop 现有的会话权限档位（默认权限 / 智能审批 / 完全访问权限）只对个人版开放：企业版不显示该选择器，
  后端对企业版忽略会话权限选择；其中「完全访问权限」会关闭整个权限边界，与 issue 的要求相反。
- 原作者已向 develop 提交移植 MR !12168（提交 `356d81a416`，最后一轮 CI 通过），之后停滞：它与最新的 develop
  有冲突，审核者在 2026-12-18 评论「主干上未感知的需求，dev_stable的适配请提到对应分支」。
- 企业版默认经 Gateway 走 HTTP。Gateway 源码自 2026-11-04 起位于 agent-gateway 仓，本仓只以钉版依赖引用。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为（develop） | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 企业版会话页 | 没有授权模式选择器 | 显示「默认权限 / 完全授权」两档；进入会话后显示的是服务端保存的模式 |
| 会话处于「完全授权」，工具命中常规基线 ASK | 逐次弹窗确认 | 不弹窗，每次调用单独放行，不写入授权记忆 |
| 会话处于「完全授权」，工具命中红线（显式规则、内置高危命令、敏感路径、任意带参数的 `rm` 等） | 逐次弹窗确认 | 仍然逐次弹窗确认 |
| 切回「默认权限」 | 不适用 | 立即恢复逐次确认；其它会话不受影响 |
| 企业版定时任务（cron）命中常规基线 ASK | 直接拒绝，任务无法继续 | 自动放行常规操作 |
| 企业版定时任务（cron）命中红线 | 直接拒绝 | 直接拒绝，并记录审计日志 |

### 2.3 本次范围与非目标

本次包含：

- 本仓：授权模式的存储与持久化、合成时的会话级补齐规则、宿主确认回调的裁决、cron 无人值守派生、
  两个 RPC 及其分发与 HTTP 映射、会话页的选择器与风险确认框。
- agent-gateway 仓：两个 RPC 的北向 HTTP 路由、南向映射与转发登记（配套 MR，与本仓先后合入）。

本次不包含：

- 个人版权限档位的任何行为变化。
- 智能审批（issue #6274）。
- 跨会话、跨用户的永久授权规则（issue #5910 已确定企业版不支持）。

## 3. 设计约束、假设与待决问题

- 架构依据：权限判定由引擎按管理员的真实配置完成，宿主只在引擎返回 ASK 之后裁决；判定顺序本身在
  agent-security，不在本次修改范围。
- 已确认约束与依赖：
  - develop 的维护者尚未认可在本分支接收该需求（见 2.1 的审核意见）。本设计按仓库维护者
    yuzengjie01 在 2026-12-30 的决定推进：新提 PR 移植到 develop，网关仓一并合入。
  - 网关路由在 agent-gateway 仓交付。只合入本仓时，企业版页面在网关支持之前不能读取或切换授权模式。
- 关键假设：工具调用的执行上下文能解析出当前租户的会话目录。本仓既有的会话读写（例如
  `lifecycle.raw_metadata`）依赖同一前提，本次沿用，不另建传递通道。
- 待决问题：无。

## 4. 总体方案与设计取舍

### 4.1 方案概览

前端选择档位后调用 RPC，AgentServer 校验会话存在与请求身份，把模式写入进程内存和会话目录下的独立文件。
每次权限判定时，引擎按管理员的真实配置返回结果；宿主确认回调根据引擎给出的命中来源，区分常规基线与红线：
常规基线在完全授权或定时任务下放行一次，红线在交互会话中照常弹窗，在定时任务中直接拒绝并记录审计。

### 4.2 关键决策

#### D-01 沿用 dev-stable 已评审的判定口径

- 选择与依据：完全授权不改写管理员的 `tools` / `defaults` / 规则 / 各类守卫配置，只追加一条会话级规则，
  让任意带参数的 `rm` 保持确认；常规基线 ASK 由宿主逐次放行。该口径经过 dev-stable 的 !11673 多轮检视。
- 代价与成立条件：引擎返回的命中来源必须可信。引擎调整命中来源的命名时，需要重新核对常规基线的判定。
- 实现体现：规约 S_01 的不变量部分；实施记录第 2、3、5 节。

#### D-02 以 !12168 为基础变基，不重新实现

- 选择与依据：!12168 是原作者按 develop 结构完成的移植，经过检视和 CI。2026-12-30 在最新 develop 上
  将其提交变基并解决冲突，比另写一份实现更可靠，也便于检视对照。
- 代价与成立条件：提交保留原作者署名；变基后的适配（冲突解决、文档规范调整）单独提交，便于区分。
- 实现体现：实施记录「依据与范围」。

#### D-03 网关路由在 agent-gateway 仓配套交付

- 选择与依据：Gateway 源码不在本仓。agent-gateway 已有补齐协议方法成员、登记转发和北向路由的现成做法，
  按同一方式增加两个方法即可，不需要修改协议包。
- 代价与成立条件：两个仓的 MR 需要先合网关、再合本仓；本仓暂不调整网关的钉版，待网关 MR 合入后另行更新。
- 实现体现：agent-gateway 的配套 MR；本仓的 `pod_rest_map.py` 与前端路由表。

#### D-04 一并移植定时任务的无人值守行为

- 选择与依据：dev-stable 的实现把 cron 派生与完全授权共用同一套宿主裁决。仓库维护者 yuzengjie01 在
  2026-12-30 确认一并移植，使 develop 与 dev-stable 的企业版行为一致。
- 代价与成立条件：这会改变 develop 上企业版定时任务命中 ASK 时的行为：常规操作由拒绝变为放行；
  红线仍然拒绝，另外记录审计日志。
- 实现体现：实施记录第 6 节。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-02：按最新 develop 从零重写 | 不依赖 !12168，直接实现 | 重复已有实现，检视成本更高 | !12168 的实现被认定不可用时 |
| R-02 / D-02：不新提 PR，直接推进 !12168 | 保留原 MR，避免重复 | 维护者在了解 !12168 存在后决定新提 PR | 维护者改变决定 |
| R-03 / D-01：复用个人版的会话权限档位 | 在既有档位上增加一档 | 需要改动个人版的共用逻辑；现有「完全访问权限」语义相反 | 个人版与企业版统一权限模型时 |

## 5. 详细设计

模块职责、不变量、接口字段与异常分支以规约 S_01 为唯一来源，本节只说明本次移植新增的外部约定：

| 入口 | 调用方 | 输入与成功结果 | 失败语义 |
| --- | --- | --- | --- |
| `permissions.session.authorization_mode.get` | 企业版会话页 | `session_id`；返回会话的授权模式及其来源 | 会话不存在返回 `NOT_FOUND`；身份不一致返回 `FORBIDDEN` |
| `permissions.session.authorization_mode.set` | 企业版会话页 | `session_id` 与 `mode`；返回是否已持久化 | 非法模式返回 `BAD_REQUEST`；写入失败返回 `INTERNAL_ERROR` |
| `GET` / `POST /permissions/session-authorization-mode` | 企业版前端（经 Gateway） | 与上述两个 RPC 一一对应 | 透传 RPC 的错误码 |

## 6. 验证设计

| 验证项 | 通过条件 | 验证方式 |
| --- | --- | --- |
| 常规基线放行、红线保留确认 | 完全授权下，常规工具的 ASK 被逐次放行；红线 ASK 仍进入审批 | 用真实引擎和 shipped 配置的单元测试 |
| 定时任务无人值守 | 常规 ASK 放行；红线 ASK 不产生审批卡，记录审计日志 | 宿主确认回调的单元测试 |
| 授权模式的持久化与撤销 | 重启后可恢复；切回默认权限后不再放行 | 授权模式存储的单元测试 |
| RPC 的归属校验 | 非归属身份被拒绝；会话不存在时读取和写入都明确失败 | RPC 分发的单元测试 |
| 前端选择器 | 类型检查通过；状态解析与在途请求顺序符合预期；个人版档位行为不变 | 类型检查与 Node 测试 |
| 企业版页面联调 | 经 Gateway 切换档位后，首条消息即按所选模式执行 | 需要企业版测试环境；本地未执行 |

本机无法运行企业版的多租户与网关链路，上表最后一项需要在测试环境完成后再确认交付。

## 7. 关联

- 实施记录：[F_20261205_1846_enterprise-session-permission-mode](../../../feature-impl/F_20261205_1846_enterprise-session-authorization-mode_enterprise-session-permission-mode.md)
- 当前规约：[S_01_session-authorization-mode](../../../specs/jiuwenswarm/agents/harness/common/rails/permissions/S_01_session-authorization-mode.md)
- 外仓协作：agent-gateway 仓的配套 MR（两个 RPC 的北向路由、南向映射与转发登记）。
- 需求与来源：issue #6954；dev-stable 的 !11673；develop 的 !12168。
