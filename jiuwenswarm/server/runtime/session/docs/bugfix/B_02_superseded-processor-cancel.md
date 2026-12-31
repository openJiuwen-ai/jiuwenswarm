# 会话被顶替后代际 processor 的取消与等待

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 日期 | 2026-12-07 |
| 关联规约 | S_01 N5 / N7 |
| 关联 issue | openJiuwen/jiuwenswarm#7239 |

## 复现场景

会话在 reload / 切换后被新代际顶替：`close_session` 先从 `_session_processors` 摘除旧 processor，旧代尚未退出时，重连路径再次 `ensure_session_processor` 建出新一代。旧 processor 若已经进入 `await queue.get()`，不会再执行循环顶部的映射检查，也没有人再取消它；facade 被回收时 asyncio 报 `Task was destroyed but it is pending!`。连续关闭/顶替后，旧代持续持有会话上下文与处理器，与 Agent 池的 OOM 治理目标冲突。

## 根因

`ensure_session_processor` 只把新一代写入 `_session_processors`，`close_session` 也只取消“当前代 + `_closing_tasks` 中已登记的任务”。被摘出映射的旧代不在任一集合中，成为无主任务。

## 修复口径

1. `SessionManager` 新增 `_processor_tasks: dict[session_id, set[Task]]`，登记全部活跃代际；processor 创建时加入，`done_callback` 移除，空集合删除键。
2. `close_session` 在取消当前代之后，遍历 `_processor_tasks[session_id]`，对非当前任务、未完成的旧代执行 `cancel()`，纳入 `_closing_tasks` 并一起 `asyncio.wait(timeout=wait_timeout)`；超时仍只告警，不阻塞关闭。
3. `close_all_sessions` 的 session 并集加入 `_processor_tasks`，保证只有旧代残留的 session 也会被收口。
4. `/health` 之外的两处调用方同样存在同类残留：预热 facade 改用门面 `cleanup()`（内部先 `close_all_sessions()`），disk-only evolution 的临时 facade 在 `finally` 中显式 `cleanup()`，不再依赖 GC。

`had_runtime` 的口径保持原样（仍只看当前代与 closing 集合），避免把“仅剩旧代残留”误判为活跃运行时。

## 验证

- 新增回归 `test_close_session_cancels_superseded_processor_generation`：先让旧代进入 `queue.get()`，再摘除映射并 ensure 新代，最后 close；断言两代均 done。
- 负例：仅回退 `session_manager.py` 时该用例在 `first.done()` 处失败；应用修复后 `test_session_manager_lifecycle.py` 10 passed。
- 回归：`test_prewarm.py`、`test_agent_manager_session_cleanup.py` 通过。

## 边界

不改变 `submit_task` / `submit_and_wait` 的入队与优先级语义，不改变一次性 session 的哨兵回收，不改变 `close_session` 的返回值与超时告警行为；仅补齐被顶替代际的取消与等待。
