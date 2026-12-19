---
id: B_20261203_2358_expert-batch-metadata-off-loop
title: 批量邀请专家团的会话元数据读写移出事件循环
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/server/runtime
  - tests/unit_tests/agentserver
files:
  - jiuwenswarm/server/runtime/expert_team_batch.py
  - tests/unit_tests/agentserver/test_expert_team_batch.py
designs: []
design_note: 只把 expert_team_batch.py 中已有的同步会话元数据读写移到工作线程（读用 asyncio.to_thread，写在取消时等待完成），不改 team_helpers、锁、协议与读写顺序。
---

# 批量邀请专家团的会话元数据读写移出事件循环

## 现象与根因

`org.expert_teams.add` 在 AgentServer 事件循环线程上直接做会话元数据的磁盘读写，其中写入使用 `sync_write=True`，会同步落盘。磁盘慢或元数据写队列积压时，同一进程其它会话的流式输出、心跳和 RPC 都会被卡住。

根因在 `jiuwenswarm/server/runtime/expert_team_batch.py`。同一文件里的 `resolve_agent_group_display_identity` 和 `save_organization_team_identity` 已经用 `asyncio.to_thread` 调用，以下几处同步 I/O 却直接在协程里执行：

- `_add_expert_teams_in_session`：`get_session_metadata(session_id, cache_bust=True)`，绕过缓存读盘。
- `_prepare_owner`：`_resolve_session_team_dispatch_mode`、`_resolve_session_team_bootstrap_mode`、`_resolve_session_team_enable_hitt`、`_resolve_session_swarmflow_config` 读取元数据；`update_session_metadata(..., sync_write=True)` 写入元数据；`persist_session_team_dispatch_mode`、`persist_session_team_bootstrap_mode`、`persist_session_team_enable_hitt`、`persist_session_swarmflow_config` 读-改-写元数据。

## 修复决策

1. 五处元数据读取（`get_session_metadata` 和四个 `_resolve_session_*`）改为 `await asyncio.to_thread(...)`，与本文件已有做法一致。读取在取消后即使晚完成也没有副作用，结果会被丢弃，所以保持普通 `to_thread`。
2. 两处元数据写入（`update_session_metadata(sync_write=True)`，以及把四个 `persist_session_*` 按原顺序放在一起的闭包）改为通过新增的 `_write_off_loop` 执行。它在工作线程里启动写入，用 `asyncio.wait({task})` 等待；`asyncio.wait` 被取消时不会取消工作线程任务。如果调用方在等待期间被取消（包括多次取消），会先继续等同一个写入任务结束，再重新抛出 `CancelledError`。
   - 写入失败且没有取消：异常原样传播。
   - 写入失败且发生了取消：仍抛出 `CancelledError`，不吞掉取消；写入异常记 warning。
3. 调用顺序不变：读模式 → 解析请求级配置 → 读 swarmflow 配置 → 写 team_name → 保存展示身份 → 依次持久化四项会话设置 → pause。每一步都等上一步完成才开始，不并发。
4. 不新增锁，也不调整锁顺序。在 develop 上，`get_session_metadata` 和整个 `_prepare_owner` 本来就在 `manager.get_startup_lock(session_id)`（asyncio 锁）内执行，而且这段代码在持锁期间已经 await `runtime.activate`、`build_team` 等协程。改动只是在同一把锁内多了几次 await。工作线程只使用 `session_metadata` 模块原有的 `threading` 锁，不接触这把 asyncio 锁，因此不会形成锁嵌套，也不会死锁。
5. 不修改受 spec 约束的 `team_helpers.py`。`asyncio.to_thread` 会复制 contextvars，`set_session_id` 设置的会话上下文在工作线程里仍然可见。

## 验证与边界

- `tests/unit_tests/agentserver/test_expert_team_batch.py` 新增以下用例：
  - 会话元数据读取在非事件循环线程执行，且仍处于 startup 锁内；元数据为空时仍按非 Team 会话拒绝。
  - 新建 owner 时，四次读取、`update_session_metadata` 和四次持久化都在非事件循环线程执行，保持原有顺序，且保留 `sync_write=True`。
  - 元数据写入失败时，不执行后续持久化，并清理 owner 激活。
  - 写 team_name 期间取消：协程会等写入完成，之后才执行 `clear_pending_runtime` 和 `stop_team` 清理；三者都在 startup 锁释放前完成。`CancelledError` 照常传播。
  - `_write_off_loop` 在没有取消时，会把写入异常和返回值原样传给调用方。
  - 写入期间连续取消两次：调用方仍等失败的写入结束，最终抛出 `CancelledError` 并记录 warning。
- 取消语义与 develop 一致：develop 的同步写入总会在协程观察到取消之前完成。修复后，写入同样会在任何取消清理（`except BaseException` 分支）开始之前、在 startup 锁释放之前完成。后续 `chat.send` 拿到锁读取元数据时，不会读到写了一半的状态，也不会被晚到的写入覆盖清理结果。
- 例外：事件循环关闭时（如 `asyncio.run` 收尾取消所有任务），内部的工作线程任务本身也会被取消，协程不再等待写入，warning 也不会记录；但线程中的写入仍会跑完，进程退出时执行器会等待它，因此不会产生半写数据。
- 写入卡住时取消要等写入结束；`file_lock` 有 10 秒超时（`project_store._LOCK_TIMEOUT_SEC`），超时抛 `OSError`。develop 上同样的等待发生在事件循环线程上，期间整个进程停顿。
