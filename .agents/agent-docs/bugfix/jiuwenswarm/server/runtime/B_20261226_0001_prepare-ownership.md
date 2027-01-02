---
author: zhangfuzhi
author_email: zhangfuzhi2@huawei.com
id: B_20261226_0001_prepare-ownership
title: 首聊前按请求准备会话
type: B
modules: [jiuwenswarm/server/runtime]
files:
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/runtime/request.py
  - jiuwenswarm/server/dispatch.py
  - jiuwenswarm/server/handlers/session_prepare.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/session_assembler.py
  - jiuwenswarm/server/runtime/agent_manager.py
  - jiuwenswarm/server/runtime/session_preparation.py
  - jiuwenswarm/server/worker/execution_requests.py
  - tests/unit_tests/server/handlers/test_session_prepare.py
designs: []
design_note: 回合 stable 的 session.prepare，复用现有扩展事件和会话装配，未另立 D。
---

# 首聊前按请求准备会话

## 现象与处理

新会话的首聊要等会话实例构建完成，冷启动较慢。现在调用方可以在首聊前发送 `session.prepare`，宿主提前构建，首聊直接接管。使用说明见[运行时文档](../../../../../../docs/zh/runtime-worker-lifecycle.md)。

## 决策

- **插件只管许可**　宿主经已有的 `request.method` 事件询问策略插件，得到 `allow_prepare: True` 才构建。排队、租户作用域、会话锁和回收都依赖宿主内部状态，放进插件需要新增一批接口。
- **只准备新会话**　已保存的会话有项目绑定、历史和外部专家，预建要重复处理这些状态。入口、构建前和发布前各检查一次，首聊抢先保存会话时放弃预建。
- **配置完成后才发布**　`SessionAssembler.ensure` 的 `before_publish` 在会话锁内运行，失败时走原有的半成品清理。其他请求看不到未配置完的实例，因此不需要准备中、撤销中等状态。
- **队列归 `AgentManager`**　管理器已按租户划分，任务表不需要租户键。首聊在写会话元数据前等待目标相同的任务，目标不同则取消，已建好的实例也会释放，否则那个 Agent 仍会被当成会话的归属，Auto 权限下首聊会因目录不一致被拒绝。没有预建时，普通请求只查一次字典。
- **目录解析共用一个函数**　`flash` 模式没有项目目录时会退回 `cwd`，Auto 权限还会采用 `workspace_dir`。预建与首聊必须一致，否则预建的实例用不上。
- **复用空闲清扫**　未被接管的实例使用 600 秒空闲时限，由现有清扫任务回收。
- **首聊决定技能检索配置**　该配置会冻结首轮的模型和 MCP 选择，预建期间不写盘，接管时保存。开关已变更时重建。

## 回归证据

| 行为 | 用例 |
| --- | --- |
| 首聊复用进行中的构建，目标规则一致 | `test_first_chat_reuses_the_running_build` |
| 目标不同时取消旧构建 | `test_chat_with_another_root_replaces_the_build` |
| 已建好但目标不同时释放旧实例 | `test_finished_build_under_another_root_is_released` |
| Auto 权限下选用同一个 Agent | `test_auto_permission_workspace_selects_the_same_root` |
| 实例配置完成后才可见 | `test_child_is_published_only_after_it_is_configured` |
| 失败、取消和会话已开始时不发布 | `test_unfinished_child_is_released_and_never_published` |
| 没有预建时不增加处理 | `test_chat_without_a_preparation_does_no_extra_work` |

未验证真实模型的首字耗时，以及 relay 到 Worker 的完整链路。
