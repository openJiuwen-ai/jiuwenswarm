---
id: F_20261204_0808_swarm-shield-cutover
title: JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾）
type: F
author: GYHHelloworld
author_email: guoyihu1@huawei.com
modules:
- jiuwenswarm/agents/harness/common/rails/permissions
- jiuwenswarm/agents/harness/common/rails/interrupt
- jiuwenswarm/server/runtime/agent_adapter
- jiuwenswarm/server/jiuwenmate
- jiuwenswarm/channels/process_cli
- jiuwenswarm/runtime
files:
- pyproject.toml
- uv.lock
- jiuwenswarm/agents/harness/common/rails/permissions/permission_compose.py
- jiuwenswarm/agents/harness/common/rails/permissions/permissions_persist.py
- jiuwenswarm/agents/harness/common/rails/permissions/permission_interrupt_rail.py
- jiuwenswarm/agents/harness/common/rails/permissions/permission_runtime.py
- jiuwenswarm/agents/harness/common/rails/permissions/permission_key.py
- jiuwenswarm/agents/harness/common/rails/permissions/send_file_path_guard.py
- jiuwenswarm/agents/harness/common/rails/permissions/path_guard_exemptions.py
- jiuwenswarm/agents/harness/common/rails/permissions/policy_eval.py
- jiuwenswarm/agents/harness/common/rails/permissions/owner_scopes.py
- jiuwenswarm/agents/harness/common/rails/permissions/shell_path_context.py
- jiuwenswarm/agents/harness/common/rails/permissions/tool_decision_facts.py
- jiuwenswarm/agents/harness/common/rails/permissions/auto_reviewer.py
- jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/
- jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
- jiuwenswarm/agents/swarm/providers/member_rails.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- jiuwenswarm/server/jiuwenmate/permission_runtime.py
- jiuwenswarm/channels/process_cli/permissions.py
- jiuwenswarm/runtime/client_tools.py
- tests/unit_tests/agentserver/permissions/
- tests/unit_tests/process_cli/test_permission_boundary.py
designs: []
design_note: 方案与取舍见桌面任务规划《shield整合-任务规划.md》v2 及 P1-shield整合设计.md（跨仓设计，
  本仓未建 D 记录）；本 F 记录 swarm 侧实际实施、决策与验证。
path_time: 08:08
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261204_0808_swarm-shield-cutover.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: swarm-shield-cutover
path_date: '2026-12-04'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261204_0808_swarm-shield-cutover.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 2dee56039f8d860e4d6f999f69b12dd18224f61e
  migration_sha256: b10c9457382c4050d4dbfa69a98adb59f4c11d36d7d60c7ffbad5b223f569b91
- migration_source: .agents/agent-docs/features/F_20261204_0808_swarm-shield-cutover.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 2dee56039f8d860e4d6f999f69b12dd18224f61e
  migration_sha256: b10c9457382c4050d4dbfa69a98adb59f4c11d36d7d60c7ffbad5b223f569b91
migration_source: .agents/agent-docs/features/F_20261204_0808_swarm-shield-cutover.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 2dee56039f8d860e4d6f999f69b12dd18224f61e
migration_sha256: b10c9457382c4050d4dbfa69a98adb59f4c11d36d7d60c7ffbad5b223f569b91
---

# JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾）

## 背景与目标

按《shield整合-任务规划.md》：工具权限判定收敛到 agent-security 的 `agent_shield.tool_permission`，
宿主只保留配置合成、发布与交互编排；core 与 swarm 钉同一安全仓版本。swarm 侧分三批：

1. **P3-a**：`openjiuwen-security` 改本地 path 依赖（editable），`JiuwenSwarmPermissionInterruptRail`
   基于 core 新 rail 重写；发布口收敛为 写盘成功方 → `update_permission_config` → `rail.update_config`
   → `manager.update_config`。
2. **P3-b**：三处自建引擎归零（`ProcessCliPermissionEngine` 子类化、`permissions_persist` 的
   `PermissionEngine(...)` 复算、`owner_scopes` 的 `OJPermissionEngine(...)`），18 个文件对引擎内部
   符号的引用消除（改走 `check_permission` / `evaluate_global_policy_directly` / `PermissionResult`
   扩展字段）。
3. **P3-c（本批收尾）**：无重复实现核查、send_file 探针通道对齐修复、两处新增点复查、文档与双语。

## 关键实施决策

- **d3 裁决落地**：`owner_scopes.check_avatar_permission` 走
  `manager.evaluate_global_policy_directly(key=/config=)`（恒评全部组件，等价 develop
  `include_external_directory=True`）；`permissions_persist._check_approval_accesses` 收敛为一次
  `check_permission(config=)`，native 投影经 `bind_native_accesses` 注入，asks 取
  `result.ask_accesses`，SEND_FILE 特评留宿主，DENY 抛 `PermissionApprovalInvalidated`。
- **runtime 上下文通道（P1-3）**：`workspace_root` / `trusted_dirs` 经 `runtime.*` 键发布；
  rail 通过 `set_workspace_root` 同步，不再持有引擎私有字段。
- **会话 key（S1/S4）**：新增 `permission_key.py`，`session_permission_key(bound_session_id)`；
  会话结束 `uninit` → `remove_config` 只回收本会话登记。
- **配置合成留宿主**：`permission_compose.py` 删除对 5 个引擎内部函数（`severity_to_action`、
  `inline_package_command_rules`、`merge_package_sensitive_paths`、`merge_package_net_urls`）的依赖；
  包规则内联/合并由 shield 各组件按 `package_builtin_rules` 开关在 configure 消化（d2）。显式写
  `shell_allowlist: None`（G2 差异：shield 缺键时启用内置命令白名单并对外命令 DENY，比 develop 严）。
- **enabled 布尔收敛（本批）**：develop 引擎按真值语义接受 YAML 的 `enabled: 1`；shield 引擎构造
  要求布尔。`compose_host_effective_permissions` 出口统一 `bool(out["enabled"])`，保持"非零即开"
  的 develop 等价判定（`test_exit_smart_requires_exact_enabled_true[1]` 依赖此行为：smart 退出仍
  要求 exact True，但普通权限 rail 必须可用）。
- **落盘合并触发口径（本批）**：`persist_exact_permission_allow_rule` 恢复 develop 的
  tiered 单层复算触发（`evaluate_tiered_policy(baseline, ...)` == ASK 才补工具级 allow）。manager
  整体判定含 file_guard 抬升，tiered 已放行时它也是 ASK；若以整体判定触发合并，
  `merge_permission_allow_rule_into_permissions` 内部 tiered 复算会拒绝并误抛
  `approval_rule_unavailable`（`test_exact_path_increment_retains_other_user_and_session_paths`
  回归暴露）。
- **P3-8 无重复实现核查（只删不加）**：`network_scope.py` / `url_safety.py`（宿主评审编排，
  留）；`path_guard_exemptions.py`（技能目录与 /dev/null 豁免，shield 无此能力，只消费 checker
  级结果、仅弃权 defaults-ask，不产 allow，留）；`send_file_path_guard.py`（参数适配 + 最严聚合，
  逐条判定来自 shield checker，留）；`protected_paths.py` / `native_path_context.py` /
  `openjiuwen_contract.py` / `_auto_permission/`（配置数据 / ContextVar 适配 / 契约 / 产品编排，
  留）；`policy_eval.py`（P3-4 已去 `_engine`，判定走 manager，留）。
  git grep 确认：`import openjiuwen.harness.security.permission_engine`、`from permission_engine`
  为 0（仅审计 label 等字符串）；`PermissionEngine(` 实例化为 0；`policy_eval.py` 无
  `base_rail._engine` 访问。
- **owner_scopes `_match_url_pattern` 复查（留）**：匹配的是宿主自有 `owner_scopes` 配置条目
  （channel/user/tools/patterns）与工具参数，属配置解析而非网络判定；网络 allow/deny 结论仍来自
  manager 判定后按最严合并。通配复用 shield `match_wildcard` / `match_path` 原语，未重写匹配管线。
- **permissions_persist `_run_permission_judgment` 复查（保留现状）**：manager 判定为 async、宿主
  persist 链路为 sync。无 running loop 时 `asyncio.run` 直跑；rail 回调可能运行在事件循环内
  （审批/重放链路），故保留线程池分支：`contextvars.copy_context()` 保证 ContextVar（权限上下文、
  native 投影）跨线程可见；executor 用 `with` 即建即毁，无泄漏。若未来调用链确认全部无 loop，
  可删线程池分支；当前保守保留。

## 与设计的偏差

- `send_file_path_guard`：上一批把 `_evaluate_paths` 改为 `evaluate_accesses` 逐条探针（native
  模式下屏蔽 shield 对 `send_file_to_user` 原始参数的抽取，避免遮蔽注册 schema 通道）。本批归因
  确认：探针消费 shield `evaluate_accesses` 的"全 ALLOW 弃权返回 None"语义
  （file_guard.py b1 注释），与 develop `_resolve_one` 恒返回具体结果不同；None == "路径层无异议"
  == develop ALLOW，判定等价，产品已按 None→allow 处理，属测试断言锁旧行为。
- `tool_decision_facts._core_accesses` native 投影分支保留适配器冻结路径原形
  （`test_native_path_alignment` 锁定"facts 与 live arguments 同一身份"的安全不变量），
  不做 posix 归一；POSIX 上 str 与 as_posix 同形，仅 Windows 表现不同。
- 审计 local-details（`persistent_audit._is_private_audit_file`）依赖 POSIX 描述符私有性
  （st_mode 0o600、geteuid）。Windows 描述符 mode 恒 0o666 且无 geteuid，规则无法在 Windows
  用真实文件演练；相关测试在 Windows 跳过（`test_reviewer_local_audit` 5 项），Linux CI 全量覆盖。

## 验证

环境：Windows 11（无 symlink 特权，开发者模式未开）、Python 3.11（uv）、
`openjiuwen-security` editable 指向本地 agent-security（`shield_cutover_1203`）、
core 经 `PYTHONPATH` 指向本地 agent-core 工作区（P2 改造后状态）。

- `uv run pytest tests/unit_tests/agentserver/permissions`：**2080+ passed / 0 产品失败**；
  剩余失败均为本机环境限制（见下），13 errors 为 path_guard_exemptions 夹具建 symlink 触发
  WinError 1314（环境）。
- send_file 探针通道：`test_send_file_path_guard.py` 16 passed（含 native 聚合、legacy schema、
  逐条探针、fail-closed 各路径）；`test_auto_permission_host_snapshot.py` trusted-dir 轴 4 项
  通过（None→allow 对齐后）。
- 收尾修复回归：`test_installed_permission_snapshot` / `test_permission_reload_activation` /
  `test_shell_path_context` / `test_openjiuwen_contract` /
  `test_agentserver_permissions_regressions` / `test_permission_storage_transaction` /
  `test_auto_reviewer` / `test_session_native_write_owner`（40 passed）等定向通过。
- P1-4/A1 差异矩阵记录：shield shell_allowlist 缺键语义以显式 `shell_allowlist: None` 关闭。

已知环境限制（非产品缺陷，Windows 本机）：

| 测试 | 原因 |
| --- | --- |
| `test_code_smart_f01` ×7、`test_reviewer_locations` ×1 | 建 symlink 需 SeCreateSymbolicLinkPrivilege（UAC/开发者模式），本机未授权 |
| `test_native_path_alignment` ×2 | rg.exe 引号解析（PowerShell GBK 报错）、bash 缺失 |
| `test_path_guard_exemptions` 13 errors | 夹具 `os.symlink` 触发 WinError 1314 |
| `test_reviewer_local_audit` ×5 | 跳过：audit local-details 规则需 POSIX mode 位 |

## 遗留与后续

- core `permission_engine/` 过渡 shim 与 `tiered_policy` / `patterns` 的兼容转出按计划 P4 删除；
  届时复核 `permissions_persist` 对 `openjiuwen.harness.security.tiered_policy.evaluate_tiered_policy`
  的依赖（P4 后需改为 shield 公开面或宿主自持 tiered 视图）。
- `Microsoft/`、`jiuwenswarm/channels/web/frontend/tests/live_ws/` 为工作区遗留未跟踪目录，不属本批。
- G3 验收（swarm 接入门）待 P3 全部事项合入后执行；S1/S3/S4 运行证据随 G3 采集。

## 双语

本批未新增终端用户可见文案（弹窗/回显/提示语均沿用既有 key 或内部诊断串），
`locales/zh.json`+`en.json` 与 `common/i18n/catalog/zh.yaml`+`en.yaml` 无需变更。
