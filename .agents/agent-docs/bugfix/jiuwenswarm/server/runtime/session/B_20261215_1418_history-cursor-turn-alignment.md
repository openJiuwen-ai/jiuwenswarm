---
id: B_20261215_1418_history-cursor-turn-alignment
title: 历史游标分页截断回合导致任务用时随滚动跳变
type: B
author: tralonzhang
author_email: tralon_2019@qq.com
modules:
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/control/history_service.py
  - jiuwenswarm/server/handlers/session.py
  - jiuwenswarm/server/management/history.py
  - tests/unit_tests/test_session_history_cursor.py
designs: []
design_note: 历史游标分页既有契约（固定 limit 切页、游标幂等）之内的小范围行为修复，取舍记录在本文。
---

# 历史游标分页截断回合导致任务用时随滚动跳变

## 现象与影响

关联 [Issue #8465](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8465) / [PR !12504](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/12504)。Web 会话中已完成回合的「任务用时」随鼠标向上滚动而变化：每滚动加载一批更早历史，已显示的用时数值就跳变一次。复现条件是单回合 restorable 记录数超过分页 limit（50）的长任务；首屏显示的用时偏小（残缺跨度），滚动到顶部逐批 reveal 后逐步逼近真实值。

## 根因

`read_history_cursor_page` 按 `limit=50` 固定条数切页（新→旧扫描 history.jsonl），不按回合边界对齐。长回合被首屏批次拦腰截断：回合开场的 user 行与早期工作记录落在下一批。前端「任务用时」按当前已发布批次可见记录的时间戳跨度推算（chatTimeline `insertTurnSummaries` 的 `startMs`/`workStartMs`），截断时显示残缺跨度；滚动触发 `handleLoadMoreHistory` 逐批 reveal，回合头部不断补全，`startMs` 持续前移，数值随之跳变。前端无判据感知截断（看不到未拉取的数据），修复必须落在切页边界处。

## 修复决策

页满后继续向旧方向吸收边界回合的记录，直到该回合开场 user 行并入本页，每页自带完整回合；已对齐时更旧一条记录作为下一页起点（one-record lookahead 维持 `has_more` 与游标幂等，分页无损）。

首轮实现（fd89aa473）为无条件吸收，检视发现读放大：`_final_answer`（session messaging，谓词仅接受 assistant `chat.final` 行）的 `records[-1]` 恒为 assistant，每页吸收满 `limit + 500` 预算，20 页最坏约 11 倍读/解析放大，且都发生在模块级 `FILE_LOCK` 内，推迟 `WRITE_QUEUE` 跨会话落盘；team 模式被滤开场行（channel_id 非 web/tui）与 `read_session`（谓词含 user 行但会话无 user 行）同样受害。仅靠谓词探测无法区分「谓词可能接受 user 行」与「调用方想要对齐语义」，最终改为三重守卫（93d038a18）：

- **opt-in**：`read_history_cursor_page` 新增 `align_turn_boundaries=False`，仅三个交互式历史回放入口（`history_service.load_history_cursor_page`、`handlers/session.get_conversation_history_cursor`、`management/history`）传 `True`；程序化读（`_final_answer`、`read_session`、扩展 transcript ops `session_history_ops.read_session_messages`）保持纯 limit 分页，零额外开销。
- **谓词探针**：启用时用合成 plain user 行探测 `is_restorable`，结构上拒绝 user 行的谓词跳过对齐。
- **字节预算**：吸收扫描的字节增量超过一个读块（64KB）即收页，兜底被滤开场行与病态长回合，保证 `FILE_LOCK` 持锁时间有界。
- 记录数预算 `_HISTORY_TURN_ALIGN_MAX_RECORDS = 500` 维持不变，作为最终上限。

开场判定 `_is_turn_opening_user_record`：`role ∈ {user, human}` 且不带 `supplemental_input`/`is_supplemental_input`（steering 补充输入属于进行中回合），兼容顶层与 `event_payload` 两种落盘形态。

未采用的方案：前端检测「回合不完整则延迟显示」（前端无截断判据，治标不治本）；仅靠谓词探测做守卫（覆盖不了 `read_session` 场景）。

## 回归证据

- `test_session_history_cursor.py` 12/12：新增边界对齐吸收整回合、supplemental 行不算开场、超记录数预算分页仍无损、默认 opt-out 纯 limit 分页、user 拒绝谓词跳过对齐、字节预算收页六个用例。
- session messaging 168/168：含被首轮无条件对齐打破的 `read_session` 分页边界用例（`test_read_session_history_is_bounded_paginated_and_target_scoped` 红绿对照），随 opt-in 修复。
- 关联历史面 151/151 + 106/106（rich_results / diagnostics / replay / stream_split / todo_restore / front_history_* / worker_failure_history）。
- CI UT 报告与本机 GBK 环境差异的 3 条基线失败（test_root_regressions* 等）在未改动基线上复现同样失败，与本次无关。

## 遗留

- 吸收预算内的页会比 limit 大，前端单批渲染量最多增加一个读块内的记录数；未观察到明显卡顿，未做专项性能验证。
- R1 曾弱化的 `test_cursor_skips_non_restorable_records_without_losing_boundary` 已随 opt-in 恢复为分页断言。
