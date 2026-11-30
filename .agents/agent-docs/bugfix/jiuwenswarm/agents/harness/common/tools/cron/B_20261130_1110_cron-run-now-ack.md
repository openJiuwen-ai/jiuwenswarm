---
id: B_20261130_1110_cron-run-now-ack
title: 同一轮并行 cron run 时 ack Future 串线，run_id 归属错乱
type: B
author: liujiayu75
author_email: liujiayu29@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/tools/cron
files:
  - jiuwenswarm/agents/harness/common/tools/cron/cron_tools.py
  - tests/unit_tests/agents/harness/common/tools/test_cron_run_now_ack.py
designs: []
design_note: 仅修正 cron run_now 的 request_id ack 注册/清理并发语义，不改变 Gateway ack 协议与 run_now 的对外返回结构。
---

# 同一轮并行 cron run 时 ack Future 串线，run_id 归属错乱

## 现象与影响

同一轮对话里让 agent 并行执行两个定时任务（模型在同一条 assistant 消息中发出两个 `cron run`）时，两次调用共用同一个 `request_id`。第二个调用覆盖第一个调用的 ack Future，Gateway 依次回 ack 后出现：

- 第二个任务拿到第一个任务的 `run_id`；
- 第一个任务等待 10 秒超时，返回空 `run_id`；
- 第二个任务自己的 ack 没有对应 Future，被丢弃。

真实会话复现（develop @ `cbf35986c`，自然话术，不强制“并行”）：

```text
# 对 job B 的调用
{'run_id': '22aa6f7890f14480976c20945be6ccf7:1796006840'}   # job A 的 ID
# 对 job A 的调用
{'run_id': ''}                                              # 约 10 秒超时
```

模型识别到异常后又会自行补跑任务；`run_now` 没有运行中守卫（相邻问题 #7027），补跑会启动第二个运行，造成重复执行。

## 关联设计与当前契约

- `run_now` 经 Gateway 异步执行，Gateway 通过 E2A `cron.run_now.ack` 按 `request_id` 回传 `run_id`；同一 chat turn 的所有工具调用共享该 `request_id`。
- 一次 `run_now` 的生命周期是“注册 Future → 发送 run_now → 等待 ack（10s 超时）→ 清理”。
- cron 工具的 `ToolCard` 未设置 `parallel_safe`，默认 `True`，同一轮多个工具调用会被 `_execute_parallel_tool_tasks` 并发执行。

## 根因与修复决策

根因有三处：

1. `register_gateway_run_ack` 直接 `_gateway_run_acks[request_id] = fut`，第二次注册无条件覆盖第一次；
2. `run_now` 超时/取消清理使用 `_gateway_run_acks.pop(request_id, None)`，按 key 删除，可能删掉更新调用注册的 Future；
3. ack 只按 `request_id` 关联，Gateway 侧无法区分同一轮的两个 run。

修复决策：

- 按 `request_id` 维护一把 `asyncio.Lock`，把“注册 → 发送 → 等待 ack → 清理”串行化；第二个调用等第一个完成后才注册自己的 Future，ack 不会再串线。锁按 request 计数，最后一个使用者释放后从字典移除，避免长期累积；
- `register_gateway_run_ack` 遇到同 key 未完成 Future 时返回 `None`，不再覆盖（串行化下的兜底保护）；
- 清理改为身份校验 `_clear_gateway_run_ack`：仅当字典里仍是本次 Future 时才删除；
- 无 `request_id` 的 legacy 路径行为不变。

## 拒绝的方案

- 全局单锁：会让不同会话/请求的 run_now 互相阻塞，ack 缺失时最坏阻塞 10 秒。
- 仅按 `job_id` 做 key：Gateway 的 ack 只带 `run_id`，不带 job_id，前端无法可靠匹配。
- 依赖模型串行调用或自行重试：已实测自然话术 2/2 会并行调用，且模型重试会造成重复执行。

## 回归证据与适用范围

新增 `tests/unit_tests/agents/harness/common/tools/test_cron_run_now_ack.py`：

```text
pytest tests/unit_tests/agents/harness/common/tools/test_cron_run_now_ack.py -q --no-cov
2 passed
```

覆盖：

- 同一 `request_id` 并发两个 `run_now`，各自拿到自己的 `run_id`（修复前：一个为空、一个拿到对方的 run_id）；
- 同 key 已有未完成 Future 时，新注册返回 `None`，不覆盖等待方。

真实会话在修复前已复现（会话 `web_1a22a596d35_b9700ab80242`、`web_1a22a58cb13_cea6e5c3f7a5`、`web_1a22a555627_0b687686ce83`）。修复后的真实会话验证需要重启 AgentServer 进程加载新代码；为避免打断当前运行实例，本次未执行，改由上述确定性单测覆盖同一代码路径。改动仅限 AgentServer 侧的 cron 工具，不涉及前端、Gateway ack 协议或企业版/个人版的差异路径。
