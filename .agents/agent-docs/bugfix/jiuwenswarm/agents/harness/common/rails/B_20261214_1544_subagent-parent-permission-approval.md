---
id: B_20261214_1544_subagent-parent-permission-approval
title: 子代理工具审批改由父会话弹卡
type: B
author: cycong_1
author_email: changyucong1@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/rails
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/subagent_approval.py
  - jiuwenswarm/agents/harness/common/rails/permissions/permission_interrupt_rail.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/agents/harness/common/rails/permissions/skill_authorization/subagents.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agentserver/test_subagent_permission_approval.py
designs: []
design_note: 沿用现有子代理审批注册表和父会话卡片通道，不新增独立设计。
---

# 子代理工具审批改由父会话弹卡

个人版 Web 上，general 子代理写工作区外文件时需要审批。权限轨返回中断后，子代理运行时丢掉交互块并把这一轮标成完成，前端没有卡片。父代理随后用普通文本继续子代理，确认载荷解析失败，再次静默中断。用户看到的是子代理被拒绝，或者主会话代为执行。

根因是审批卡片只从根会话的中断快照生成。子代理挂起的中断不在这个快照里，点击也无法在父会话正等待子代理时送回子代理。企业版已有 `SubagentApprovalRegistry` 和父会话 `chat.ask_user_question` 通道，开源版原先整段不走这条旁路。

修复只改 jiuwenswarm。Web 上的子代理工具审批不再返回中断，而是把卡片写到父会话当前轮次并等待点击。允许、会话内记住、永久记住和拒绝都映射回原来的确认结果，由子代理自己继续或停止。非 Web 渠道仍走原来的中断。审批答复按请求上的 `channel_id` 识别，因为点击发生在另一轮请求，工具执行期的渠道上下文已经不在。`0.2.11` 没有 develop 上的 `resolved_runtime_language`，审批卡片在 `subagent_approval.py` 内从会话语言或配置偏好取文案语言。

回归覆盖子代理弹卡并被本次允许唤醒、没有父会话流时拒绝、根会话仍走中断，以及 ACP 渠道不改道。桌面新建并拷贝文件的手工验证中，子代理弹出审批卡，点允许后由子代理写完文件。

智能权限的 exact persist 在子代理同意后重读策略时，还没有把这次审批请求挂到中断决策上，永久记住可能被判为审批上下文变化。手动权限没有这个回调，不受影响。父会话收尾与撤卡写流同时失败时，撤卡异常可能盖过取消，子代理收到的不是拒绝结果。这两处保持现状。
