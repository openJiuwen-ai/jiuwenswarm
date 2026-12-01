---
id: B_20261130_1423_web-composer-command-text
title: Web 带正文的 plan 与 fork 被误判为未知命令
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
designs: []
design_note: 修复现有 Web 普通消息契约与 Worker 命令入口的冲突，无独立设计变更。
modules:
  - jiuwenswarm/server/runtime/commands
  - jiuwenswarm/extensions_v2
files:
  - jiuwenswarm/server/runtime/commands/adapter_commands.py
  - tests/unit_tests/extensions_v2/test_server_run_command_adapter.py
  - jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md
  - jiuwenswarm/extensions_v2/docs/features/F_30_server-run-command.md
---

# Web 带正文的 plan 与 fork 被误判为未知命令

## 现象、契约与根因

[Issue #7121](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7121) 中 `/plan 你好` 已按原文进入用户气泡，计划标签未出现，Worker 却在流式任务启动 27 毫秒后报 COMMAND_UNKNOWN，最终 total_chunks=0。自动化等待 120 秒超时是错误结束后的结果。

Web `shouldExecuteRegisteredSlashCommand` 只在没有正文时执行本地 plan/fork 操作。新增 `server.run_command` 入口按通用斜杠正则再次分类，原生命令返回 None 后被改写成 COMMAND_UNKNOWN，破坏了普通消息语义。当前边界维护在 [CMD-12](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md)。

## 修复决策

仅在 Web 渠道、命令名为 plan/fork 且正文去空白后非空时，跳过命令事件并将完整原文交回原生处理；保留大小写、前后空白及多行正文。原生处理返回 None 后，既有消息入口继续执行 Agent。

不将所有未知命令降级为聊天，否则会改变明确的未知命令拒绝契约；不限定原生命令白名单，否则会阻断用户扩展自定义命令。无参输入、其他渠道及 Web goal 的既有规则保持原状。

## 回归证据与适用范围

- 最终比较基线：develop `f38d1220bca16c3afad63a44d65825955c14704d`，releases/0.2.10 `83f9ee4c2ba7db7a5b637844a979da2389719d48`；候选为各自分支的本次修复差异。首次负向对照使用 develop `ddf05e5ed`，相关后端入口与最终基线相同。
- Windows / Python 3.12，使用各分支锁定源码：develop Core/Gateway 为 `4f6a92b4` / `463c4dcf`，0.2.10 为 `76b5a0a6` / `5634c2b0`；不修改依赖锁。
- 新增 16 个参数化回归，覆盖原文、中文、大小写、制表符、多行正文、Web 渠道归一化、真实 DeepAdapter、无参输入及其他渠道扩展命令。修复前 8 个目标回归均在预期断言处失败，无 setup 错误。
- 命令事件、命令适配、会话查询、模型查询、演进边界及 projectless 工作区六个测试文件在 develop 共 230 项通过，在 0.2.10 共 239 项通过。命令为 `python -m pytest tests/unit_tests/extensions_v2/test_server_run_command.py tests/unit_tests/extensions_v2/test_server_run_command_adapter.py tests/unit_tests/extensions_v2/test_session_query_events.py tests/unit_tests/extensions_v2/test_session_model_ops.py tests/unit_tests/agentserver/test_evolve_command_edges.py tests/unit_tests/agentserver/test_projectless_agent_workspace.py -q -o addopts= --asyncio-mode=auto`。
- 另用真实扩展装配和 DeepAdapter 的流式、非流式消息消费入口，在两分支各做四项受控验证：plan/fork 原文各送达 Agent 一次，返回预设回复内容，流式输出正常完成且没有 chat.error。Agent 交互输出使用替身，不调用模型 API。
- 真实模型调用、原始 WHL、Gateway/Front/Worker 跨进程链路及浏览器重放未验证；本地定向测试不代表远端 CI。

## 资料同步与重验条件

CMD-12 和 F_30 已补充渠道普通文本的优先分类规则。变更渠道语义、命令分发、消息入口或锁定依赖时，重跑上述边界与消费者回归。
