---
id: B_20261222_1100_eval-session-kv-cache-release
title: 一次性评测会话缺少 KV Cache 终态释放
type: B
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/agents/harness/minimal
files:
  - jiuwenswarm/runtime/service.py
  - tests/unit_tests/runtime/test_runtime_service.py
designs: []
design_note: 补齐现有一次性评测会话的终态资源释放，复用 Runtime 会话生命周期参与者契约。
---

# 一次性评测会话缺少 KV Cache 终态释放

## 现象与根因

一体机 Office/SWE 实验中，评测会话正常结束后 `session.delete` 多返回 NOT_FOUND，网关日志显示创建、执行和删除的会话 ID、用户及沙箱一致。评测会话的元数据存于进程内，CHAT_SEND 结束后由 `_release_evaluation_turn()` 自动释放。持久化会话删除流程会调用已装配的 KV Cache 会话生命周期参与者，而原评测释放流程没有调用该终态资源清理入口。

## 修复

统一两个 CHAT_SEND 入口的评测收尾流程。对本轮开始时处于活动状态、收尾时仍具备终态清理能力的生命周期参与者，先登记终态，再通知执行结束，释放资源后清理本地运行态和评测记录。关闭亲和后保留的旧终态参与者不会被用于新 OFF 会话。参与者异常不阻断本地清理；取消仍按运行时契约传播。

## 验证

本地使用 Core `21f92431f927d22feffc9431c17d39ece5b8f2b2`，通过 `AgentRuntime.invoke` 与 `stream` 覆盖亲和开启、关闭（保留旧终态参与者）、正常结束、模型报错、取消，确认实际 KV Cache 生命周期参与者使用对应根身份执行释放，并在本地会话记录消失前完成。12 项新增回归及 2 项既有活动契约测试已通过。

以 Gateway `V0.1.1`（`26ccce6e`）及锁定 Core 运行完整 `test_runtime_service.py`、`test_session_lifecycle_participants.py`、`test_eval_mode_assembly.py`，267 项通过。`test_agent_server_stop_joins_startup_before_closing_preparation` 在 Windows 启动等待 1 秒超时；恢复修复前的 Runtime 源码单独重跑，复现相同超时，修复源码已恢复。

2026-12-22 已在一体机更新安装源码，保留同事的评测会话删除记录逻辑。未重启运行中的服务，实际推理侧管理请求和释放结果尚需新一轮评测验证。
