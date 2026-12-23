# 普通会话创建时误触发租户池预热，导致记忆工具可能使用未初始化的 Provider

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-21 |
| 范围 | `handlers/bootstrap.py` 的 `handle_session_create` |
| 关联规约 | [[S_02]]、[[S_03]] |
| 关联问题 | #7899 |

## 现象与根因

普通 Web 会话创建后立即发起对话时，同一会话的 `external_memory_search` 可能注册两次。测试插件在执行工具时偶发报错 `not initialized with a recorder`。

`session.create` 原先无条件调用 `TenantAgentPool.prewarm_session_in_background`。普通会话的首条聊天由 AgentServer 自己的 `AgentManager` 处理，无法复用租户池中的预热实例。两边各自创建了会话适配器和 `MemoryProvider`，并以相同的工具 ID 注册了各自的回调。

工具回调在注册时保存 Provider 引用。对话侧会在 `before_invoke` 中初始化 Provider，预热侧只准备会话。如果预热侧后注册并覆盖对话侧的工具，执行工具时就会调用尚未初始化的预热侧 Provider。注册顺序相反时，对话可能成功，因此仅检查回复内容无法发现重复注册。

## 决策

创建会话时复用聊天路径的 `_uses_tenant_pool(request)` 判断。仅当渠道为 `officeclaw`，或 `agent_id`、`service_id` 至少有一项为非空且非默认值时，才调度租户池预热。保留默认管理器原有的会话预热逻辑。

## 拒绝的方案

- 全部停用租户池预热会使原本能复用预热实例的租户请求重新承担首轮构建开销。
- 在记忆工具回调里切换到当前请求的 Provider 仍会重复构建会话适配器，其他同名工具也可能被覆盖。

## 验证

- 在 `test_agentserver_acp.py` 中验证普通 Web、ACP 和 chat-service 创建会话时不访问租户池，officeclaw 和指定非默认 `agent_id` 的 Web 请求仍调度预热。恢复旧实现后，前三项均因调用租户池而失败。
- 云端运行 `test_agentserver_acp.py`、`test_flash_mode_routing.py`、`test_agent_warm_pool.py` 和 `test_session_prepare.py`，共 232 项通过。
- 使用测试记忆插件核对两个普通 Web 会话，每个会话仅注册一次 `external_memory_search`，四次请求的记忆工具调用均无错误。
