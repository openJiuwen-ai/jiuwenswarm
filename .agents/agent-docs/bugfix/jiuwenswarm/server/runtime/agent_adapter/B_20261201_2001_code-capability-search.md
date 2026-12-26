---
id: B_20261201_2001_code-capability-search
title: Code 会话能力检索的恢复与热重载
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/agents/harness/code/spec.py
  - jiuwenswarm/agents/harness/common/rails/skill_retrieval_prompt_rail.py
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agentserver/test_code_spec_reload.py
designs: []
design_note: 依据对话中确认的修复方案与现有 Symphony 会话冻结约定，无独立设计文档。
---

# Code 会话能力检索的恢复与热重载

启用全局检索且 Code 工具列表包含 `skill_retrieval` 的新会话可使用 `capability_search`。原 Code 构建链路会再次读取配置，工具卡片与提示 Rail 因此可能使用不同的开关值。冷恢复也没有沿用已保存的会话开关。移除 Code 工具列表项时，旧的运行时门控只检查全局开关和会话的冻结值，导致已关闭绑定的工具卡片继续出现在模型工具列表中。

首次修复让普通 Agent 和 Code 共用已保存开关的恢复逻辑。Code 的工具、技能 Rail 与重载检查使用同一份有效配置。当时的 Code 实现仍检查工具列表，并为曾启用检索的会话保留 `list_skill` 回退。

在仓库锁定的 agent-core 版本上，使用真实 Code Spec、DeepAgent 工具列表以及本地 Skill 验证。复现覆盖配置快照与落盘配置不一致、禁用状态冷恢复和移除工具后热重载。新增测试还覆盖 Code 普通与 Plan 模式、禁用后重新启用和工具列表移除后重新加入。后端定向回归共 479 项通过。模型请求采用本地测试环境与工具绑定验证。

面向用户的生效条件同步到中英文 Symphony 配置说明与设置文案。

## 后续对齐 Work

Code 与 Work 使用同一个全局检索开关和会话恢复规则。普通 Code Spec 直接装配检索工具，旧 YAML 中的 `skill_retrieval` 条目可以保留，重复条目只装配一套工具。关闭检索后，两种模式都按 `react.skill_mode` 回退。

删除旧条目的完整重载暴露了检索实例的所有权问题。被替换的提示 Rail 会关闭新旧 Rail 共用的实例，导致模型仍能看到工具卡片，实际调用却失败。单智能体适配器统一负责在撤下工具或清理会话时关闭实例，提示 Rail 卸载时只清理提示状态。回归测试覆盖无旧条目的 Code 普通与 Plan 会话、旧条目去重和移除后的实际检索，以及 `all` 和 `auto_list` 两种回退方式。
