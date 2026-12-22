---
id: B_20261221_2128_cron-failure-duplicate-history
title: 定时任务失败补写重复写入 chat.error 与 chat.request_completed
type: B
author: liangfuqi
author_email: liangfuqi1@h-partners.com
modules:
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/server
  - jiuwenswarm/server/handlers
files:
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - jiuwenswarm/server/agent_ws_server.py
  - jiuwenswarm/server/handlers/session.py
  - tests/unit_tests/agentserver/test_history_append_record.py
  - tests/unit_tests/agentserver/test_history_io_offload.py
  - tests/unit_tests/extensions_v2/test_session_history_messages.py
designs: []
design_note: 修复现有错误历史去重契约在 EventBus 平台写入路径的缺口，无独立设计文档。
---

# 定时任务失败补写重复写入 chat.error 与 chat.request_completed

## 现象与影响

185 环境（0.2.10 + AgentOS 26.3.0-B060）定时任务模型调用失败后，会话历史中出现两条
`chat.error`（一条主路径 `chat.error`，一条 gateway 补写且带 `cron_failure_record=True`），
随后还有两条 `chat.request_completed`（分别为 `error` 与 `failed`）。前端刷新或恢复会话时
重复展示失败气泡。

## 关联设计与当前契约

无独立设计。同步写入路径 `_write_item` 已有 `_is_error_record`/`_has_request_error` 请求级
错误去重契约；本次将该契约延伸到 EventBus 平台提交路径 `commit_history_record`，并在补写
handler 中依据 `SessionAppendResult.status == "duplicate"` 跳过第二次 completion 写入。

## 根因与修复决策

1. **EventBus 平台提交缺少请求级错误去重**。主路径流式写入经 `run_history_io` 桥接到
   `try_append_platform_history` → `dispatch_session_append` → `commit_session_record`，其幂等
   只按 `append_key`（`_find_committed_append`），未检查同一 `request_id` 已有错误记录；
   gateway 补写使用不同 `append_key`，因此第二次 `chat.error` 被落盘。
   - 修复：`commit_history_record` 在 append_key 去重后调用新增的
     `_find_committed_request_error(path, prepared.record, legacy_records=...)`；jsonl 走有界的
     `_iter_error_records` 扫描，legacy json 复用一次预读的 `_read_history(path)` 并在落盘
     分支复用，命中则返回 `(deepcopy(duplicate), True)`，与已有 duplicate 语义一致。
2. **补写 RPC 无条件再写一次 completion**。`agent_ws_server.py::_handle_history_append_record`
   与 `handlers/session.py::handle_history_append_record` 在 append 后固定调用
   `enqueue_history_request_completion(..., terminal_status="failed")`；即便写入被判为
   duplicate，也会再落一条 `chat.request_completed`。
   - 修复：`history_io.run_history_io` 在平台写入被处理时返回 `SessionAppendResult` receipt
     （rejected 仍抛 `SessionHistoryError("APPEND_REJECTED")`）；两个 handler 在 status 为
     `duplicate` 时跳过 completion，rejected 时报错，其余保持原行为。
   - 不采用的方案：在 `enqueue_history_request_completion` 全局去重。现有契约
     `project_completed_session_prefix` 明确以同一请求最后一条 completion 判定，
     多次 completion 是既有认可的形态，去重应局限在错误补写入口。

## 回归证据与适用范围

- 环境：Linux（WSL2），Python 环境 `/home/lfq/work/jiuwenswarm-release0.2.10/.venv`，
  `PYTHONPATH` 指向本次 worktree，全部使用 `--no-cov`。
- 新增/扩展用例：
  - `test_cron_failure_deduplicates_across_platform_commit_orders`（4 组参数：jsonl / legacy json
    × 主路径先写 / 补写先写）验证只保留第一条 `chat.error`，第二次返回 `duplicate`。
  - `test_cron_fallback_rpc_does_not_close_request_twice` 通过真实 `AgentWebSocketServer._handle_history_append_record`
    + EventBus 验证 `chat.error` 与 `chat.request_completed` 各仅一条。
  - `test_history_append_record_closes_request_only_for_a_new_row`（persisted / duplicate / rejected）
    验证 duplicate 与 rejected 均不再写 completion。
  - `test_platform_append_returns_its_receipt_and_rejects` 验证 `run_history_io` 返回 receipt 与拒绝语义。
- 结果：`test_history_append_record.py` + `test_history_io_offload.py` 19 passed；
  `test_session_history_messages.py -k "cron_failure_deduplicates or cron_fallback_rpc"` 5 passed；
  既有回归（`test_history_replay.py`、`test_history_review_regressions.py`、
  `test_beta3_extension_merge_compatibility.py`、`test_session_history_ops.py` 相关用例、
  `test_session_warmup_boundary.py` eval 用例）11 passed。
- 未验证范围：185 真机端到端链路（gd 补写触发与前端展示）未部署验证；`handled=False` 的同步
  `_write_item` 路径本身仍只去重错误记录，不改变 completion 写入，本次未处理。

## 防错模式与资料同步

未发现既有 spec 覆盖 `history.append_record` 的失败补写契约，本次不新增 spec；相关行为通过上述用例固化。

## 遗留与后续

- handled=False 时 `run_history_io` 返回同步函数结果，handler 无法获知 `_write_item` 是否去重；
  若后续需要同步路径也抑制重复 completion，可让 `_write_item`/`append_history_record` 返回状态标记。
- 185 真机验证需在部署本次 0.2.10 改动后，构造定时任务模型失败场景确认前端只出现一条错误。
