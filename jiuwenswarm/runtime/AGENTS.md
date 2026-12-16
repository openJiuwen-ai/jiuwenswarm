# 公共 Runtime 执行生命周期约束

适用于本目录及子目录。遵循[包级规则](../AGENTS.md)和[仓库规则](../../AGENTS.md)。涉及会话执行生命周期时，修改和检视前必读[架构与检视清单](../../.agents/agent-docs/architecture/agent-server/architecture.md)和[会话执行状态契约](../../.agents/agent-docs/specs/jiuwenswarm/server/runtime/session/S_01_session-execution-state-contract.md)。

核对 session、generation、执行归属和迁移前置条件。经 Registry 和宿主提交接口推进受管执行，保留取消超时后的跟踪。区分内部运行检查与对外投影，验证观察者与真实执行并存的情形。不得将 AgentServer 存储依赖引入其他宿主。

按 AS-14、AS-16 核对执行者报告的结果及取消传播。取消待定后继续跟踪目标执行、阻塞阶段与资源释放，验证取消和自然完成竞争时只有一个真实终态。
