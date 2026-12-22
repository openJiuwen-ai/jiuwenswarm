---
id: B_20261204_2243_worker-lease-release-race
title: 强制结束 Worker 后立即检查生命周期租约导致替换偶发失败
type: B
author: zzhang-fr
author_email: 19493889+zzhang-fr@users.noreply.github.com
modules:
  - jiuwenswarm/server/supervisor
files:
  - jiuwenswarm/server/supervisor/resident_lifecycle.py
  - tests/unit_tests/agentserver/test_worker_identity_replacement.py
designs: []
design_note: 只把退役后的租约检查从单次尝试改为在原有截止时间内轮询，不改变进程归属验证、IPC 协议或关闭成功标准，无独立设计。
---

# 强制结束 Worker 后立即检查生命周期租约导致替换偶发失败

## 现象

develop 上两个单元测试在 CI 与本地反复失败，与各 PR 的改动无关：

- `tests/unit_tests/agentserver/test_worker_identity_replacement.py::test_real_ipc_reconnect_replaces_changed_build_after_retirement[blocked]`：
  `AssertionError: resident Worker replacement failed`。
- `tests/unit_tests/agentserver/test_debug_worker_shutdown_budget.py::test_debug_stop_observes_persistence_and_actual_worker_exit[5.0-options1-False]`：
  `jiuwenswarm-stop` 输出 `Worker IPC lifetime lease is still held`，而不是预期的 `forced to exit`。

两者日志里都是 `worker bring-up failed: Worker IPC lifetime lease is still held`。本地在 develop（ab2c9dc9f）上，前者 6 次全部失败，后者 3 次全部失败。
e76e38c5c（Refs #7766）随后让租约错误消息带上 `forced to exit` 等关闭失败原因，后一个测试因消息匹配而通过；但租约检查仍是单次，竞争还在，前者在 develop（6bbdc255e）上仍会失败，偶发到稳定失败视机器而定（本地 3 次失败 1 次，独立检视机器上 3 次全失败）。
产品上对应的是：旧 Worker 不响应 `shutdown.done`、被强制结束后，替换或停止会偶发报租约仍被持有而失败。

## 根因

`jiuwenswarm/server/supervisor/resident_lifecycle.py` 的 `retire_worker` 在强制结束 Worker 后，用 `_wait_exit` 等到 `_alive()` 为假，随后只尝试一次以 `timeout=0` 获取 `<socket>.owner.lock`，失败就报 `Worker IPC lifetime lease is still held`。

Worker 是多线程进程。SIGKILL 后主线程先退出并显示为僵尸，`_alive()` 据此判定已退出；但文件描述符表（以及其中的 flock 租约）要等最后一个线程退出后才由内核释放。单次检查落在这个间隙里就会失败。
在失败点加探针确认：检查失败后几毫秒再看 `/proc/*/fd`，已没有任何进程持有该锁文件，说明是时序竞争，不是描述符泄漏。

## 修复

- 租约检查改为在同一个 `deadline` 内每 10 ms 重试一次（`await asyncio.sleep`，不阻塞事件循环；间隔不超过剩余时间，不会越过截止时间）；到截止时间仍未释放，照旧抛出 `RuntimeError`，消息沿用 e76e38c5c 的格式（租约仍被持有，并附上关闭失败原因）。
- 与 B_20261204_1054 修订中“不在退役路径中增加等待锁释放的时间”一致：总时限仍是调用方给的同一个 `deadline`，只是在剩余时间内重试，而不是单次检查。该修订推断锁持有方与未退出的子进程有关；本文的探针与实验表明，是被强杀的多线程 Worker 主线程先成为僵尸、最后一个线程退出后才释放租约。
- 截止时间、强制结束流程、`WorkerShutdownIncomplete` 的判定与消息都不变；租约真的被别的进程持有时，结果与原来一致，只是最多晚到原有截止时间才报错。
- Windows 专用的 `retire_unresponsive_worker` 中的租约检查不在本次范围内。
- `jiuwenswarm/server/ipc/client.py` 的 `endpoint_is_listening` 在 Linux/macOS 上也只检查一次租约，存在同类间隙：Worker 自行崩溃后立即重连时可能误判为仍在监听，等到 `connect_timeout` 后才交给重启调度。能自行恢复，属另一问题，本次不处理。
- 强制结束后，等待退出与等待租约共用的时间只剩 `min(1 s, 剩余时间的 1/5)`；显式给很短的超时且 Worker 线程多、内存大时，释放延迟可能超过这段时间，仍会报租约错误。这是原有的时间预算，本次不改。

## 验证

- 新增 `test_lifetime_lease_released_shortly_after_exit_is_awaited`（forced / incomplete / missing_ack 三种）与 `test_clean_retirement_waits_for_lease_released_after_exit`：租约在退出后 0.1 s 才释放。develop 原实现上 4 个用例全部失败（报租约仍被持有），修复后通过。
- 已有的 `test_incomplete_shutdown_requires_released_lifetime_lease[lease_held=True]` 仍然报租约错误（附带关闭失败原因），只是等到截止时间。
- 新增守护用例 `test_clean_retirement_reports_lease_still_held_at_deadline`：正常关闭但租约到截止时间仍被持有，仍报不带附加原因的租约错误；原实现上同样通过。
- 本地：`test_worker_identity_replacement.py` 连续 5 次全部通过（修复前 `[blocked]` 6 次全失败）；`test_debug_worker_shutdown_budget.py` 2 次全部通过（修复前 3 次全失败）。
- 变基到 6bbdc255e 后：两个文件合跑 3 次全部通过（同一 develop 上 `[blocked]` 3 次失败 1 次）。
