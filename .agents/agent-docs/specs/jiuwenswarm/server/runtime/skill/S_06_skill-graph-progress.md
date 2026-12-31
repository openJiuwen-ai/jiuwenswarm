---
id: S_06_skill-graph-progress
title: 技能图谱构建进度查询
type: S
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [symphony-integration, skill-management, web-ui]
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/runtime/symphony/service.py
  - jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx
---

# 技能图谱构建进度查询

`skills.graph.status` 仅在 `progress_only` 为布尔值 `true` 时查询构建进度。省略参数、传入 `false` 或字符串时仍返回完整状态，由 Core 检查能力清单与已发布图谱的差异。编排前继续使用完整状态判断是否需要构建。

进度查询不创建 Symphony Runtime，不扫描能力目录，也不返回 `exists`、`stale` 或技能数量等图谱信息。两种查询共用构建中断恢复和进度读取逻辑，返回 `build_progress`、`build_log` 和 `llm_token_usage`。进度查询的 `success` 表示读取成功。构建结果看 `build_progress.status`，有失败详情时通过 `build_error` 和 `detail` 返回。

Web 技能图谱面板在恢复进度、跟踪本页构建和同步外部构建时只查询进度。首次展示和构建成功后仍通过 `skills.graph.get` 加载图谱。
