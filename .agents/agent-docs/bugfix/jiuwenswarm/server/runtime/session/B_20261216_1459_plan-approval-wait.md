---
id: B_20261216_1459_plan-approval-wait
title: 单 Agent 计划审批等待时持续显示处理中
type: B
author: douran
author_email: douran1@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/server
files:
  - jiuwenswarm/runtime/events.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/execution_registry.py
  - jiuwenswarm/runtime/session/model.py
  - jiuwenswarm/server/execution_state.py
  - jiuwenswarm/server/worker/dispatcher.py
  - tests/unit_tests/agentserver/test_execution_state_store.py
  - tests/unit_tests/agentserver/test_team_completion_runtime_snapshot.py
designs:
  - D-20261207-1057-session-execution-state-boundaries
---

# 单 Agent 计划审批等待时持续显示处理中

Web 批次 20261216_0247 用例 0530 在计划修改后已收到第二张审批卡，等待停止按钮消失超时。
第一次待答即出现 busy。未区分等待性质的 waiting_for_control 使已挂起的执行持续计入忙碌。

只对单 Agent 流和它的控制回答识别结构化计划审批。执行真正挂起且只剩此类控制时才提交用户等待类型。
继续以原执行处理回答、重试和取消。未知控制仍忙，其他执行独立参与聚合，不依赖无版本收尾帧。

在 7e237998de 上修前可复现首次待答 is_processing=true，修后验证初次和修改后待答均空闲且未完结。
定向测试覆盖混合控制、并发执行、幂等、故障对账与 Team 计划恢复。未重跑浏览器端到端用例。
修改意见请求的受理归属需独立核对，本次不改变接管协议。
