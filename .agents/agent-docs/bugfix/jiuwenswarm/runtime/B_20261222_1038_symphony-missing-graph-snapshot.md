---
id: B_20261222_1038_symphony-missing-graph-snapshot
title: 无图快照时跳过无效的 Symphony 演化提交
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [symphony-integration]
files:
  - jiuwenswarm/runtime/symphony/service.py
  - tests/unit_tests/symphony/test_experience_flow.py
  - tests/unit_tests/symphony/test_skillpack_created_dedup.py
  - tests/unit_tests/symphony/test_skillpack_tool.py
designs: [D-20261221-1454-compose-experience]
design_note: 复用 agent-core 维护的编排经验设计，沿用 Core 既有的图快照校验。
---

# 无图快照时跳过无效的 Symphony 演化提交

## 现象与根因

在首次发布技能图前执行门店销售周报，任务结束时出现 `Symphony graph evolution submission failed (ValueError)`。Web 会话返回成功，告警来自随后提交执行证据的路径。普通编排没有可用快照时也能复现。

在变基后的 Swarm `62cb3d8e31` 和 Core `0b0f25313` 上跟踪真实 Web 请求。任务开始时 `capture_graph_snapshot()` 因静态图尚未发布抛出 `FileNotFoundError`。Rail 将 `graph_snapshot_error` 记入执行图质量标记，并交给宿主处理。计划图也没有快照时，宿主仍调用 `runtime.submit_evolution`，Core 在 `_build_graph_evolution_input` 中拒绝缺少版本的观测，错误为 `invoke-start graph snapshot is required`。

## 修复与边界

- `SwarmSymphonyService.submit_evolution_and_notify` 在成员标注前检查两个快照来源。两者都缺失时跳过这次提交和按 trace 查询证据的步骤，避免把旧证据归属到当前会话。仍执行 Flow 启动与恢复逻辑。
- 任一方提供快照就继续提交。快照有效性和优先级由 Core 判断。系统不会为记录观测额外构图，也不会用任务完成时的版本代替调用时的快照。
- 本次仅调整宿主提交条件。沿用 `S_01_compose-experience` 的自动复用和权限边界，未修改经验沉淀算法。

## 回归证据

- 修复前，首次运行用例观测到一次不合格的提交及上述告警。修复后，未调用提交和证据查询，Flow 恢复一次，静态图仍未创建。
- 分别覆盖仅计划图有快照、仅执行图有快照、存在计划图但快照仅在执行图的情况。已发布图的集成用例校验观测版本变化、三条执行证据落盘及候选生成。
- Python 3.12.13 在锁定依赖源码和已有虚拟环境上运行 Swarm 定向回归，1,017 项通过，排除 6 项源码静态检查。
- 修复后在本地 WebChannel 用 `deepseek-flash` 执行同一份门店周报。未发布图时，先在独立会话预热模型，再新建会话执行任务。已发布图的对照组仅使用三项示例能力预先构图。两组都自动命中 `store-weekly-report`，调用三次 `skill_tool`，识别出重复单号 1002，得到净额 1,520 元。两组均无图演化告警。
- 无图组在宿主跳过观测，未产生 Core 回执。有图组提交的快照与任务开始时一致，Core 返回 `audit_only`，原因是 `no_qualified_edge_outcome`。该回执只代表审计记录，不说明产生了新的动态边或经验。
- 部分冷启动试跑中模型请求发生 TLS 连接中断，任务走普通编排。这些试跑只验证无快照路径，未计作自动复用成功。模型连接重试策略不在本次修改范围内。
