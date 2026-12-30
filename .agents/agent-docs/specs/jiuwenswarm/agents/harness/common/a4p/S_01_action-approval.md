---
id: S_01_action-approval
title: A4P 工具范围与交互审批
type: S
author: yukuanj
author_email: jiayukuan@huawei.com
modules: [agent-harness, cron]
files:
  - jiuwenswarm/agents/harness/common/a4p/action_scope.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/agents/harness/common/tools/a4p_tools.py
---

# A4P 工具范围与交互审批规约

适用于 A4P 预授权开启、普通权限护栏生效的 Web 会话和无人值守定时任务。

1. `ACTION_SCOPE_POLICY` 统一定义原有 10 个支持工具与必填约束字段。工具参数 `actions[].name.enum`、模型提示与权限护栏使用同一名单。
2. 工具执行先判断实际权限。`allow` 直接放行，`deny` 直接拒绝。对于交互会话的 `ask`，名单外工具继续走宿主普通审批。误提交给 A4P 返回 `A4P_ACTION_SCOPE_UNSUPPORTED`，不改变已有会话决定。名单内操作被拒绝或授权失败后，不能以普通审批绕过该决定。
3. 携带 `cronJobId` 的申请绑定未启用的任务，不使用当前会话权限缩减未来操作，也不覆盖当前回合的会话授权状态。仅在全部未来操作获批后建议 `cron_toggle_job`。创建与启用均遵循普通工具权限。
4. 无人值守执行不发起交互审批。需要 `ask` 时，仅允许与本任务授权范围匹配的调用。名单外或凭证缺失、失效、不匹配时直接拒绝，不回退到会话凭证。

回归证据见[定时写入预授权后 Web 会话无法审批启用任务](../../../../../../bugfix/jiuwenswarm/agents/harness/common/rails/B_20261221_1749_a4p-web-tool-approval.md)。
