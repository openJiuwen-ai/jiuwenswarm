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
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/server/handlers/cron_gateway.py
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

- `run_now` 经 Gateway 异步执行，Gateway 通过 E2A `cron.run_now.ack` 回传 `ack_request_id`、`job_id`、`run_id`；同一 chat turn 的所有工具调用共享 `request_id`。
- 一次 `run_now` 的生命周期是“注册 Future → 发送 run_now → 等待 ack（10s 超时）→ 清理”。
- cron 工具的 `ToolCard` 未设置 `parallel_safe`，默认 `True`，同一轮多个工具调用会被 `_execute_parallel_tool_tasks` 并发执行。

## 根因与修复决策

根因有三处：

1. `register_gateway_run_ack` 原先只按 `request_id` 登记一个 Future，第二次注册无条件覆盖第一次；
2. `run_now` 超时/取消清理按 `request_id` 直接 `pop`，可能删掉更新调用注册的 Future；
3. ack 等待侧丢掉了 Gateway 已经回传的 `job_id`，只按 `request_id` 唤醒；即使串行化，前一调用超时后的**迟到 ack**仍可能被下一调用认领（AI 检视 P2 指出的残留路径）。

修复决策：

- `_gateway_run_acks` 改为 `request_id -> {job_id -> Future}` 两级结构，等待方按 `(request_id, job_id)` 唯一关联；
- `register_gateway_run_ack(request_id, job_id)`：同一 job 已有未完成 Future 时返回 `None`，既不覆盖也不重复启动；
- `resolve_gateway_run_ack(request_id, run_id, job_id="")`：优先使用 ack 里的 `job_id`；旧版 ack 没有该字段时从 `run_id` 的 `<job_id>:<timestamp>` 前缀反推；匹配不到仍在等待的同一 job 的迟到 ack 直接丢弃；
- 清理改为按 `(request_id, job_id)` 身份校验的 `_clear_gateway_run_ack`，只删除本次注册的 Future；
- `_run_now_submit` 入口对空 `job_id` 显式返回 `status="error"` / `"job_id is required"`，不再把“无效参数”误判为“已有 pending ack”；
- 0.2.11 的 HTTP 与 Worker 两处 ack 入口 `server/handlers/cron_gateway.py`、`server/worker/execution_requests.py` 把 `params["job_id"]` 透传给 resolve；
- 无 `request_id` 的 legacy 路径行为不变。

## 拒绝的方案

- **仅按 `request_id` 串行化**：只能保证同一时刻一个 pending Future，无法阻止超时后的迟到 ack 被下一次调用认领（AI 检视 P2）；同时会把第二个 `run_now` 的发送推迟到第一个的“命令 ack（最长 15s）+ run ack（最长 10s）”之后。
- 全局单锁：会让不同会话/请求的 run_now 互相阻塞。
- 只按 `request_id` 做 key：同一轮并行调用会互相覆盖，即本 issue 的原始缺陷。
- 依赖模型串行调用或自行重试：已实测自然话术 2/2 会并行调用，且模型重试会造成重复执行。

## 回归证据与适用范围

新增 `tests/unit_tests/agents/harness/common/tools/test_cron_run_now_ack.py`：

```text
pytest tests/unit_tests/agents/harness/common/tools/test_cron_run_now_ack.py -q --no-cov
5 passed
```

覆盖：

- 同一 `request_id` 并发两个 `run_now`，各自拿到自己的 `run_id`（修复前：一个为空、一个拿到对方的 run_id）；
- 超时后的迟到 ack 不会被同一 `request_id` 的下一次调用认领；
- 同一 `(request_id, job_id)` 已有未完成 Future 时，新注册返回 `None`，不覆盖、不重复启动；
- 空 `job_id` 返回 `status="error"` 且不发送 `run_now`；
- `_clear_gateway_run_ack` 的身份校验只删除本次 Future，不误删同 key 下后来替换的新 Future。

同时回归 `tests/unit_tests/agentserver/test_cron_runtime.py`：

```text
pytest tests/unit_tests/agents/harness/common/tools/test_cron_run_now_ack.py tests/unit_tests/agentserver/test_cron_runtime.py -q --no-cov
92 passed
```

0.2.11 已把旧 `agent_ws_server.py` 的请求处理迁移到 `server/worker/execution_requests.py`；本次按新结构在 `server/handlers/cron_gateway.py` 与 `server/worker/execution_requests.py` 两处透传 `job_id`，不修改兼容壳 `agent_ws_server.py`。本回移在 0.2.11 基线运行上述 5 个新增用例及 cron runtime 回归，合计 92 passed；修复后的真实会话验证需要重启 AgentServer 进程加载新代码，本次未在 0.2.11 执行，develop 的真实会话证据仅用于问题复现，不作为 0.2.11 的验证结果。

## 已知边界

- 同一 `(request_id, job_id)` 超时后重试该 job，第一轮的迟到 ack 仍可能唤醒第二轮，使第二轮拿到第一轮的 `run_id`。这是有意的取舍：`run_id` 仍指向该 job 的真实运行，危害远小于修复前的跨 job 串线；彻底消除需要 Gateway ack 增加 `command_id` 级调用身份。
- 旧版 Gateway ack 既无 `job_id`、`run_id` 又无冒号可反推时，仍会兜底唤醒唯一的等待者；该分支只服务旧版兼容，新版 ack 均携带 `job_id`。

改动仅限 AgentServer 侧的 cron 工具和两处 ack 入口，不涉及前端、Gateway ack 协议或企业版/个人版的差异路径。0.2.11 技能卸载修复已包含独立提交 `80220b234`，不与本次 cron ack 回移合并。
