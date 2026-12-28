---
id: B_20261228_1603_heartbeat-discovery
title: PTC 心跳工具调用被发现检查拦截
type: B
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - jiuwenswarm/agents/harness/ptc
files:
  - jiuwenswarm/agents/harness/ptc/declarations.py
  - jiuwenswarm/agents/harness/ptc/prompts.py
  - jiuwenswarm/agents/harness/ptc/rail.py
  - tests/unit_tests/agents/harness/ptc/test_ptc_rail_and_history.py
designs: []
design_note: 依据现有 PTC 运行时契约修复工具暴露与发现检查的衔接。
---

# PTC 心跳工具调用被发现检查拦截

## 现象与影响

用户提供的会话历史中，`heartbeat_create_job` 已成功创建任务，随后调用 `heartbeat_list_jobs` 时收到必须先通过 `tool_search` 发现该工具的错误。

## 关联设计与当前契约

参见 [PTC 运行时契约](../../../../../specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md)。

## 根因与修复决策

模型发现创建工具后调用列表工具，列表工具因尚未发现而被拦截。PTC 桥接器还会解包 `tool_call` 并直接派发目标，绕过核心包装器的发现授权和 Schema 指纹校验。

心跳与 cron 工具均保持 `DEFERRED`。PTC 将延迟工具调用交给核心 `tool_call` 包装器校验并派发，继续执行目标工具权限检查。提示词明确要求后续列表操作单独检索。

## 回归证据与适用范围

定向测试共 29 项通过。测试分别覆盖心跳与 cron 的创建和列表流程，验证未检索列表时拒绝调用，检索后允许调用。未在 Web 会话中进行端到端验证。

## 防错模式与资料同步

脚本可见性与底层发现状态需要同步维护，已将该约束写入 PTC 运行时契约。

## 遗留与后续

待在实际 Web 会话验证创建与列表连续调用。
