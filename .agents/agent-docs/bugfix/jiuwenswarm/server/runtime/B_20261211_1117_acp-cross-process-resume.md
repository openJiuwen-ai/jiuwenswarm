---
id: B_20261211_1117_acp-cross-process-resume
title: 修复 ACP 跨进程恢复时关闭会话装配器
type: B
author: alan_cheng
author_email: chengshuo5@huawei.com
modules: [jiuwenswarm/server/runtime]
files:
  - jiuwenswarm/server/runtime/agent_manager.py
  - tests/unit_tests/agentserver/test_agent_manager_session_cleanup.py
designs: []
design_note: 修复原生 ACP 已声明的持久会话恢复能力，沿用既有会话协议。
---

# ACP 跨进程会话恢复

## 现象与根因

同一个 ACP 进程可以连续发起多轮对话。退出并重启 ACP 进程后，`session/load` 仍返回原会话 ID，但紧接着的 `session/prompt` 在模型调用前返回 `-32603 session assembler is closing`。独立 ACP 客户端和 Multica 均能复现。

每个 ACP 进程都会发送 `initialize`。旧实现把连接握手当作重置整个 ACP 通道的信号，清理了通道下所有 agent，关闭了已有会话借用的 assembler。现在握手更新客户端能力，并通过已有的 agent 缓存获取默认 Code agent。已有会话继续由运行时管理，会话加载沿用原有 ID 和工作目录校验。

## 回归证据

- 修复前，新增回归测试确认第二次 ACP 初始化会清理已有 Work agent。修复后，将它与 AgentServer ACP 和原生 provider 的相关测试一起运行，共 110 项通过。
- macOS 本地 JiuwenSwarm 0.2.10 修复候选中，独立 ACP 客户端在第二个进程加载原会话后，准确返回第一次请求约定的值。
- Multica 聊天三轮、任务首次执行及评论跟进均完成。聊天和任务各自沿用同一个运行时会话 ID，评论跟进的结果由新发布的智能体评论确认。Claude Code 和 Codex 的相同流程也通过。
- 通过 `history.jsonl` 和每个会话的轨迹 SQLite 核对了两条 JiuwenSwarm 会话的 40 次模型调用。每条会话只读取一次 Multica 简报，续轮使用相同的简报消息。每条 ACP 用户消息有一个文件引用，没有内联简报。

验证范围为 ACP 进程重连及 Multica 本地任务流程。AgentServer 进程重启后的会话恢复、Windows 和全量测试本次未覆盖。
