---
id: B_20261204_0007_stream-close-full-buffer-lane
title: 流式消费方在缓冲区满时断开导致会话聊天通道卡死
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/runtime/session
files:
  - jiuwenswarm/runtime/session/coordinator.py
  - tests/unit_tests/runtime/test_runtime_session_coordinator.py
designs: []
design_note: 对 RuntimeSessionCoordinator 流式生命周期的局部并发修复，不改变接口与正常流式路径，无独立设计。
---

# 流式消费方在缓冲区满时断开导致会话聊天通道卡死

## 现象与根因

`RuntimeSessionCoordinator._run_stream` 用有界队列（默认 64）把 producer 产出转交给消费方。模型事件产出快于传输消费、队列已满时，客户端断开（WebSocket 掉线、页面关闭、`aclose()`），之后同一会话的新对话都排在一个永不结束的任务后面，用户“停止”也匹配不到它。

消费方 `finally` 只在 producer 未结束时调用 `cancel_execution`。producer 进入取消/失败/完成分支后，其 `finally` 无条件 `await queue.put(terminal_item)` 投递终止标记；队列仍满且消费方已离开，没有人再 `get()`，producer 永久阻塞。该 producer 是会话 work lane 的当前任务，lane 不再调度后续工作。producer 先正常结束或失败后才阻塞在终止标记上的情况同样卡死，并且因 handle 已为终态，`cancel_execution(active_only=True)` 匹配 0 条，无法解救。

## 修复决策

- `_run_stream` 增加局部标志 `consumer_gone`。消费方非正常退出时先置位，再用 `get_nowait()` 清空缓冲区，然后沿用原有的取消逻辑。清空会唤醒阻塞在 `put` 上的 producer（包括已是终态、取消不再匹配的 producer）。
- producer `finally` 在 `consumer_gone` 为真时不再投递终止标记；消费方仍在读取时保留原有的阻塞式投递，终止标记不会因缓冲区满被丢弃。
- 不引入锁，不在正常流式路径上增加 await；持续读取的消费方看到的顺序、背压与终止/错误/取消传递与修复前一致。被丢弃的只是已无读者的缓冲数据。

## 验证

新增 `tests/unit_tests/runtime/test_runtime_session_coordinator.py` 用例（缓冲区设为 2，以事件确定性地构造时序）：

- 缓冲区满、producer 阻塞在数据 `put` 时消费方关闭：首个执行为 CANCELLED，同会话下一轮在 1s 内产出。
- producer 正常结束 / 失败后阻塞在终止标记 `put` 时消费方关闭：执行为 SUCCEEDED / FAILED，下一轮正常运行。
- 缓冲区满、source 吞掉取消后正常返回：下一轮正常运行。
- 缓冲区未满时关闭：取消并释放 lane。
- 持续读取的消费方经满缓冲区收到全部数据及结束、全部数据及错误；外部取消时缓冲数据按序送达且取消标记不丢。

新增用例均带 `@pytest.mark.timeout(10)`，并在 `finally` 中关闭协调器，回归时以失败结束而不会卡住事件循环收尾（work_scheduler 的 lane 处理任务需两次取消才退出，pytest-asyncio 只取消一次）。在 96e734d91 上整文件运行约 9s 结束：四个满缓冲区断开用例均因下一轮无法开始而 TimeoutError，共 4 failed / 61 passed；修复后整个测试文件 65 passed，变更行与分支覆盖率 100%。runtime 单测目录及引用协调器的 agentserver 用例共 2241 passed。复现脚本 N3-01 修复前 exit 1，修复后 exit 0。

## 遗留

超出本次范围：数据源吞掉 CancelledError 后继续产出、再次填满缓冲区时，producer 仍会阻塞在数据 `put` 上并占住 lane，直到再次取消；96e734d91 上行为相同，需另行处理。
