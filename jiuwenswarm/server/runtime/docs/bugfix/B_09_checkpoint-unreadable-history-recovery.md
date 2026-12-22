# B_09 — 会话存档读失败：只读诊断 + 历史回填恢复，不再用「新建会话」兜底

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_09 / checkpoint-unreadable-history-recovery |
| 关联模块 | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（`_pre_run_session_with_checkpoint_diagnostics`、`_recover_session_from_history`、`_recover_session_or_raise`）；`jiuwenswarm/server/runtime/agent_adapter/deep/checkpoint_db.py`（`recovery_checkpoint_dir`、`build_recovery_checkpointer`、`_safe_recovery_segment`）；上游 `openjiuwen.core.session.checkpointer.CheckpointerFactory.use_checkpointer`；测试 `tests/unit/deep_agent/test_checkpoint_read_failure.py` |
| 修复日期 | 2026-12-22 |
| 关联 issue | #8618 |
| 关联设计 | checkpoint step 断点续跑设计文档（`docs/superpowers/plans/2026-11-18-checkpoint-step-resume-design.md` §7 触发条件） |
| 关联测试 | `tests/unit/deep_agent/test_checkpoint_read_failure.py`（7 个新增用例，另有 17 个既有用例维持绿） |

## 现象与影响

续聊某会话时，服务端读共享 `checkpoint.db` 中该会话的存档行失败（SQLite
disk I/O error），被透传成 OA.05000090「稍后重试」，用户既无法继续该会话，
也拿不到任何有用的失败语义。先前的修复把终态改成「请新建会话」，
但该会话是**已完成会话的新一次提问**——对话内容完整落在 history.json 里，
真正丢的只是不可读的 blob 内部状态。让用户新开会话既对不上现网会话绑定
方式，也放弃了可恢复的对话上下文。

## 根因

会话恢复路径 `_pre_run_session` 经 `AgentSession.pre_run` → `CheckpointerFactory.get_checkpointer()` 读共享
SQLite 存档，读到该会话那条损坏的存档即抛错。但同一会话的 `history.json`
（`server/runtime/session/session_history.py`）是独立文件、仍可读，承载着
对话上下文；`warmup_session_context` 本就能从 history 回填上下文（见
`test_checkpoint_migration.py` 的 history fallback 集成测试）。问题不在
「没有恢复手段」，而在恢复链路被 `pre_run` 自己卡死——`warmup_session_context`
的临时 session 分支也会 `pre_run` 撞同一块损坏存档（`session_ops_service.py:1214-1219`），
提前 `return False`，回填根本到不了。

## 修复口径

保留只读诊断与错误分类（IOERR/CORRUPT/NOTADB、异常链排除 CancelledError、
`PRAGMA quick_check` 只读、不改不删存档），只改变终态：

1. `_pre_run_session_with_checkpoint_diagnostics` 在「确认损坏」或「重试仍失败」两个终态，
   不再直接抛，改走 `_recover_session_or_raise`。
2. 恢复判据：`history_exists(session_id)` 为真才尝试恢复；否则抛
   `CheckpointUnavailableError`（无历史可回填）。
3. 恢复动作：为会话构造**确定性的 per-session 隔离 checkpointer**
   （`recovery_checkpoint_dir` = 共享 checkpoint 目录下 `recovered/<安全段>/`，
   `build_checkpointer_conf("persistence", ...)` 建独立 `checkpoint.db`），在
   `CheckpointerFactory.use_checkpointer(isolated)` 作用域内 `create_agent_session` + `pre_run`，
   让恢复后的会话读写隔离库、不再碰损坏的共享存档；随后
   `warmup_session_context` 命中 live session、从 history 回填上下文。
4. 隔离目录按 session_id 确定性派生、进程重启后仍稳定，因此恢复后的会话
   后续轮次持续累积到隔离库，不会每轮重读损坏存档；非本地 SQLite 后端
   （mysql/postgresql/jsonl/in_memory）返回 None，回退原明确错误语义。

**拒绝的方案**：

- 整库隔离重建（把整个 `checkpoint.db` 换掉）：会破坏其它会话的 step/HITL
  状态，且单杀 sidecar 不属于可续跑场景（设计文档 §7.3）。
- 用 in-memory checkpointer 兜底：丢失 step 落盘能力，恢复后的新轮子无法
  持久化 step/HITL。
- 读取损坏 blob 判断「是否有未合并 step」：blob 本身不可读，该判据无从取得；
  恢复只承诺恢复对话上下文，损坏 blob 原样保留供排查，不提前清 step
  （设计文档不变量 5 仍成立）。

## 回归证据与适用范围

先红后绿（红态 = 新增用例在实现前 run，因 `history_exists` /
`build_recovery_checkpointer` / `recovery_checkpoint_dir` 缺失而 7 failed）：

- 红：`test_checkpoint_read_failure.py` 7 个新增用例 FAILED（缺失符号）。
- 绿：恢复后同文件全量 **24 passed**。
- 外围：`tests/unit_tests/agentserver/test_checkpoint_migration.py` +
  `tests/unit_tests/test_session_ops_warmup.py` **46 passed / 1 failed**——
  唯一失败 `test_distinct_tenant_roots_keep_same_session_id_isolated` 因
  当前 venv 缺 `openjiuwen.core.foundation.runtime_resource` 模块
  （session.delete 收尾 import），与本次修复无关。

未覆盖 / 待办：

1. 按真实指纹的端到端复现尚未重跑：共享 `checkpoint.db` **单会话行 IOERR、
   其它 key 可读**（不是整文件 NOTADB），验证恢复 + warmup 回填 + relay-claw
   前端表现。之前的复现用整文件 NOTADB，未对准本单指纹。
2. relay-claw 对 `checkpoint_unreadable` code 的分类与展示、同线程旧会话
   绑定是跨仓配套，本仓只透传 code，不改 relay-claw。

## 防错模式与资料同步

- **恢复只读、隔离、确定性**：恢复新建的隔离 checkpointer 目录由 session_id
  确定性派生，绝不改写/删除损坏的共享存档，恢复链路自身也不重读损坏存档。
- **恢复判据复用既有语义**：以 `history_exists` 为准，与 `warmup_session_context`
  的判据一致，不另造历史可重建性的启发式。