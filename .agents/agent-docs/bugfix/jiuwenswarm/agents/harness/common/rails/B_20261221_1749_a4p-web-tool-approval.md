---
id: B_20261221_1749_a4p-web-tool-approval
title: 定时写入预授权后 Web 会话无法审批启用任务
type: B
author: yukuanj
author_email: jiayukuan@huawei.com
modules: [agent-harness, cron]
files:
  - jiuwenswarm/agents/harness/common/a4p/action_scope.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/agents/harness/common/tools/a4p_tools.py
  - tests/unit_tests/agentserver/test_a4p_cron_permission.py
  - tests/unit_tests/agentserver/test_a4p_preflight.py
  - tests/unit_tests/agentserver/test_a4p_runtime.py
  - tests/unit_tests/agentserver/test_system_prompt_restructure.py
  - docs/zh/A4P预授权.md
  - docs/en/A4P-Preauthorization.md
designs: []
design_note: 依据 Web 交互审批与定时任务预授权的现有分工修复，无独立设计。
---

# 定时写入预授权后 Web 会话无法审批启用任务

## 复现与根因

在 b462163146 上，将创建、写入和启用工具设为 `ask`。模拟已禁用任务和 A4P 授权服务，调用实际授权工具和权限护栏。任务的 `write_file` 获批后，按 `nextAction` 调用 `cron_toggle_job` 得到 `A4P_SCOPE_DENIED`。误把启用动作提交给 A4P 后返回 `A4P_ACTION_SCOPE_UNSUPPORTED`，再次启用又得到 `A4P_AUTHORIZATION_UNAVAILABLE`。

凭证按任务和会话分别保存，但本轮会话申请状态同时被任务授权和名单外输入覆盖。护栏对全部交互式 `ask` 应用了该状态。仅修改提示词无法恢复普通审批。

## 修复与证据

按[授权分流规约](../../../../../../specs/jiuwenswarm/agents/harness/common/a4p/S_01_action-approval.md)统一工具名单，分开会话与任务授权。保留[无人值守权限护栏](B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md)。用原脚本重放后，直接启用和误申请后启用都返回普通审批中断。部分批准不再提示启用。

在 Python 3.13.9、openJiuwen 871fd15a95c4 下，定向运行 AgentServer 的 A4P 授权、定时护栏、提示词、权限契约测试，公共 A4P 测试及 Swarm 预授权工具装配用例。438 项通过。复核范围包括 `allow/ask/deny`、会话拒绝保留、任务部分批准、无人值守拒绝和动态枚举。未接入真实模型、浏览器或调度器。修改授权名单、请求状态或启用提示时需重验这些路径。

## 2026-12-28 在 develop 上复核 #8634

[企业版缺陷 #8634](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8634) 的修复保留原有 10 项 A4P 支持范围。基于 6376fd4c1e，模拟任务查询和签发，使用真实 Web 权限护栏重放禁用创建、定时写入获批、交互启用。基线在误将启用动作提交给 A4P 后，两版均返回拒绝。修复后，企业版和个人版在直接调用与误提交后调用两种路径都返回普通审批请求，先前被用户拒绝的会话写入仍被拒绝。

在 Python 3.13.9 与 openJiuwen ad1c9e006d 环境中，定向回归 592 项通过，包括授权工具、权限分流、定时护栏、提示词及工具装配。没有操作用户的定时任务，未通过浏览器或真实模型重放。
