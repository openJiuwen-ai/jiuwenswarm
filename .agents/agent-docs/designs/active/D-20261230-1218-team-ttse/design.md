---
id: D-20261230-1218-team-ttse
type: D
title: Team TTSE 的宿主回合桥接与授权
slug: team-ttse
status: in-development
stage: active
approved-date: 2026-12-30
author: xinyang_bali
author_email: 835397263@qq.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
domain: core
modules: [extension-runtime, team-agent]
files:
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/team_runtime.py
  - jiuwenswarm/agents/swarm/providers/team_memory.py
  - jiuwenswarm/agents/swarm/config_specs.py
  - jiuwenswarm/agents/swarm/registry.py
  - tests/unit_tests/extensions_v2/test_team_ttse.py
tags: [team, ttse, extensions]
scope: Team TTSE 的宿主回合桥接与授权
related: []
---

# Team TTSE 的宿主回合桥接与授权

本仓为原生团队提供 Extensions V2 回合事件和受控资源。独立的 [team-ttse 系统扩展](https://gitcode.com/openJiuwen/agent-plugin/merge_requests/47) 消费这些能力。依赖 agent-core 配套改动提供的完成事件、按主体分页的轨迹和原子归纳。目标是让队长和成员在新任务中使用经验，同时确保归纳不会阻塞交付。

在团队启动时桥接角色与宿主运行实例，按会话和智能体身份绑定工具，按回合语言提供指引。运行中允许随时撤销。完整的已验收回合触发后台归纳。队长和成员两路并行，同一路的成员依次执行。验证时使用真实模型、全新会话和不同数据，另设关闭插件的对照组。

参见[开发记录](../../../feature-impl/F_20261230_1218_team-ttse.md)与[接口契约](../../../specs/jiuwenswarm/extensions_v2/S_30_team-ttse.md)。
