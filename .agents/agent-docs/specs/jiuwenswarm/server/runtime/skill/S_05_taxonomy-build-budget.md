---
id: S_05_taxonomy-build-budget
title: 共享分类索引构建条件
type: S
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [symphony-integration, skill-management]
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/agents/harness/common/tools/skill_retrieval_toolkits.py
  - jiuwenswarm/runtime/symphony/skill_retrieval/runtime.py
---

# 共享分类索引构建条件

`skills.retrieval.status` 的 `build_supported` 取自 Core 对配置目录构建清单的预算判断。会话的 `candidate_scale`、`effective_strategy` 和候选提示预算描述当前会话的技能视图。会话可见性、临时技能目录和历史提示快照均不能决定共享分类树的构建资格。

显式构建与会话自动构建采用同一共享预算。低于预算时，显式构建返回 `skill_index_not_needed`，强制重建也跳过。会话在启用索引消费时异步检查资格，关闭会话工具会取消尚未完成的构建前检查。显式构建仍可独立于索引消费设置。技能图谱构建只在检索索引允许构建时联动，已有固定版本可供历史会话恢复。
