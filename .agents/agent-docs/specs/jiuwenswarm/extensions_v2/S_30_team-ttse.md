---
id: S_30_team-ttse
type: S
title: Team TTSE 的宿主回合桥接与授权
author: xinyang_bali
author_email: 835397263@qq.com
modules: [extension-runtime, team-agent]
files:
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/team_runtime.py
  - jiuwenswarm/agents/swarm/providers/team_memory.py
  - jiuwenswarm/agents/swarm/config_specs.py
  - jiuwenswarm/agents/swarm/registry.py
  - tests/unit_tests/extensions_v2/test_team_ttse.py
---

# Team TTSE 的宿主回合桥接与授权

系统包 team-ttse 1.0.0 在 AgentServer 运行。宿主以受管调用身份、包代次、团队上下文和租户工作区共同授权。仅向已绑定的原生团队主体按 session_id 与 agent_id 提供工具，不向普通会话开放。关闭团队记忆不关闭通用回合事件。只有已授权的 team.completed 处理器能读取快照。配置隐藏私信时拒绝轨迹，防止间接泄露。

普通 Team 读写本租户智能体工作区下的 .ttse/work/bank.json，Code Team 使用 .ttse/code/bank.json。宿主选择路径、模型与可选 Embedding。inject_enabled 控制动态指引、目录和只读咨询。evolve_enabled 控制验收后的归纳，dream_enabled 额外控制维护。关闭插件时撤销当前代工具和附件，取消后台任务。已存经验与历史消息保留。

队长仅根据自身轨迹归纳协调决策，成员仅使用各自的执行证据。各主体最多尝试两次，每次最多 240 秒。归纳失败、快照缺失和超时均不改变团队的响应。独立安装包和配置见 [agent-plugin !47](https://gitcode.com/openJiuwen/agent-plugin/merge_requests/47)。宿主依赖提供 team.completed 和 ops.team.trajectory 的配套 Agent Core。
