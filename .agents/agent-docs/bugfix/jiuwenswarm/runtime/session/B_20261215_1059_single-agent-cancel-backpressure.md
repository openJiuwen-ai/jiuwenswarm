---
id: B_20261215_1059_single-agent-cancel-backpressure
title: 单 Agent 取消时输出积压阻塞后续执行并提前返回成功
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules:
  - session-management
  - agent-runtime
  - web-ui
files:
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/work_scheduler.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - tests/unit_tests/runtime/test_runtime_session_coordinator.py
  - tests/unit_tests/runtime/test_runtime_service.py
  - jiuwenswarm/channels/web/frontend/tests/webSocketStreamBoundary.test.mjs
designs: []
design_note: 延续会话执行状态契约，修复现有单 Agent 取消和终止通知的时序。
---

# 单 Agent 取消后旧执行仍占用会话

## 现象与定位

长稳中出现 Web 已提示取消成功、协调器已报超时、后续请求仍在排队的组合。
此前 [适配器输出关闭修复](../../server/runtime/agent_adapter/B_20261214_1650_stream-cancel-late-output.md)
处理了 ExecutionDriver 内层队列。外层会话协调器还有独立的有界队列。
读端暂停时，取消通知自身可能阻塞在队尾。若上游捕获取消后又输出或正常返回，
原实现还可能继续写队列或提交成功。现场没有逐协程栈，不能把每次延迟都归结于此。

## 修复与边界

单 Agent 的 CHAT_STREAM 收到取消后不再转发缓存和迟到数据，等适配器清理结束再提交取消。
队列满时把终止项放在队列外，读端取完队中数据即可看到终止项，调度器可以释放通道。
正常流和失败流保留缓冲内容及顺序。运行时将未完成的取消标为 cancel_timeout，
Web 等待权威终态，不因超时回执清除忙碌状态。保留团队、暂停和手动暂停消息队列的行为。

重复停止时，调度器等待正在取消的 CHAT_STREAM，不向清理逻辑再次注入取消。
若关闭抛出普通异常，在原执行内重试一次并记录日志，保留取消结果。
从超时执行与会话快照提取唯一的聊天请求 ID 作为 `target_request_id`。
Web 按该字段识别目标轮次，忽略已切到下一轮的停止提示。

## 验证

- 追加检视回归覆盖二次停止、关闭成功与抛错、跨轮次迟到回执，以及停止操作和原聊天请求 ID 不同的情形。
- 容量 1 的回归覆盖继续输出、吞掉取消直接返回、传播取消、关闭阻塞、正常结束及抛错。
  原代码在前三种情形均超时，另有取消超时误报成功和 Web 提前清除忙碌状态的失败用例。
- develop 使用 Python 3.11、隔离 Core 906bf9ec（冲突模块使用 6b29a03f）和 Gateway 1c6d22c8，
  协调器、Runtime、适配器、控制输入、定时任务及国际化等 604 项通过。
  在 0.2.11 上用真实 Runtime 和协调器、模拟适配器及输出在两种单 Agent 模式各测 4 种场景，
  容量 64，读端停读后每组 22 条后续请求均完成。
- Web 事件测试覆盖超时后仍忙、版本化空闲帧收尾及超时回执晚到。
  三份 Web 测试用相同依赖在独立目录对照，基线 54 项通过、40 项失败，
  修改后 55 项通过、40 项失败，失败名单相同。未做整夜长稳。
  Gateway 转发延迟、共享资源争用、上游完全不响应取消且一直不返回，均超出本次复现范围。
