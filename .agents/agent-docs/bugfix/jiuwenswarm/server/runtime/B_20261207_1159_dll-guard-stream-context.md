---
id: B_20261207_1159_dll-guard-stream-context
title: DLL Guard 流式上下文关闭
type: B
author: NickFuryXXX
author_email: huhuanran2@huawei.com
modules:
  - jiuwenswarm/server/runtime
files:
  - jiuwenswarm/server/runtime/runtime_guard.py
  - tests/unit_tests/agentserver/test_dll_guard_runtime.py
designs: []
design_note: 修复现有 DLL Guard 包装器的流式清理行为。
---

# DLL Guard 流式上下文关闭

`22e24041bd` 的流式包装器在交出输出后仍持有任务局部绑定。另一上下文关闭包装器时，Core 对原 token 执行 reset，抛出 ValueError。调用者在等待下一项之间还会看到该绑定。

修复后，Swarm 在推进 SDK 流和关闭源流时分别绑定工具执行上下文，交出输出前退出绑定。SDK 消费任务及现有的会话取消顺序继续负责处理流生命周期。

Windows 回归复现旧错误，修复后跨上下文关闭、途中取消和两种审批回复入口通过。Swarm 定向 79 项、Core 流式与超时 9 项、Security 定向 60 项通过。Windows DLL 实测两种启动方式均按序返回两行输出并退出 0，管道分块数量可以不同。
