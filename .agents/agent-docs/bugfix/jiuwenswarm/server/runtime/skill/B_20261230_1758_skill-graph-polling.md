---
id: B_20261230_1758_skill-graph-polling
title: 技能图谱面板轮询进度时反复扫描技能目录
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [symphony-integration, skill-management, web-ui]
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/runtime/symphony/service.py
  - jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx
  - tests/unit_tests/agentserver/test_symphony_web_panel.py
  - tests/unit_tests/symphony/test_direct_service.py
  - jiuwenswarm/channels/web/frontend/tests/skillGraphPanel.test.mjs
designs: []
design_note: 沿用既有状态查询和构建日志，修复 Issue 7645，无独立设计文档。
---

# 技能图谱面板轮询进度时反复扫描技能目录

## 原因与修复

[Issue #7645](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7645) 报告空闲面板每 3 秒扫描一次技能目录。面板只消费构建进度，原请求却要求 Core 校验图谱是否过期，每次都要重新计算技能指纹。

面板显式请求[构建进度](../../../../../specs/jiuwenswarm/server/runtime/skill/S_06_skill-graph-progress.md)，由 Swarm 读取构建日志和 Token 用量。没有引入状态缓存，默认查询与编排前检查仍能立即发现技能变更。

## 回归验证

在 develop 的 `b1f437e4b8` 与修复版本上使用相同的 Core 版本和独立临时目录，各放置 35 个技能，每个技能包含 `SKILL.md` 和一份引用文件。在没有已发布图谱时调用状态处理器 4 次，每次响应后等待 3 秒再查询。进度请求触发的全量扫描从 4 次降至 0 次，技能指纹计算从 140 次降至 0 次，指纹计算期间的文件打开次数从 280 次降至 0 次。加入第 36 个技能后，默认查询的技能数从 35 变为 36。

后端测试覆盖参数分流、运行中任务、成功、失败详情、Token 用量和进程中断恢复。面板测试覆盖恢复进度、空闲轮询和主动构建轮询。
