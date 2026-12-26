---
id: D-20261223-1209-session-create
type: D
title: 在会话创建前开放插件处理
slug: session-create
status: in-development
stage: active
approved-date: 2026-12-25
author: 刘瑜
author_email: liuyu524@huawei.com
reviewers: []
created: 2026-12-23
updated: 2026-12-25
domain: core
modules: [extension-runtime, session-management, agent-runtime]
files:
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/runtime/group_service.py
  - jiuwenswarm/extensions_v2/event_types/session_create.py
  - jiuwenswarm/server/runtime/session/create_events.py
  - jiuwenswarm/extensions_v2/handler_ops/session_ops.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
tags: [session, extensions]
scope: 各模式会话首次写入前的插件处理及当前会话元数据更新
related: []
---

# 在会话创建前开放插件处理

## 使用场景

插件需要在会话创建时拿到平台分配的 ID，执行自己的业务逻辑。例如，日志插件可以记录会话 ID 和模式，其他插件可以为该会话准备自己的数据。用户只需正常新建会话，客户端沿用已有请求格式。

## 处理时机和职责

1. 客户端沿用已有创建接口。Worker 确认会话模式和项目，分配 ID，跳过已有会话。匹配的插件在首次保存会话元数据之前运行，无需先发送消息。
2. USER Handler 从绑定的上下文读取会话 ID，从事件读取平台确认的模式。执行哪些操作由插件自行定义。插件可以继续调用下一层或拒绝本次创建。
3. 默认 CORE 放行。外层 Handler 拿到下游结果时仍可以拒绝，因此插件自己的放行日志只表示本次检查通过。插件自行管理外部操作的清理。
4. 平台等待整条事件链返回。放行后沿用原有保存和回执逻辑。拒绝时结束本次创建，释放占用并跳过首次写入。

## 插件怎样保存字段

USER Handler 通过 `await ops.session.update_metadata(fields)` 向当前会话的 `metadata.json` 写入扩展数据。平台从绑定上下文获取会话 ID。所有插件共用文件中的 `extension_data` 对象，插件自行约定键名、值和用途。

- 首次写入非空字段时才创建 `extension_data`。同名键整体覆盖，缺少的键新增，未提供的键保留。传入 `title` 等同名键只会改变 `extension_data` 内的值，平台原有字段保持不变。
- 在 `session.create` 中，平台先暂存字段，等完整事件链放行后随默认元数据一起首次保存。多次提交同一字段时取最后的值。拒绝时丢弃暂存字段。
- 已有会话在持锁期间读回最新文件，合并字段后原子替换。原有平台写入保留最新的 `extension_data`。缺少存档时不创建会话。

## 范围和验收

创建入口通过原有参数和模式校验后，各模式的新会话都可以触发 `session.create`。平台不维护事件模式白名单。插件可以用 `mode` 或 `work_mode` 匹配订阅，也可以订阅全部模式，在 USER Handler 中选择要执行的操作。事件输入只读。

集群按主会话触发一次，成员启动不重复触发。群聊 `group.create` 复用底层创建流程，保留自己的生命周期。Agent 构建、模型选择、预热复用和配置重载沿用原有流程。写入 Ops 也供其他绑定会话的插件 Handler 使用。

核对未订阅、仅订阅、调用写入、多个插件合并和拒绝创建。确认仅写入扩展数据，更新后实际会话 ID、标题、模型和创建回执保持一致。重试、继续聊天和切换会话不重复触发创建事件。

## 方案确认

2026-12-25 需求方确认开放会话创建生命周期订阅，由插件选择模式。写入 Ops 仅支持向会话共享的 `extension_data` 新增和修改字段，直接使用插件传入的字段名。

2026-12-26 确认通过已有的 `ops.session.metadata()` 查询已保存的扩展字段。没有扩展字段时保持原有返回结构。字段用途由插件自行约定，不增加删除接口。

[实施记录](../../../feature-impl/F_20261224_1026_session-create.md) · [事件契约](../../../specs/jiuwenswarm/extensions_v2/S_28_session-create.md)
