---
id: B_20261220_0919_swarmflow-reply-run-id
title: SwarmFlow 审批回复漏填运行编号时误报成功
type: B
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/server
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/server/http_invoke.py
  - jiuwenswarm/server/worker/execution_requests.py
  - tests/unit_tests/runtime/test_swarmflow_human_reply.py
designs: []
design_note: 沿用已有的运行级回复路由和交互参数错误，保留旧版会话级回复。
author: xiaoxd16
author_email: xiaoxundong@huawei.com
---

# SwarmFlow 审批回复漏填运行编号时误报成功

## 现象与根因

[GitCode openJiuwen/jiuwenswarm Issue #8154](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8154) 中，调用方通过 `chat.swarmflow_reply` 回复审批，只带了会话、轮次和答案。审批在等指定运行的消息，缺少 `run_id` 时适配器却把答案发到旧版会话级通道。发布成功后工作流仍在等待。

## 修复与验证

运行时在分发前检查当前会话未答的问题。若只有带运行编号的问题匹配 `correlation_id`，回复和跳过都需要提供提问事件里 `swarmflow_meta.run_id` 的值。缺失或空白时，运行时抛出 `InteractionAnswerError`，保留问题供重试。相同轮次存在旧版问题或没有匹配记录时，保留原投递路径。

回归用例通过真实会话协调器登记待答问题。修复前，漏填、空串、空白和并发运行下的无编号跳过都进入了分发。修复后这四种输入均在分发前被拒绝，补回编号可再次提交。另检查了旧版与新版同名问题共存、无关轮次两种兼容场景。

## 传输层回包

只在运行时拒绝请求时，HTTP 会把参数错误包装为 500 和 `INTERNAL_ERROR`，WebSocket 的失败帧也会丢失错误码。两条路径现在显式处理 `InteractionAnswerError`。HTTP 非流式接口返回 400，`error.code` 为 `INTERACTION_BAD_REQUEST`。WebSocket 失败帧的 `body.details.code` 使用同一错误码。

流式入口也要在分发前检查运行编号。只校验 `invoke` 时，WebSocket 流仍报告成功，HTTP 事件流仍输出正常数据。只补运行时校验时，HTTP 事件流会把参数错误误报为 `INTERNAL_ERROR`。现在 HTTP 事件流已建立时返回一条 `ok=false` 的失败帧，`payload.code` 与非流式错误码一致。

测试用进程内 HTTP 客户端请求实际的审批回复路由，并从 WebSocket 分发入口捕获序列化后的失败帧。两种传输方式都覆盖流式和非流式请求，检查错误码、待答问题和未分发状态。运行时测试还验证了空白编号被拒绝后，补回原编号可以正常接收流式结果。
