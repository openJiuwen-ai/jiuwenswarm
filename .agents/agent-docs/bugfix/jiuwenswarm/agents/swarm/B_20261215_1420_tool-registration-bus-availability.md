---
id: B_20261215_1420_tool-registration-bus-availability
title: Swarm 事件注册在扩展总线不可用时降级到 legacy
type: B
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - jiuwenswarm/agents/swarm
files:
  - jiuwenswarm/agents/swarm/registry.py
  - jiuwenswarm/agents/swarm/config_specs.py
  - tests/agents/swarm/test_swarm_assembly.py
designs: []
design_note: 局部缺陷修复。现有事件注册能力探测只需收紧运行时总线前置条件，不改变已确认的 Swarm 装配契约。
---

# Swarm 事件注册在扩展总线不可用时降级到 legacy 修复记录

## 现象与影响

在新版本 agent-core 的事件注册接口已经存在、但运行进程尚未发布
extension bus 时，Swarm 的能力探测可能选择 `event` 注册模式。DeepAgent
随后在初始化阶段尝试向不存在的总线发送 `tool.register` 或
`agent.register` 事件，导致工具或子代理注册失败；预期行为是保持原有
legacy 直接注册路径。

该问题影响滚动升级、服务启动早期和扩展装配失败后的降级路径，关联
Issue #8412 与 PR #12530。

## 关联设计与当前契约

本修复没有独立 D 设计，依据当前 `jiuwenswarm/agents/swarm` 装配契约：
事件模式只能在 agent-core 能力完整且当前进程的 live extension bus 可用
时启用；否则必须使用 legacy 模式。事件工具和事件子代理注册共享这一
运行时前置条件。

## 根因与修复决策

根因是能力探测只检查 Core 的字段、方法和事件签名，没有同时检查
`Runner.get_extension_bus()` 的运行时结果；子代理事件门禁还存在同构的
遗漏。

修复包括：

- `supports_tool_registration_event()` 和
  `supports_subagent_registration_event()` 均要求 live extension bus；
- 能力不满足时，成员 spec 在重新装配过程中明确清除已序列化的 event
  模式和事件类型，避免旧进程生成的模式继续沿用；
- 增加 bus 缺失降级、bus 存在放行和已序列化 event 模式重新装配降级测试；
- 按项目规范登记本故障及回归证据。

消费侧如果直接在另一个进程中对已经序列化的 `DeepAgentSpec` 调用
agent-core 的通用 `resolve_parts()`，其 event 模式与接收侧 bus 的一致性
仍属于 agent-core 消费契约，需在 agent-core 侧继续补充统一保护；本仓不覆写
Core 的通用实现。

## 回归证据与适用范围

测试覆盖：

- Core 能力存在但 bus 缺失时，tool 和 subagent 均保持 legacy；
- live bus 存在时，tool 和 subagent 均选择 event，并写入对应 allowlist；
- 已带 event 模式的成员 spec 在无 bus 的重新装配过程中降级为 legacy；
- 原有多模式、多角色的工具注册选择用例继续执行。

已执行 `tests/agents/swarm/test_swarm_assembly.py -k tool_registration`，
9 项测试通过；pytest teardown 因已有迁移锁未退出而中断。`git diff --check`
通过。尚未执行完整测试套件，也未在跨仓 agent-core 修改后做分布式恢复联调。

## 防错模式与资料同步

事件能力探测不能只表示“接口存在”，还必须表示“当前消费进程的运行时
依赖已发布”。本记录通过测试固定 Core 能力、live bus 和序列化恢复三态；
文档索引由 `sync_documents.py` 同步。

## 遗留与后续

agent-core 的通用 `DeepAgentSpec.resolve_parts()` 仍需在跨进程恢复场景统一
校验 serialized event mode 与接收侧 live extension bus；该跨仓 follow-up
不在本次 JiuwenSwarm worktree 提交范围内。
