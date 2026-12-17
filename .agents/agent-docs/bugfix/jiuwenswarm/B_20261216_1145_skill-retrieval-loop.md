---
id: B_20261216_1145_skill-retrieval-loop
title: 团队恢复期间 Skill 扫描占用业务事件循环
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [jiuwenswarm/runtime/symphony, jiuwenswarm/server/runtime/skill, jiuwenswarm/agents/swarm]
files:
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/session_assembler.py
  - jiuwenswarm/agents/harness/common/rails/skill_retrieval_prompt_rail.py
  - jiuwenswarm/agents/harness/common/tools/skill_retrieval_toolkits.py
  - jiuwenswarm/agents/swarm/context.py
  - jiuwenswarm/agents/swarm/providers/tools.py
  - jiuwenswarm/runtime/symphony/skill_retrieval/runtime.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - tests/unit_tests/agentserver/test_team_manager_registry.py
  - tests/unit_tests/symphony/test_skill_retrieval_runtime.py
designs: []
design_note: 按用户已确认的跨仓修复方案实施，未独立创建 D 文档。
---

# 团队恢复期间 Skill 扫描占用业务事件循环

## 现场与原因

2026 年 12 月 8 日 Windows 日志中，PID 25728 的超时栈分别在第 2087–2125 行和第 2515–2554 行显示，成员恢复经提示词工厂进入自动建索引状态检查和索引目录绑定，两条路径均在业务循环执行资产哈希。心跳间隔包含多个连续同步操作。另一次 worker 退出码为 0xC0000005，故障模块未确认。

回归测试还复现了首次构建与查询并发时的目录误判。Core 在发布 `runtime.json` 前会创建临时文件。此时读取方可能把尚未完成绑定的目录视为不支持的旧版布局。

## 处理与验证

按 [初始化契约](../../specs/jiuwenswarm/server/runtime/skill/S_05_skill-retrieval-initialization.md) 将自动检查纳入宿主任务，并在 Core 提供的异步成员准备阶段创建目录。仅调度后台构建仍会留下绑定扫描。分布式辅助 Leader 也使用异步构造。重载撤销构建权限或切换索引目录时，取消旧任务并阻止仍在扫描的旧请求发起构建。

在 Swarm 接入 Core 871fd15a9 后，用 macOS Python 3.12 执行检索回归。32 个技能的真实团队装配只调用一次物理扫描，阻塞扫描时事件循环继续执行，禁用变更在后续搜索生效。覆盖并发合并、检查失败、强制构建、取消等待与快照恢复。真实 Windows 命名管道和原生访问冲突仍需目标环境验证。
