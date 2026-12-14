---
id: B_20261214_1650_stream-cancel-late-output
title: 单 Agent 停止后迟到的输出阻塞生产者退出
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/agent_adapter/execution_driver.py
  - tests/unit_tests/agentserver/test_adapter_execution_services.py
designs: []
design_note: 修复已有的流式执行清理逻辑，沿用 ExecutionDriver 的取消和输出所有权约定。
---

# 单 Agent 停止后迟到的输出阻塞生产者退出

## 现象与定位

[工单 #8350](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8350) 的长稳日志中，点停后原请求继续发送保活消息，同会话后续请求没有进入正常输出。两份内存快照均在 `StreamResponsePipeline.run` 等待 `driver.close()` 和生产者写队列的位置保留了分配记录。快照没有请求级协程栈，以下时序通过最小复现验证。

## 根因与修复

消费循环退出后，`ExecutionDriver.close()` 取消并等待生产者。若上游迭代器清理子任务时捕获了取消异常，仍可能返回数据或抛出普通错误。此时写入有界队列会在队满时永久等待，消费者也无法完成清理。

由驱动在发出取消前记录关闭状态，数据和错误共用写入检查。关闭后的写入触发已有取消与流关闭流程，已入队的数据保持不变。这个判断只依赖消费端是否已发起关闭，不依赖 SDK 对取消计数的处理。未改变正常背压、协议或会话调度规则。

## 回归证据与边界

- `test_close_rejects_output_after_stream_swallows_cancellation` 覆盖队满与尚有容量时迟到的数据和异常，检查已接收的数据、迭代器清理和取消传播。
- Python 3.11 下，适配器执行服务、会话协调器和流式完成边界三个测试文件共 101 项通过。已有排队取消用例覆盖尚未启动的读取方。
- 另用现场 Core 版本 `eefceab0` 的输出读取逻辑、模拟的 80 条输出及容量 64 的队列复测，取消后输出交接已释放，同会话随后 22 条请求完成。未重跑整夜长稳。若上游始终不返回且忽略取消，写入检查无法介入。
