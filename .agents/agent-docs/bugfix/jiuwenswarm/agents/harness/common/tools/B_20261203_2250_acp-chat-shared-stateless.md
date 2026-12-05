---
id: B_20261203_2250_acp-chat-shared-stateless
title: acp_chat 单例未声明 stateless，多成员互相改写 card id 导致收尾后工具失效
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/tools
  - jiuwenswarm/agents/swarm
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/agents/harness/common/tools/acp_chat/tool.py
  - tests/agents/swarm/test_swarm_assembly.py
  - tests/unit_tests/agentserver/test_code_adapter_acp_chat_tool.py
designs: []
design_note: 日常缺陷修复，让 acp_chat 与 user_todos 等模块级单例一样遵循 openjiuwen ToolCard.stateless 的既有共享语义，不改变工具 schema 与注册契约。
---

# acp_chat 单例未声明 stateless，多成员互相改写 card id 导致收尾后工具失效修复记录

## 现象与影响

配置了 `acp_agents` 的 code 模式团队中，多个成员共用同一个 `acp_chat` 模块级单例。后注册的成员会把共享 card 的 id
改写成 `acp_chat_<owner>`；该成员先收尾（`AbilityManager.teardown_tools()`）后，其他仍在运行的成员再调用 `acp_chat`
时报 `Tool instance not found in resource_mgr`。code 单 Agent 适配器（`_build_acp_chat_tool` 经 `register_tool`）
在同一进程存在多个 owner 时存在同样的 id 改写。同一进程先跑过 deep 适配器的 `_register_shared_tool(acp_chat)`
时，单例会被顺带改成 stateless，问题被掩盖，因此表现依赖启动顺序。

## 关联设计与当前契约

openjiuwen `ToolCard.stateless`：stateless 工具是跨 agent 共享的模块级单例，保留裸 id，`add_ability` 以
`skip_if_exists` 注册，`remove_ability` / `teardown_tools` 不删除；stateful 工具（默认）被改写为
`f"{name}_{owner_id}"` 并随 owner 收尾删除。`ToolCard.tool_info()` 只含 name、description、parameters，
该标志不进入发给模型的工具 schema。

## 根因与修复决策

- **根因**：`jiuwenswarm/agents/harness/common/tools/acp_chat/tool.py` 的 `@tool` 声明未设 `stateless`，
  而 `swarm.code_extra_tools`（`jiuwenswarm/agents/swarm/providers/tools.py` 的 `build_code_extra_tools`）与
  code 适配器都直接返回该单例，未经 `mark_stateless`。共享 card 对象被每个成员按 stateful 语义改写 id。
- **修复**：在 `@tool(...)` 声明处设置 `stateless=True`，与 `user_todos` 的既有做法一致。所有宿主
  （swarm provider、code 适配器、deep 适配器）拿到的都是共享语义，不依赖各调用点记得标记，也不再受启动顺序影响。
- **为何共享而非按成员实例化**：`acp_chat` 的状态（`_clients`、`_locks`）是按 profile 的进程级模块全局变量，
  新建工具实例也共享同一份状态，无法隔离；外部 ACP 子进程按 profile 复用本就是设计意图。按成员实例化只会多建对象，
  且需要重构工具，收益为零。
- **拒绝的备选**：只在 `build_code_extra_tools` 外包 `_mark_stateless` —— 能修 swarm 路径，但 code 适配器路径仍会改写 id。

## 回归证据与适用范围

- 环境：Linux，仓库 `.venv`（Python 3.11+），基线 `yuan/develop` @ ff079ac0e。
- 新增测试：`test_code_extra_tools_acp_chat_is_shared_stateless`（断言 stateless 且 `tool_info()` 不变）、
  `test_code_extra_tools_acp_chat_survives_sibling_member_teardown`（真实 `AbilityManager` / `Runner.resource_mgr`，
  B 收尾后 A 仍能取到实例）、`test_code_adapter_shares_acp_chat_across_agents`（两个 owner 注册后 card id 不变、仅一条注册）。
  三项在基线上失败，修复后通过。
- 相关测试文件（swarm 装配、code/deep 适配器工具归属、A4P、权限边界、团队继承）：仅剩 16 项基线上已存在的
  `test_swarm_assembly.py` 失败，与本修复无关。
- bug spike `M11_acp_chat_not_stateless.py`：修复后 `acp_chat` 与对照组 `generate_image` 均 OK，退出码 0。

## 防错模式与资料同步

模块级 `@tool` 单例若依赖进程级状态，应在声明处设置 `stateless=True`，而不是依赖每个宿主调用 `mark_stateless`。

## 遗留与后续

无。
