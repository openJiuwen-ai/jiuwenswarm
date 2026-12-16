# AgentServer 执行生命周期约束

适用于本目录及子目录。遵循[包级规则](../AGENTS.md)和[仓库规则](../../AGENTS.md)。涉及会话执行生命周期时，修改和检视前必读[架构与检视清单](../../.agents/agent-docs/architecture/agent-server/architecture.md)和[会话执行状态契约](../../.agents/agent-docs/specs/jiuwenswarm/server/runtime/session/S_01_session-execution-state-contract.md)。

核对 Front 受理、Worker 交付、持久化与恢复。禁止根据流返回、连接断开、控制 ACK 或历史末条生成忙闲状态。Team 观察者不得提交轮次收敛。验证推送与查询在同一版本下一致。

按 AS-13、AS-14 核对终止性失败的传播与团队下一轮准入。流正常结束和错误交付成功均不能证明业务成功。分别检查旧轮清理与新请求的结算责任。
