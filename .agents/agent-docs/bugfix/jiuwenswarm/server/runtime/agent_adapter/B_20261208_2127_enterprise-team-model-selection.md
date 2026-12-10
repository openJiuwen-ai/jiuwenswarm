---
id: B_20261208_2127_enterprise-team-model-selection
title: 企业版 Team 模型选择被本地目录 restore 成幽灵模型
type: B
author: zmingh
designs: []
design_note: 无独立 D；修复分两半：网关侧见 agent-gateway 仓 B_20261208_2134（企业模型目录，前端拿到正确模板 UUID）；本仓承担服务端选择透传主体修复。
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents/harness/team
files:
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - tests/unit_tests/agentserver/test_team_model_selection.py
---

# 企业版 Team 模型选择被本地目录 restore 成幽灵模型

## 现象

zming1 企业版（168）cron 集群模式会话首轮正常，用户网页回答 ask_user 后立即 `chat.error: unknown model_id 'mdl_default_primary'`（会话 `web_1a2559ccb71_3eee44ed89b8`）。

## 根因

`_process_team_message_stream` 对「请求带 model_selection + 会话带 cron_id」的选择执行 `ModelSelectionResolver().restore()`，以 AgentServer 本地 config.yaml 目录为事实源。企业模板 UUID 存于网关 DB、不在本地目录 → restore 判「已删除」→ 静默替换为不可解析的占位条目 `mdl_default_primary` → `get_model` 抛 MODEL_SELECTION_NOT_FOUND。首轮正常是因为 cron 模型列为 NULL、首轮请求不带 model_selection。深层缺陷：单 agent 链已有「企业版先行」分支，Team 链漏配同款。

## 修复

三处企业门：企业选择原样透传、由企业已解析配置（`team_runtime_config`）解析；个人版逐字不变。

- `team_helpers`：内联块提取为 `_resolve_team_model_selection`，请求选择的 cron restore 分支与存储选择回退分支两处加企业门。
- `team_manager._default_if_deleted`：企业版直接返回原选择（确为已删除模板时报错点名该选择本身）。

## 验证

- 单测（agentserver 容器内）：`test_team_model_selection.py` 37 passed（4 新回归；2 个既有 OSS 冷恢复测试补 `is_enterprise=False` 前提声明）。
- 168 网页复验（会话同上）：同步 2 文件、重启 agentserver、run_now 后回答 ask_user 对话正常继续；history.jsonl 无 `chat.error`，runtime_state `model: GLM-5.2`。

## 遗留

无。
