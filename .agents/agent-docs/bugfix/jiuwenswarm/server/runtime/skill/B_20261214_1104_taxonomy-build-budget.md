---
id: B_20261214_1104_taxonomy-build-budget
title: 配置专家目录导致小规模分类索引构建
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [symphony-integration, skill-management]
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/agents/harness/common/tools/skill_retrieval_toolkits.py
  - jiuwenswarm/runtime/symphony/skill_retrieval/runtime.py
  - tests/unit_tests/symphony/test_skill_retrieval_runtime.py
  - jiuwenswarm/channels/web/frontend/tests/skillGraphPanel.test.mjs
designs: []
design_note: 按 Issue 8177 确认技能与专家合计的构建预算，沿用既有 RPC，无独立设计文档。
---

# 小规模分类索引构建

## 原因与修复

在 f0c608d62 上，混合目录测试明确要求技能规模为 small 时启动后台构建。5600f8673 以专家来源存在作为显式构建条件，空目录就可放行。自动构建则只检查会话技能提示规模。Core 的构建清单已包含实际参与分类的技能与专家，因此预算计算随清单维护，Swarm 的显式和自动入口共用其结果。会话预算与共享预算的职责见 S_05_taxonomy-build-budget。

## 验证与交付

在 releases/0.2.11 的 ec0bd0d3f6 上，先恢复回归测试。空专家目录和只有一名专家时，两个低于预算的用例均复现了错误放行。恢复实现后，使用发布分支锁定的官方 Core b402b7162，Swarm Symphony 和 AgentServer 相关单测 558 项通过，Web 技能图谱面板测试 10 项通过。

验证覆盖当前技能规模为 small、历史会话规模为 large、技能与专家合计达到预算、强制重建被跳过、检查期间关闭会话、保留已有版本和恢复专家索引。Web 测试确认增量与全量构建图谱时，低于预算不会发出分类索引构建请求。发布分支沿用原有依赖和锁文件。

在 develop 的 829bd4df9d 上，将 Core 更新为 !4541 的正式合入提交 235e09dfe。仅升级依赖后，空专家目录和单专家两个低于预算的场景仍错误放行。Swarm 接入共享预算判断后，两例均通过。按 develop 更新后的锁文件同步环境，Python 相关测试 895 项通过，11 项 Windows 专属用例在 macOS 跳过，Web 技能图谱面板 10 项通过。

同步到 develop 的 d1eba3530b 后，沿用上游锁定的 Core e6a3ba71c。自动构建复用上游按索引目录共享的后台任务，在读取构建资格后再获取模型。
