# Checkpointer 可配置 JSONL 事件日志后端接线

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-04 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/deep/checkpoint_db.py`、`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`、`jiuwenswarm/resources/config.yaml`、`tests/unit_tests/agentserver/test_checkpoint_jsonl_wiring.py` |
| 关联 spec | [S_03_runtime-agent-management.md](../specs/S_03_runtime-agent-management.md)、[S_19_cancellation-settlement-and-finalization.md](../../../agents/harness/docs/specs/S_19_cancellation-settlement-and-finalization.md)、[S_21_pause-checkpoints-and-context-repair.md](../../../agents/harness/docs/specs/S_21_pause-checkpoints-and-context-repair.md) |
| 测试基线 | 新增 M3 接线与全链路兼容测试 11 passed；叠加存量 checkpoint / prewarm / permission_interrupt_cancel / session_ops 回归合计 96 passed |
| Refs | #6968 |

## 背景

既有 `jiuwenswarm` 的两处 Checkpointer 初始化入口——进程级共享入口 `checkpoint_db.ensure_persistent_checkpointer()` 与租户/工作区级入口 `interface_deep.JiuWenSwarmDeepAdapter.set_checkpoint()`——均硬编码构造 `PersistenceCheckpointerProvider()` 与 `CheckpointerConfig(type="persistence", ...)`。在云盘 / NFS / K8s PVC 部署环境下，SQLite 单文件 `checkpoint.db` 存在字节锁不可靠导致的 `disk I/O error` 风险，且同一租户域内所有会话共享单份文件。

`agent-core`（openjiuwen）已落地顶层 `type="jsonl"` Checkpointer 后端（每会话独立 `<root>/<session_id>.jsonl` 物理文件 + 跨平台 `.lock` 单写者锁 + 双阈值分段滚动与段首 `op="snapshot"` 基线，并通过 `CheckpointerFactory.create()` 自动导入注册）。本特性将 `"jsonl"` 后端统一接入 `jiuwenswarm` 全部 Checkpointer 装配入口，同时保持默认未配置场景下的 `"persistence"` 行为零破坏。

## 决策

1. **统一配置解析与构造收口于 `checkpoint_db.py`**：
   - 新增 `get_configured_checkpoint_type(config=None)`，解析优先级为 `CHECKPOINT_TYPE` 环境变量 > `config.yaml:checkpointer.type` > 默认 `"persistence"`。
   - 明确 `CHECKPOINT_TYPE`（选择后端大类：`persistence` / `jsonl` / `agentarts` / `in_memory`，未支持类型在入口 fail-fast 抛 `ValueError`；`agentarts` 后端的接线见 [F_13_agentarts-memory-checkpointer.md](F_13_agentarts-memory-checkpointer.md)）与 `CHECKPOINT_DB_TYPE`（仅在 `type=="persistence"` 内部选择 `sqlite` / `mysql` / `postgresql`）严格正交；当 `type=="jsonl"` 时完全忽略 `CHECKPOINT_DB_TYPE`。
   - 新增 `build_checkpointer_conf(checkpoint_type, default_checkpoint_dir, *, tenant_scope=None, config=None)` 与 `attach_enterprise_db_client_if_needed(...)`，两处装配入口共用同一套解析和构造逻辑，彻底消除重复拼接与 `PersistenceCheckpointerProvider()` 硬编码。
2. **严格遵守 `jsonl` 6 键白名单与路径防嵌套 / 多租户隔离**：
   - `type="jsonl"` 分支仅透传 `root`、`max_segment_bytes`、`max_segment_events`、`fsync`、`max_open_handles`、`idle_timeout_seconds`，绝不注入 `db_type` / `db_path` / `db_client` 等 `persistence` 专属键。
   - 调用方传入的 `default_checkpoint_dir` 本身即为 `.checkpoint` 目录（`get_checkpoint_dir()` 或 `Path(user_ws) / ".checkpoint"`），不再二次拼接 `.checkpoint`，杜绝 `.checkpoint/.checkpoint` 双重嵌套。
   - 配置全局覆盖根路径（`CHECKPOINT_JSONL_ROOT` 或 `checkpointer.conf.root`）时，共享入口落 `<root>`，存在独立工作区的多租户入口自动落 `<root>/<service_id>/<agent_id>/`，避免跨租户相同 `session_id` 碰撞同一 `.jsonl` / `.lock` 文件。
   - 支持环境变量 `CHECKPOINT_JSONL_MAX_SEGMENT_BYTES` / `CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS`（正整数校验）覆盖分段滚动阈值。
3. **保留 `[PERF]` 包装与准确日志**：
   - `ensure_persistent_checkpointer()` 保留对公开协程方法的 `[PERF]` 耗时打点包装（`JsonlCheckpointer` 未使用 `__slots__`，原生兼容）。
   - 两处入口就绪日志统一通过 `format_checkpointer_log_target()` 输出 `type=<type>` 与真实落盘目标（`root=...` 或 `path=...`），不再硬编码打印 `checkpoint_path / "checkpoint"`。
4. **`config.yaml` 模板声明开放分桶保活**：
   - 在 `jiuwenswarm/resources/config.yaml` 显式声明 `checkpointer: { type: persistence, conf: {} }` 及参数注释说明。`type: persistence` 保持默认零变更，`conf: {}` 空表作为开放分桶使个人版启动时的 `cleanup_override_against_template()` 与 `_deep_merge()` 完整保留用户覆盖的 `checkpointer.type` 与 `checkpointer.conf` 参数。
5. **最小化改动 `interface_deep.py` 并兼容既有单测 patch 点**：
   - `attach_enterprise_db_client_if_needed()` 支持注入 `is_enterprise_fn` / `build_mysql_engine` / `build_postgresql_engine`，使 `interface_deep.py:set_checkpoint()` 改动量最小化且兼容存量测试在 `interface_deep` 模块上的 monkeypatch 边界。

## 拒绝的方案

1. **在 `config.yaml` 中将 `checkpointer:` 整段注释掉**：
   - 拒绝理由：`jiuwenswarm/common/config.py` 的 `_prune_override_keys()` 与 `jiuwenswarm/common/utils.py` 的 `_deep_merge()` 会自动删除用户 override 中模板不存在的键。若模板中注释掉 `checkpointer:`，个人版用户配置 `checkpointer.type: jsonl` 后会在下次启动 `update_config()` 时被静默清理。改为保留默认 `type: persistence` + 开放空表 `conf: {}` 既保默认零变更又保用户配置不丢失。
2. **复用 `CHECKPOINT_DB_TYPE=jsonl` 复用既有数据库开关**：
   - 拒绝理由：`CHECKPOINT_DB_TYPE` 是企业版在 `type="persistence"` 内部选择 SQL 引擎（SQLite/MySQL/PostgreSQL）的开关，与顶层 Checkpointer 后端大类属于不同抽象层；混用会导致切换 `jsonl` 与残留 `CHECKPOINT_DB_TYPE=mysql` 环境变量产生语义冲突。
3. **在 `interface_deep.py:set_checkpoint()` 内独立再写一套 `jsonl` 配置拼接**：
   - 拒绝理由：会导致共享入口与租户入口在优先级、阈值解析、白名单边界上漂移，违背单一真相源原则。
4. **静默过滤所有未知 `yaml_conf` 键**：
   - 拒绝理由：不在代码侧注入 `persistence` 专属键，但保留用户误拼写的未知键交由 `agent-core` 的 `JsonlCheckpointerOptions.from_conf()` fail-fast 抛 `ValueError`，防止参数拼错（如 `max_segment_byte`）被静默忽略。

## 验证

- `tests/unit_tests/agentserver/test_checkpoint_jsonl_wiring.py`（11 项）：覆盖配置优先级、6 键白名单与非法阈值校验、`config.yaml` 合并保活、默认 `persistence` 零破坏、YAML/ENV 切换与 `[PERF]` 包装、`CHECKPOINT_DB_TYPE` 正交、防双层 `.checkpoint` 嵌套、全局 `CHECKPOINT_JSONL_ROOT` 下跨租户同 `session_id` 隔离，以及真实 `JsonlCheckpointer` 下的早 checkpoint（`StreamEventRail._maybe_early_checkpoint`）、`session_ops`（`fork_session` / `copy_session_state` / `rewind_session_context`）、SkillTurbo HITL（主 Agent 与 `{card.id}__skill_turbo` 双实体隔离及 isolated clear）、离线权限取消结算（`settle_persisted_cancelled_confirm_interrupt`）。
- 存量回归：`test_checkpoint_singleton.py`、`test_flash_checkpoint_startup.py`、`test_prewarm.py`、`test_permission_interrupt_cancel.py`、`test_session_ops_fork.py`、`test_session_ops_state_copy.py`、`test_session_ops_rewind_turns.py`、`test_session_ops_warmup.py`。

## 已知遗留

- 多进程同时向同一 `session_id` 并发写入竞争（单写者 Level 1 锁明确不覆盖）不在本特性范围内。
- `deepresearch/tools.py` 中 `_open_checkpoint_db_ro()` 仍为历史只读 SQLite 诊断辅助逻辑，不在本特性改造范围内。
