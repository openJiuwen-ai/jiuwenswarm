---
id: B_20261221_2128_cron-failure-duplicate-history
title: 定时任务失败补写重复写入 chat.error 与 chat.request_completed
type: B
author: liangfuqi
author_email: liangfuqi1@h-partners.com
modules:
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/server/runtime/session/session_history.py
  - tests/unit_tests/extensions_v2/test_session_history_messages.py
designs: []
design_note: 修复现有错误历史去重契约在 EventBus 平台写入路径的缺口，并补充失败类 completion 的请求级去重，无独立设计文档。
---

# 定时任务失败补写重复写入 chat.error 与 chat.request_completed

## 现象与影响

185 环境（0.2.10 + AgentOS 26.3.0-B060）定时任务模型调用失败后，会话历史中出现两条
`chat.error`（一条主路径 `chat.error`，一条 gateway 补写且带 `cron_failure_record=True`），
随后还有两条 `chat.request_completed`（分别为 `error` 与 `failed`）。前端刷新或恢复会话时
重复展示失败气泡。

## 关联设计与当前契约

无独立设计。同步写入路径 `_write_item` 已有请求级错误去重契约（`_is_error_record` /
`_has_request_error`：同 `request_id`、`role=assistant`、错误记录且任一侧带
`cron_failure_record`）；读侧 `project_completed_session_prefix` 明确同一请求多次关闭时按
最后一条 completion 行判定。本次修复在保持这些契约的前提下：① 将错误去重延伸到 EventBus
平台提交路径 `commit_history_record`；② 对失败类 `chat.request_completed`
（`status` 为 `error`/`failed`）做同请求去重，只保留先写入的失败终态行，同时保留后续非失败
completion（如 `success` 修订）的写入能力。

## 根因与修复决策

1. **EventBus 平台提交缺少请求级错误去重**。主路径与 gateway 补写经 `run_history_io` 桥接到
   `try_append_platform_history` → `dispatch_session_append` → `commit_session_message`，其幂等
   只按 `append_key`（`_find_committed_append`），未检查同一 `request_id` 已有错误记录；两处
   `append_key` 不同，因此第二次 `chat.error` 被落盘。
   - 修复：`commit_history_record` 在 append_key 去重后调用 `_find_committed_request_error(path,
     prepared.record, legacy_records=...)`；jsonl 走有界流式 `_iter_error_records` 扫描，legacy
     json 复用一次预读的 `_read_history(path)` 并在落盘分支复用，命中则返回
     `(deepcopy(duplicate), True)`，与既有 duplicate 语义一致。
2. **失败类 completion 未按请求去重**。主路径与 gateway 补写各自调用
   `enqueue_history_request_completion`（主路径 `status="error"`，补写 `status="failed"`），
   两种写序最终都会落盘两条 `chat.request_completed`。
   - 修复：在 `_write_item`（队列写入统一落点，覆盖 jsonl 与 legacy json）新增失败类 completion
     去重：`_is_failure_completion(item)` 限定 `event_type == chat.request_completed`、
     `request_id` 非空、`status ∈ {"error","failed"}`；同 request 已存在
     `_is_request_failure_completion` 行时跳过写入（jsonl 用
     `_iter_error_records(..., include_completions=True)` 扫描，legacy 经 `rewrite_legacy_json`
     的 `skip_append` 谓词）。两种写序都只保留先写入的 completion；后续 `success` 等非失败
     completion 不受影响，保留读侧「多次关闭以最后一条判定」的契约。
3. **不采用的方案**：
   - handler 按 `SessionAppendResult.status == "duplicate"` 跳过 completion。`duplicate` 既可能
     来自请求级错误去重，也可能来自同一 RPC 的 `append_key` 幂等重试（首次落盘后在写
     completion 前中断）；后者若跳过会导致缺失 `chat.request_completed` 终态行。
   - 现恢复两个补写入口（`agent_ws_server._handle_history_append_record`、
     `handlers/session.py::handle_history_append_record`）无条件调用
     `enqueue_history_request_completion`，`run_history_io` 不返回 receipt；由写入层决定是否落盘。
     append_key 重试命中 duplicate 时，只要历史中尚无该 request 的 completion 行，仍会补写。
   - 全局按 `request_id` 去重所有 completion 会破坏既有「同一请求可再次关闭并作为修订」的语义
     （如 steer 重试先 `failed` 后 `success`），因此仅对失败类 completion 去重。

## 回归证据与适用范围

- 环境：Linux（WSL2），Python 环境 `/home/lfq/work/jiuwenswarm-release0.2.10/.venv`，
  `PYTHONPATH` 指向本次 worktree，全部使用 `--no-cov`。
- 新增/改写用例（`tests/unit_tests/extensions_v2/test_session_history_messages.py`）：
  - `test_cron_failure_deduplicates_across_platform_commit_orders`（jsonl / legacy json × 主路径先 /
    补写先 4 组）：两种写序均断言 `chat.error` 1 条、`chat.request_completed` 1 条且为先写方 status。
  - `test_cron_fallback_rpc_does_not_close_request_twice`：真实
    `AgentWebSocketServer._handle_history_append_record` + EventBus，主路径已写 error+completion
    后补写 RPC 不再写第二条 completion。
  - `test_duplicate_rpc_retry_without_completion_still_closes_request`：模拟首次 append 落盘但未写
    completion，重试命中 append_key duplicate 仍补写 1 条
    `chat.request_completed(status="failed")`。
  - `test_non_failure_completion_still_revises_failed_request`（jsonl / legacy json）：先 `error`
    后 `success` 两条 completion 均保留，确认去重不破坏修订契约。
- 结果：
  - 上述新增/改写 8 个用例：8 passed。
  - `test_history_append_record.py` + `test_history_io_offload.py`：13 passed。
  - `test_session_history_ops.py` 平台 append 相关 10 个用例：10 passed。
  - `test_history_review_regressions.py` legacy 重写/错误去重/索引扫描 9 个用例：9 passed。
  - `test_session_history_messages.py` 其余 25 个既有用例：19 + 5 + 1 passed。
  - 反向验证：临时关闭 `_write_item` 的 completion 去重后，4 组双写序 +
    `test_cron_fallback_rpc_does_not_close_request_twice` 共 5 个用例精确失败（其余 3 个通过），
    证明新增断言有效。
- 未验证范围：185 环境本轮修复尚未部署验证；无扩展总线的队列路径复用 `_write_item` 同一去重
  逻辑，未单独做进程级端到端验证。

## 防错模式与资料同步

未发现既有 spec 覆盖 `history.append_record` 的失败补写契约，本次不新增 spec；相关行为通过上述
用例固化。设计索引与 bugfix 索引由 `sync_documents.py` 维护。

## 遗留与后续

- 185 真机验证需在部署本次 0.2.10 改动后，构造定时任务模型失败场景确认前端只出现一条错误和
  一条 completion。
- develop 分支的同源修复另提 PR 适配，不在本次 0.2.10 提交内。
