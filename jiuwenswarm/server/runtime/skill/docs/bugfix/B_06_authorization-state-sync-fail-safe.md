# 技能授权门禁 feature-state 同步被一刀切 fail-closed：state.json 权限故障中止全部工具调用

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_06 / authorization-state-sync-fail-safe |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/skill_authorization_rail.py`（`_bind_session_files` / `sync_feature_state`） |
| 归档日期 | 2026-12-14 |
| 关联 spec | S_05_agent-skill-rails.md（`_bind_session_files` 失败语义 / N2 / 修改检查单） |
| 发现渠道 | 线上会话定界（E-1210-2210-e66e：session `officeclaw_2fad46c2d8f6f92817ac21a1` 的 `.skill_authorization/state.json` 出现 `[Errno 13] Permission denied`） |

## 复现场景

Windows 下会话目录 `.skill_authorization/state.json` 被拒绝访问（`[Errno 13]`）时，
`SkillAuthorizationRail._bind_session_files` 在每次 `before_tool_call` 都调用
`store.sync_feature_state()`，其内部经 `operate` 读 `state.json` 抛 `OSError`，
被转成 `AbortError("Skill authorization storage unavailable")`；配合
`@fail_closed_permission_callback`，一次本地文件故障就把当次工具调用中止了。

关键放大点：即使 `skill_authorization.enabled=false`（默认关闭），
`_bind_session_files(sync_policy=True)` 里 `(sync_policy or not enabled)` 恒真，
`sync_feature_state` 仍**无条件**执行——关闭态也照常读盘、照常被 EPERM 击穿。

## 根因

`_bind_session_files` 把两类语义不同的操作混在一起：

- `bind_session_file_context(scope[0], root)`：绑定 core 骨架 Grant 落盘身份
  （仅设 contextvar，不做 I/O）——这是**授权关键身份绑定**。
- `sync_feature_state`：**纯记账**——策略中途被关闭时退休持久化 Grant、
  对齐 `feature_enabled` 标志。它不裁决任何授权。

`sync_feature_state` 的异常被统一 `raise AbortError`。但这一失败**与授权裁决无关**：
Grant 退休写盘是否成功，取决于 `operate` 的写是否成功，与本 rail 抛不抛异常无关——
抛 AbortError 并不能让退休成功，只是额外把当次工具调用"连坐"中止。因此把
`sync_feature_state` 从 fail-closed 改为 fail-safe 不损失任何安全，只去掉
"连坐中止"这个纯负面副作用。

（与 B_02 同源：B_02 修的是 `skill_active_state` 的记账路径，本 rail 的
feature-state 同步是同一"一刀切 fail-closed"的漏网路径，属相同问题类比收敛。）

## 修复口径

`sync_feature_state` 失败时**降级放行**：记诊断日志（`session_id` / `errno` /
`winerror` + `exc_info`）后继续本轮，不再抛 `AbortError`。授权决策本身仍在
core 骨架 `super().before_tool_call()` 内 fail-closed，不受本改动影响。

安全等价论证：`sync_feature_state` 只在"策略被关闭"时退休 Grant。若退休写失败，
盘上残留旧 Grant；但此时 `_feature_enabled()` 已为 False，core 的 Grant 判定不消费
这些 Grant（8 处判定读实时配置），残留 Grant 惰性（若之后重新启用，
`sync_feature_state(enabled=True)` 会再度尝试对齐）。激活 / 切换 / 完成 / 复活等
授权关键路径的 fail-closed 语义不变。

**退休方向失败必须落 degraded（评审补充）**：只论证"Grant 决策不消费"不完整——
凭据注入是另一个消费面。会话先经授权（doc 落 `active_skill`）→ 策略被关闭 →
退休 sync 因"读好写坏"类故障失败（磁盘满 / 写权限 EPERM：读 `state.json` 仍成功）
→ doc 残留 `active_skill`；`skill_credential_injection_rail.before_tool_call` 经
`get_session_active_skill` 读盘上 `active_skill` 注入凭据，该链路不查实时开关、
也不感知本次降级，窗口内旧凭据持续注入。故 `enabled=False` 的 sync 失败分支调用
`mark_skill_state_degraded(session_id)`，让 `get_session_active_skill` 短路返回
`None`（与 B_02「清理失败标记 degraded 防注入旧凭据」同一 fail-safe 模式）；
下一次退休方向 sync 成功即退休事务已提交（`operate` 的同一事务同时清 Grant 与
`active_skill`），再 `clear_skill_state_degraded`。rail 用独立集合只解除自己标记的
degraded，不误清 B_02 记账路径的护栏；启用态成功只撤回归属、不解除 degraded
（停用期残留旧 `active_skill` 不能被"重新启用"复活，留给下一次成功激活写入解除）。

**值变化才 sync（本修复的补充优化）**：`sync_feature_state` 内部幂等
（`feature_enabled` 未变即 no-op、`operate` 只在变化时落盘），但每次调用仍要
加锁+读盘。rail 增加 per-`(sessions_root, session_id)`「上次成功 enabled」缓存，
值未变即跳过 sync，把「每工具调用一次读盘」降到「每次 enabled 翻转 / 会话根变更
一次」；关闭态（默认部署）从「每工具调用读两次」降到「全程一次」。失败不写缓存
→ 下次工具调用自动重试，锁释放 / 权限恢复后自愈。跨进程安全：缓存的是「本 rail
上次成功 sync 的 enabled」，enabled 翻转（含另一 Pod 改策略后本 Pod 配置同步）必然
绕过缓存重新对齐；盘上 `feature_enabled` 与本进程 enabled 一旦一致，重复 sync
本就是 operate 层幂等 no-op，缓存只是提前短路，不改变「策略关闭时退休 Grant」语义。

**缓存键必须带 root（评审补充）**：`sync_feature_state` 记账对象是 `bind_session_file_context(session_id, root)` 决定的会话文件，而 `_sessions_root` 是构造期快照、逐请求刷新（S_05 / BUG20261202429073），同一 rail 实例上同一 session_id 可能先落兜底 root、后切真实租户 root。只按 session_id 缓存会让兜底 root 的首次 sync 挡住真实 root 的退休/对齐（旧代码每次调用都 sync，具备换根自愈能力）。修复：键改为 `(str(root), session_id)`，且 `set_sessions_root` 检测到 root 变更即清空 `_feature_synced` 与降级归属（root 未变保留缓存，避免每请求重读）。

## 拒绝的方案

- **维持 fail-closed**：一次本地文件权限故障继续把整批普通工具调用拖死，本 bug
  不修。
- **把整条 `before_tool_call` 都 fail-safe**：授权裁决本身（core 骨架）必须
  fail-closed，放行会破坏授权安全，不可接受——本改动只放松 `sync_feature_state`
  这一记账路径，身份绑定（`bind_session_file_context`）与授权裁决保持原语义。

## 测试

- `tests/unit_tests/agentserver/test_skill_authorization_permission_rail.py`：
  `test_gate_storage_failure_aborts_instead_of_skipping_authorization` 反转为
  `test_gate_storage_failure_degrades_instead_of_aborting`（先红后绿）——sync 抛
  `TimeoutError` 时不再抛 `AbortError`，且记 `[skill_authorization] feature-state
  sync failed` 诊断日志。
- `test_gate_syncs_policy_without_repeating_enabled_transaction`：关闭态参数由
  `(False, False, 2)` 改为 `(False, False, 1)`——关闭态 before/after 各 sync 一次
  的徒劳 I/O 被值缓存消除，before 一次 sync 后 after 命中缓存跳过。
- 新增 `test_gate_feature_state_sync_cached_across_tool_calls`：enabled 不变时，
  连续 3 次 `_bind_session_files` 只 sync 1 次（值缓存命中）。
- 新增 `test_gate_feature_state_sync_retries_after_failure`：第一次 sync 失败不写
  缓存、降级放行；第二次重试成功写缓存；第三次命中缓存不再 sync（自愈后回零 I/O
  稳态）。
- 新增 `test_gate_feature_state_cache_scoped_by_sessions_root`：兜底 root 与真实
  租户 root 各自 sync 一次，换根后不得沿用旧根的同步结论。
- 新增 `test_gate_sync_failure_marks_degraded_only_for_retirement_direction`：
  启用方向失败不落 degraded；退休方向失败落 degraded（凭据注入短路）。
- 新增 `test_gate_retirement_sync_success_clears_degraded`：退休方向 sync 成功后
  解除本 rail 标记的 degraded，并清空降级归属。
- 回归基线：`test_skill_authorization_permission_rail.py` 34 passed；
  `test_file_skill_grant_store.py` + `test_skill_active_state.py` +
  `test_subagent_skill_authorization_config.py` 111 passed、2 failed（Windows
  symlink `WinError 1314` 环境预存失败，与本修复无关，B_02 已登记）、1 skipped。
  评审补充后重跑：`test_skill_authorization_permission_rail.py` 37 passed；上述
  三文件加 `test_code_adapter_skill_rails.py` 合计 119 passed、2 failed（同上
  symlink 环境预存）、1 skipped。

## 已知遗留

- 本反馈单（E-1210-2210-e66e）的**主根因**（`agent_ras` repeat_tool 失败计数跨
  请求不复位、bash 工具 cmd.exe 兜底、relay-claw 误文案映射）在 openjiuwen /
  relay-claw 仓，不在本仓，需另行修复；本 bugfix 只覆盖其中"state.json 故障 →
  工具被中止"这条次生路径及其徒劳 I/O 放大。
