# JSONL Checkpointer 同进程同目录重复实例化导致 SessionLockConflictError

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-09 |
| 严重程度 | 高——云端单 runtime（及个人版同目录）开启 `type="jsonl"` 后，`StreamEventRail._maybe_early_checkpoint` 必然自撞文件锁失败 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/deep/checkpoint_db.py`、`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`、`tests/unit_tests/agentserver/test_checkpoint_jsonl_wiring.py` |
| 测试基线 | `test_checkpoint_jsonl_wiring.py` + `test_checkpointer_jsonl_e2e_acceptance.py` + `test_permission_interrupt_cancel.py`（43 passed）；`test_flash_checkpoint_startup.py` + `test_checkpoint_singleton.py`（`CHECKPOINT_TYPE=persistence`，12 passed）；合计 55 passed，变更行 `ruff check` 0 告警 |
| 关联 spec | `S_03_runtime-agent-management.md` |

## 现象

云端联调单 session 单进程 runtime（Linux 环境，开启 `type="jsonl"`）时，首轮对话执行到 `StreamEventRail._maybe_early_checkpoint` 即在终端日志报出 `SessionLockConflictError`：

- 调用链：`stream_event_rail.py:_maybe_early_checkpoint` → `JsonlCheckpointer.post_agent_execute` → `engine.py:_open_sync` → `lock.py:_lock_fd`；
- 底层异常：`BlockingIOError: [Errno 11] Resource temporarily unavailable`；
- 顶层异常：`SessionLockConflictError: session 'session_default' is already opened by another writer (lock: /data/chats/chat1/state/checkpoint/session_default.lock)`。

由于 `stream_event_rail.py` 捕获了 `_maybe_early_checkpoint` 异常并降级为 `logger.warning`，对话主流程表面未中断，但「首次 LLM 调用前提前落盘」防护实际失效。

## 根因

证据链：

1. **进程内针对同一目录创建了两个独立的 `JsonlCheckpointer` 实例**：
   - 进程启动阶段，`checkpoint_db.ensure_persistent_checkpointer()` 使用 `get_checkpoint_dir()` 与 `tenant_scope=None` 调用 `CheckpointerFactory.create()` 创建全局默认实例 A，并注册到 `CheckpointerFactory.set_default_checkpointer()`；
   - Agent 装配阶段，`interface_deep.JiuWenSwarmDeepAdapter.set_checkpoint()` 再次调用 `CheckpointerFactory.create()` 创建局部实例 B，绑定到 `self._checkpointer` 与 `StreamEventRail._checkpointer`（且有意不覆盖进程全局默认）；
   - 当云端单 runtime 走 `_user_workspace_dir is None` 分支（使用 `get_checkpoint_dir()`）或个人版默认工作区与 `get_checkpoint_dir()` 同指 `service_default/agent_default/.checkpoint` 时，实例 A 与实例 B 指向完全相同的 `root` 目录。
2. **同一轮对话内两个实例先后加锁引发同进程自撞锁**：
   - `pre_run` 阶段（`openjiuwen/core/session/agent.py`）通过 `CheckpointerFactory.get_checkpointer()` 调用 **实例 A** 的 `pre_agent_execute()`，获取并持有 `session_default.lock` 的 `fcntl.flock(LOCK_EX | LOCK_NB)` 独占锁（句柄池默认 `idle_timeout_seconds=300.0` 秒内保持打开）；
   - 紧接着 `StreamEventRail._maybe_early_checkpoint` 优先使用 `self._checkpointer`（**实例 B**）调用 `post_agent_execute()`，尝试再次对同一 `session_default.lock` 加独占锁；Linux `flock` 按打开句柄（open file description）互斥，即使同属一个进程也立即返回 `Errno 11`。
3. **历史原因**：`ensure_persistent_checkpointer()` 与 `set_checkpoint()` 各自创建实例是既有的历史写法；默认 `persistence`（SQLite）允许同进程多连接同时打开同一 `.db`，问题一直被掩盖，接入严格单写者文件锁的 `jsonl` 后端后暴露。

复现条件：单进程内启用 `type="jsonl"`，且进程默认 checkpointer 与 Adapter checkpointer 指向同一目录（如云端 `user_ws is None` 或个人版默认目录），执行一次 `pre_agent_execute` 后立即触发 `_maybe_early_checkpoint`。

## 决策

- **在 `checkpoint_db.py` 新增统一装配入口 `create_or_reuse_checkpointer(checkpoint_type, conf)`**：
  - 仅针对 `type == "jsonl"`，按规范化绝对路径 `Path(conf["root"]).expanduser().resolve()` 在进程内缓存并复用唯一 `JsonlCheckpointer` 实例；`persistence` 与 `in_memory` 保持原有每次 `CheckpointerFactory.create()` 行为不变，零回归风险；
  - 缓存同时记录非 `root` 参数快照，命中复用时若传入参数与缓存不一致则记录 `logger.warning`，防止静默配置漂移；
  - 并发首次创建使用按 `root` 隔离的轻量 single-flight（`asyncio.Future`），避免与 `ensure_persistent_checkpointer()` 已持有的 `_PERSISTENT_CHECKPOINTER_LOCK` 发生不可重入死锁；缓存与 inflight 元数据均记录所属事件循环并在命中前校验 `asyncio.get_running_loop()`（过期异 loop 缓存/inflight 自动丢弃重建，对齐 `_get_persistent_checkpointer_lock` 约定）；异常路径区分自身取消（`Task.cancelling()` 优先上抛，不吞统一取消）、创建方取消（等待方安全重试）与普通异常（`future.set_exception(exc)` 后调用 `future.exception()` 消除未取回告警）；
  - `reset_shared_checkpoint_for_tests()` 同步清空进程内 root 缓存与 inflight 表，保证测试隔离。
- **双入口统一收敛**：`checkpoint_db.ensure_persistent_checkpointer()` 与 `interface_deep.JiuWenSwarmDeepAdapter.set_checkpoint()` 均切换为调用 `create_or_reuse_checkpointer()`；`set_checkpoint()` 继续保持不覆盖全局默认的原则，确保不同目录的多租户实例完全隔离。
- **连带收益**：同目录场景下 `_reload_cron_interrupt` 的候选列表 `(primary, adapter_cp, factory_cp)` 通过既有 `is` 判重自动收敛为单一实例；`proactive_actions` 通过默认实例 `release()` 能够真正释放共享句柄；Adapter 重建/reload 指向同目录时也不再自撞锁。

## 拒绝的方案

- **放宽或关闭 `SessionFileLock` 文件锁**：拒绝——两个 `JsonlCheckpointer` 实例各自维护独立的内存快照与 `seq`，放宽锁会导致并发向同一 `.jsonl` 交错追加并破坏事件序列完整性。
- **仅在 `set_checkpoint()` 的 `user_ws is None` 分支特判复用 `ensure_persistent_checkpointer()`**：拒绝——无法覆盖个人版默认工作区与 `get_checkpoint_dir()` 同目录重合、企业版 Adapter 淘汰后重建等场景。
- **复用 `_PERSISTENT_CHECKPOINTER_LOCK` 保护 `create_or_reuse_checkpointer()`**：拒绝——`ensure_persistent_checkpointer()` 已持有该锁，`asyncio.Lock` 不可重入，内部再次获取会直接死锁。
- **对 `persistence`（SQLite/MySQL/PostgreSQL）一并做进程内按路径复用**：拒绝——与本次缺陷无关，且可能改变既有测试与企业版连接池生命周期预期。

## 验证

- 在 `tests/unit_tests/agentserver/test_checkpoint_jsonl_wiring.py` 补充针对性回归用例：
  - 云端 `user_ws is None` 与个人版默认工作区两种同目录模式下，共享入口与 Adapter 入口返回同一 `JsonlCheckpointer` 实例，`pre_agent_execute` 接 `StreamEventRail._maybe_early_checkpoint` 零 `SessionLockConflictError`、零 warning 且正常落盘；
  - single-flight 并发首次创建仅调用一次 `CheckpointerFactory.create`、失败时并发等待方收到同一异常、创建方被取消时等待方自动重试成功且 inflight 状态清零、同目录参数漂移输出 warning；
  - 多租户不同目录仍返回独立实例；
  - `_reload_cron_interrupt` 候选收敛为单一实例且仅调用一次 `pre_agent_execute`；
  - 共享实例经默认入口 `release()` 后，用独立 `SessionFileLock` 实证 OS 文件锁已释放，随后 Adapter 入口重新打开并写入无锁冲突。
- 全量回归：`test_checkpoint_jsonl_wiring.py`、`test_checkpointer_jsonl_e2e_acceptance.py`、`test_permission_interrupt_cancel.py`（43 passed）与 `test_flash_checkpoint_startup.py`、`test_checkpoint_singleton.py`（`CHECKPOINT_TYPE=persistence`，12 passed），合计 55 passed，变更行 `ruff check` 与静态门禁零告警。

## 已知遗留

- `_JSONL_CHECKPOINTER_BY_ROOT` 对 `JsonlCheckpointer` 实例持有强引用；在企业版高租户数场景下，被 `TenantAgentPool` 淘汰的空闲租户若不再有后续访问，其已打开的句柄会保持至进程退出。云端单 runtime 与个人版不受影响，后续可在缓存层引入 LRU 上限或在租户下线时显式调用 `release()` / `close()` 回收。
