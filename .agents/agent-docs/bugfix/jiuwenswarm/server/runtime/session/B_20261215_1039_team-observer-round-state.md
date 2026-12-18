---
id: B_20261215_1039_team-observer-round-state
title: 集群首轮挂流提前置闲与后续轮次恢复漏提交
type: B
author: douran
author_email: douran1@huawei.com
modules:
  - session-management
  - agent-server
files:
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/execution_registry.py
  - tests/unit_tests/agentserver/test_team_helpers.py
  - tests/unit_tests/runtime/test_runtime_session_coordinator.py
designs:
  - D-20261207-1057-session-execution-state-boundaries
---

# 集群首轮挂流提前置闲与后续轮次恢复漏提交

## 现象与根因

[Issue #8455](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8455) 的 0803、0804 用例中，真实输入之后紧跟空的 attach_only 请求。团队尚在准备时，观察者因未发现流任务而上报整轮空闲，主执行随之提交 waiting_for_input。0804 的序号 9742 发布了 revision 4 的空闲状态。序号 9743 虽然报告首轮开始，但缺少版本，Web 按契约忽略。后端随后仍创建了三名队员。

独立复现还发现，正常结束一轮后再开始下一轮，Coordinator 直接修改内存，状态存储仍然停在上一轮的空闲版本。

## 修复与验证

观察者只注册、转发和移除订阅。真实团队开始新轮时，仅恢复本代承担常驻执行的非观察者，通过 Registry 先提交 RUNNING 再改内存。沿用会话投影和 Web 版本校验。

0.2.11 复用上游 #12560 的 Registry 提交逻辑。观察连接在本地仍可保持 RUNNING，因此 `AgentRuntime.is_session_running()` 排除纯观察者，同时保留真实执行和团队活动检查。`test_team_observer_alone_does_not_keep_session_running` 在修复前复现了仅观察时误报忙碌，修复后依次验证仅观察时空闲、主轮加入后忙碌、主轮退出后恢复空闲。

在 699118140d 上，挂流与续跑两条回归断言修复前均失败，修复后通过。纯观察者没有产生执行事实。当前分支另测提交失败后保持停驻、重试成功及重复恢复幂等。未复跑浏览器长稳，连接池超时需独立验证。
