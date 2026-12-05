---
id: B_20261203_1126_symphony-beam-history
title: 恢复 Symphony Beam 编排卡片的历史回放
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules:
  - jiuwenswarm/agents/harness/common/rails
files:
  - jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
  - jiuwenswarm/agents/harness/common/rails/symphony/tool_stream_events.py
  - tests/unit_tests/agentserver/test_stream_event_rail_symphony.py
  - tests/unit_tests/test_history_rich_results.py
  - jiuwenswarm/channels/web/frontend/tests/toolGroupDisplayOrder.test.mjs
designs: []
design_note: 恢复现有工具结果和历史回放契约，修复方案在 Issue 排查中确认。
---

# 恢复 Symphony Beam 编排卡片的历史回放

[#7668](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7668) 的集群模式会话在执行中显示 Beam 搜索树。完成后，展开工具详情仍能看到 JGF 流程图，Beam 卡片可能缺失。

2026 年 9 月 1 日 11:43:21（北京时间）合入的 [Core !2570](https://gitcode.com/openJiuwen/agent-core/merge_requests/2570) 将最终规划结果精简为 `planned_graph`。同日 17:28:36 合入的 [Swarm !5751](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/5751) 提升 Core 锁定版本并带入变化。18:14:19 合入的 [Swarm !5772](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/5772) 完成 JGF 适配，删除原先的 Beam 结果投影。进度帧本身仍在实时传输。客户端若只收到终态数据，便缺少恢复 Beam 卡片所需的数据。

Swarm 在工具调用上下文中暂存最新规划尝试的 `completed` 快照。开始新尝试时清除旧快照，调用结束时取出并释放。成功的工具结果将快照补进 `raw_output.beam_search`，与 `planned_graph` 一起走已有事件和历史路径。模型可见结果仍由原工具返回及渲染文本提供。中英文 E2A 协议同步说明了回放所依赖的字段。

`develop` 基线 `95e08a685` 使用锁定 Core `3a02b271` 的源码验证，后端 100 项和前端 59 项通过。`releases/0.2.10` 基线 `26b5601df` 使用锁定 Core `d9f8032f` 的源码验证，后端 100 项和前端 60 项通过。原版后端有两个新增回归用例因缺少快照失败。验证覆盖模拟 Beam 实时事件、自动重试、失败与取消、缺少实时帧时的终态落盘和 Web 历史卡片渲染。真实模型和桌面端重连未进行联调。
