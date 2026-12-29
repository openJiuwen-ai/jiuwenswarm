---
id: F_20261224_1026_session-create
title: 会话创建前的插件扩展点
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
  - agent-runtime
  - session-management
files:
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/runtime/group_service.py
  - jiuwenswarm/extensions_v2/event_types/session_create.py
  - jiuwenswarm/server/runtime/session/create_events.py
  - jiuwenswarm/extensions_v2/handler_ops/session_ops.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - examples/extensions_v2/session_create/extension.py
designs: [D-20261223-1209-session-create]
---

# 会话创建前的插件扩展点

[创建生命周期设计](../designs/active/D_20261223_1209_session-create/design.md) · [事件契约](../specs/jiuwenswarm/extensions_v2/S_28_session-create.md)

## 1. 创建调用链

1. 客户端使用原有的 `session.create` 或 `POST /api/v1/sessions`。创建请求和回执格式保持不变。
2. `RuntimeSessionProvisioner` 在原有创建校验通过后，统一用 `deprecate_mode(canonical_mode)` 得到事件的 `mode`，与 `work_mode` 一起匹配订阅并传给 Handler。原有路由和预热仍使用原来的模式值。无匹配时不构造事件。独立群聊 `group.create` 通过内部 `is_group_chat` 标记保留自己的生命周期。
3. `AgentManager` 沿用原有的创建令牌判重。有匹配订阅时，相同令牌的请求串行通过创建检查，避免异步 Handler 等待期间另一请求重复执行。
4. 仅当已分配 ID 且需要首次写入时，`before_create` 绑定 `SessionContext` 并触发事件。USER 和可选 BUILTIN 可以继续或拒绝，默认 CORE 返回 `True`。创建事件将 Handler 异常转换为拒绝，避免通用总线跳过失败的检查。
5. 完整事件链放行后，平台将插件提交的字段交给 `init_session_metadata`，与原有元数据一起首次落盘。集群随后沿用 `_prepare_create_owner` 和 TeamManager 的 `prepare_session_switch`。拒绝时丢弃暂存字段，跳过团队准备，走既有清理路径。插件自己的外部操作由插件管理。

## 2. 当前会话的字段写入和查询

`register_session_ops` 直接登记 `ops.session.update_metadata(fields)`。宿主检查当前插件调用和绑定会话，复制 JSON 对象。该方法无需另行订阅写入事件。

- 同一会话的插件共享 `metadata.json` 的 `extension_data` 对象。插件直接提供键值，同名键最后写入的值生效。即使字段名为 `session_id`、`model_selection` 或 `title`，它也只会成为这个对象的成员。
- 在创建链内，`stage_metadata` 按当前创建尝试收集字段。`before_create` 离开时解除绑定。`init_session_metadata` 在有非空数据时加入 `extension_data`，沿用原有配额检查和首次保存。拒绝创建时丢弃暂存字段。
- 在已有会话中，`patch_extension_data` 在线程中依次取得项目锁和会话锁，检查会话生命周期，读回最新文件，只合并 `extension_data` 的指定键。通过 `_atomic_write_metadata` 保存后清除读取缓存。平台后台写入保留最新的扩展数据，避免旧快照覆盖插件的更新。
- 2026-12-26 补充读取。保存后，插件通过 [`ops.session.metadata()`](../specs/jiuwenswarm/extensions_v2/S_27_session-metadata.md) 读取同一份存档中的 `extension_data`。没有扩展字段时保留原有返回结构。

## 3. 验证

[!13202 的验证说明](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13202/discuss) 将扩展字段查询的定向验证定位到 `d81c36d1a3`，会话元数据、查询事件与会话创建共 121 项通过。使用 Core `f0f93583` 和 Gateway `6a8cb5f3` 扩大复测范围后，2545 项通过，另有 1 项因 Windows 环境限制跳过。此前使用本地 Gateway `1389f8c4` 时，6 个 `session.state` 用例导入失败，切回锁定版本后这 6 项均通过。

- [创建测试](../../../tests/unit_tests/runtime/test_session_create_provisioner.py)覆盖预热命中、集群准备前保存、仅订阅时不生成空字段、并发重试和拒绝后释放占用。
- 在隔离 Worker 上通过 HTTP 和 WebSocket 验证 Code 模式下的 `agent.plan`、`code.plan`、`agent.code.plan` 均命中同一个精确订阅。用同一令牌并发提交新旧名称，放行时只创建一次，拒绝时两次请求均失败且无存档。
- 在隔离进程中验证 Work、Code 下单 Agent、集群和 PTC 的普通及计划模式，另含 Design 和独立 Normal，共 14 种。按原有条件启用 PTC、创建 Design 项目。无订阅均可创建，通配订阅首次保存前各触发一次，同令牌重试不重复触发。换成拒绝插件后，14 种均无存档。
- 同时安装三个插件。订阅 `{}` 的 Handler 仅在 `agent.code.plan` 写入字段，另外两个插件分别以 `work_mode=code`、`mode=team.design` 匹配 6 种和 1 种模式。
- [元数据测试](../../../tests/unit_tests/extensions_v2/test_session_metadata.py)核对空写入、同名键覆盖、对象整体替换、写入空值、平台字段保持不变，以及旧快照写回时保留最新的扩展数据。
- 在同一 Worker 安装创建和[查询示例](../../../examples/extensions_v2/session_metadata/README.md)。旧会话执行 `/session_metadata` 返回原有 24 个字段。新会话读到 `extension_data.review_stage` 为 `pending`，另一插件将它改为 `done` 后立即可读。修改返回副本中的数组、卸载写入插件后再次查询，存档中的数组和状态保持不变。
- 在隔离的 Windows Gateway、AgentServer Front 和 Worker 上安装[示例插件](../../../examples/extensions_v2/session_create/README.md)，通过 E2A RPC 和 HTTP 创建 Work、Code 单 Agent 和集群会话。每个新会话仅触发一次，首次保存写入 `extension_data.review_stage`。单 Agent 命中预热，集群跳过单 Agent 预热。未安装和卸载后新建会话均无预留字段。
- 在同一会话安装两个不同的插件，分别提交字段。核对共用对象、同名覆盖、其他键保留、创建回执与同令牌重试结果一致。平台标题、标签、模型选择和会话 ID 不变。
- 两个插件通过各自的 `server.run_command` Handler 更新同一个已创建会话，只有扩展字段发生相应变化。继续聊天后字段仍在，另一个会话不受影响。复查 `session.list` 和 Work、Code 的 `project.get_sessions` 均成功。聊天使用本地模拟模型。
- 仅订阅 `team.code.normal` 的插件只命中 Code 集群。同一创建令牌并发请求三次只触发一次。拒绝创建时无存档，解除拒绝后可用原令牌重试。独立群聊 `group.create` 不触发该事件。
