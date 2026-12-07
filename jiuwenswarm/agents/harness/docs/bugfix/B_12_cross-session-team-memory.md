# B_12 — 专家团团队记忆按 session 目录隔离，新对话 thread 读不到历史记忆

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_12 / cross-session-team-memory |
| 关联模块 | `jiuwenswarm/agents/harness/team/team_manager.py`、`jiuwenswarm/agents/harness/team/team_memory_scope.py`（新增）、`jiuwenswarm/server/handlers/bootstrap.py`、`jiuwenswarm/server/handlers/team.py`、`jiuwenswarm/server/handlers/chat.py`、`jiuwenswarm/server/handlers/_shared.py` |
| 日期 | 2026-12-03 |
| 严重程度 | 高：同一专家团的新 thread 无法读取已有团队记忆 |
| 关联 spec | 无独立 spec（team 域尚未立约）；本修复依据 team 运行时隔离与 team memory 的现有实现 |
| 测试基线 | 共享范围调整与删团并发修复后，Linux 定向回归 491 项通过 |

## 现象与影响

同一个专家团：

- 在同一对话 thread 内继续执行，能加载之前的 `TEAM_MEMORY.md`；
- 新开一个对话 thread、选择同一个专家团，团队记忆为空。

本机实测证据（2026-12-02）：

```text
~/.office-claw/.jiuwenclaw/.agent_teams/oc_team_preset-software-dev/            # 只有 .team-meta
~/.office-claw/.jiuwenclaw/.agent_teams/oc_team_preset-software-dev_officeclaw_1a1f5a6e254_ae1f83cce3e4/team-workspace/team-memory/TEAM_MEMORY.md
~/.office-claw/.jiuwenclaw/.agent_teams/oc_team_preset-software-dev_officeclaw_1a212197334_c0ccf4411bb8/team-workspace/team-memory/TEAM_MEMORY.md
```

`.agent_teams` 下共有 32 份 `TEAM_MEMORY.md`，全部落在 session 作用域目录；逻辑团目录下没有记忆。团队模板快照确认 `lifecycle=persistent`、`memory.enabled=true`、`auto_extract=true`、`shared_memory=true`、`spawn_mode=inprocess`。

影响：所有持久化专家团的“团队级共享记忆”实际退化为 session 级私有记忆；新 thread 无法继承历史决策/经验。

## 关联契约

- 运行时团队身份必须保持 session 作用域：task board、team DB、worktree、workspace 的隔离不能改为逻辑团级。
- `TeamAgentSpec.memory.team_memory_dir` 是 core 提供的程序化覆盖字段（`Field(exclude=True)`，不走 relay 序列化）。
- team memory 的读取与提取只认 `team_memory_dir`：`agent_configurator._build_memory_manager` 用它创建 `SharedMemoryManager`，`TeamMemoryManager` 的注入与后台提取都使用它。

## 根因与修复决策

### 根因链路（已验证）

1. relay 每个对话 thread 都会创建 jiuwen session 并绑定团队：
   `RelayClawAgentService.ts:3562-3596`（`team.binding.create` → `session.create` → `team.session.bind`）。
2. jiuwenswarm 把 session 作用域运行名写入 spec：
   `team_manager.py:760-775`（`build_session_scoped_team_name`）、`:1163-1170`（`spec.team_name = runtime_team_name`）。
3. core 用 `ctx.team_spec.team_name`（即 session 作用域名）推导默认记忆目录：
   `agent_configurator.py:971-1013`、`paths.py:169-172`。
4. core 虽然支持 `spec.memory.team_memory_dir` 覆盖，但 jiuwenswarm 从未设置它（全仓 grep 无赋值）。

因此每个 session 各得一份记忆目录。

### 修复选择

在 `TeamManager._load_session_team_spec()` 中把“运行时团名”和“记忆归属团名”解耦：

- 仅当 `memory` 存在、`lifecycle=persistent`、`memory.enabled` 与 `memory.shared_memory` 均为真、逻辑团名非空时，设置
  `spec.memory.team_memory_dir = <AGENT_TEAMS_HOME>/_shared_team_memory/<encoded 逻辑团>/gen-<N>`；
- **不修改** `spec.team_name`；
- 共享记忆放在独立目录，完整删团时持有逻辑团级生命周期锁，递增代际后清理旧代。建团加载遇到锁竞争时最多在线程池等待 2 秒，超时沿用会话级记忆。
- 显式绑定、聊天自动绑定和删团使用同一个逻辑团文件锁。删团占用锁时，绑定请求返回可重试的 `CONFLICT`，会话记录与绑定保留原状。
- 已绑定旧会话在发送或恢复聊天时，从可信路由元数据补齐缺失的会话归属。补齐只影响会话管理权限，记忆继续按逻辑团共享。
- 删团的会话和历史清理仍按会话身份检查。团队还有其他会话或未核实的绑定时，只清理本次允许删除的会话，并保留团队目录和共享记忆。
- 逻辑团名使用防碰撞编码：可读前缀（≤32 字符）+ 原始团名的**完整** SHA-256（base64url，43 字符）。core 的 `_safe_segment` 是损失性的（`team a` 与 `team_a` 都变成 `team_a`，中文都变成 `team`），不能直接用于目录身份；
- 记忆目录带代际 `gen-<N>`，删除时原子递增 `gen` 并只移除 **<= 被锁代际** 的目录；并发进程在 bump 后写出的 `gen-N+1` 必须保留；代际状态按逻辑团存储；
- 代际状态保存在逻辑团目录下的 `.state/generation.json`。首次使用从 `gen-0` 开始。状态文件读取失败或内容损坏时记录告警，并停止使用该共享命名空间，避免把旧目录识别为有效代际。更新代际与清理目录在线程池执行，已开始的写盘操作完成后才释放文件锁；
- `temporary` 团、`shared_memory=false`时保持原行为（不设置覆盖）。

### 共享范围

2026-12-07 起，同一逻辑团队在同一数据目录内共享同一份团队记忆。账号、租户和请求身份均不参与目录定位。此前按租户和用户存储的记忆文件留在原路径，切换时不自动合并或公开这些记录。

### 并发策略

core 的 `TeamMemoryManager._extract_lock` 是单实例 asyncio.Lock，挡不住同一逻辑团两个 session 并发提取。本修复在宿主层包装 `openjiuwen.agent_teams.memory.extractor.run_team_memory_extraction`：

- 进程内按记忆目录持有 `asyncio.Lock`；
- 跨进程用 `portalocker` 锁 `<team_root>/.locks/<hash>.lock`（存放在代际目录之外）；
- 锁覆盖“读旧文件 → LLM 合并 → 覆盖写”全过程；
- 提取在持锁后校验当前 `gen` 与目录代际一致，不一致（删除/重建后）直接跳过；
- 获取锁失败时跳过本轮提取（fail-safe，不冒险丢更新）。

不修改 agent-core；`TeamMemoryManager` 在方法体内导入该函数，模块属性替换对其生效。

### 历史记忆迁移

历史 session 目录没有可靠的用户归属，不能批量合并。新共享目录首次使用时：

- 若共享 `TEAM_MEMORY.md` 不存在，从**当前 session 自己的**旧 session 作用域目录复制一份；
- 不合并其他旧 thread 的记忆；
- 已有共享文件时不覆盖；
- 旧会话只可以为 `gen-0` 提供初始内容。显式删团发布的新代不会再导入没有代际标记的旧文件。
- 迁移在线程池执行，选代和迁移受生命周期锁保护。写入临时文件后用 `os.link(tmp, target)` 原子发布（目标已存在则放弃），无需等待提取锁，也不会覆盖并发提取刚写入的文件；
- 硬链接不支持时**直接跳过迁移**，不再走任何可回滚的创建路径；任何失败清理都可能 unlink 掉并发提取刚写入的新文件；
- 发布后若代际已被删除推进，立即移除刚写出的代际目录，避免复活已删记忆。

### 拒绝的方案

- 把 `spec.team_name` 改成逻辑团名：破坏 task board / team DB / worktree / workspace 的 session 隔离。
- 把共享记忆放在 `team_home(逻辑团)` 下：运行态目录清理会绕过共享记忆的代际锁。
- 直接用 core 的 `_safe_segment(逻辑团名)` 作为目录身份：`team a` / `team_a`、不同中文团名会碰撞（复审第 2 轮 P1-1）。
- 用同步 `portalocker` 迁移旧记忆：提取持锁期间会阻塞 AgentServer 事件循环（复审第 2 轮 P2-3）。
- 删除只清目录不加代际/锁：停团触发的后台提取会在删除后把 `TEAM_MEMORY.md` 写回来（复审第 3 轮 P1-1）。
- 用户目录只在清洗变化时追加摘要：字面量等于别人“清洗+摘要”结果的 id 会碰撞（复审第 3 轮 P1-2）。
- 硬链接失败时用 `exists()` + `os.replace` 回退：两步之间可被并发写入，旧记忆覆盖新记忆（复审第 3 轮 P2-3）。
- 硬链接失败时用 `O_EXCL` 创建再在失败时 `unlink(target)`：并发提取可能已替换目标，清理会删掉新文件（复审第 4 轮 P2-3）。
- 删除时递归移除整个用户目录：bump 到 `gen-N+1` 后并发进程已能写新代，递归删除会误删新代（复审第 4 轮 P1-2）。
- 记忆清理失败仍返回删团成功：entity/binding 已删，重试只能 NOT_FOUND（复审第 4 轮 P1-1）。
- 先删会话目录、再获取记忆锁：清理失败时对话历史已被删除且不可恢复（复审第 5 轮 P1）。
- 允许 `params.user_id` 成为共享记忆归属：请求体可指定任意用户 ID，因此会话创建和更新不从请求体落盘归属，删团也不读取该字段。
- 用户目录用 8 位十六进制短摘要：两个长前缀相同的 ID 可构造碰撞，改用完整 SHA-256（复审第 4 轮 P2-4）。
- 仅依赖原子 `os.replace`：文件不会损坏，但并发读-改-写仍会丢更新。
- 批量合并同团所有旧 session 目录：历史 `user_id` 为空，无法归属，存在跨账号泄漏风险。

## 回归证据与适用范围

2026-12-07 在 Linux 上通过 320 项定向测试，覆盖同团跨租户和账号读取、无身份请求、保留其他会话时的删团行为、并发提取及代际保护，以及 ACP 和 KV 缓存入口。

删团并发和旧会话归属修复后，Linux 扩展回归通过 491 项。另复跑 3 项新回归，验证旧会话通过聊天入口补齐归属、旧写入不会清除已补齐的归属，以及删团快照生成后到达的绑定请求返回冲突。

以下是移除租户和用户维度前的历史测试结果。

新增 `tests/unit_tests/agentserver/test_team_memory_scope.py`（34 个用例）与 `tests/unit_tests/server/test_request_user_id.py`（4 个用例）覆盖：

- 同逻辑团不同 session → 同一 `spec.memory.team_memory_dir`；
- 不同逻辑团 / 不同用户 / 不同租户 → 目录不同；
- `temporary`、`shared_memory=false`、无身份 → 不设置覆盖；
- `spec.team_name` 仍为 session 作用域；
- 不可信 user_id 不越界；
- 首次使用从当前 session 旧目录 seed，且不覆盖已有共享文件；seed 不获取提取锁；
- 不同清洗结果的团名（`team a` / `team_a` / 中文名）不共享目录；
- 用户 token 始终带原始 id 的完整 SHA-256，`a/b` 与 `a_b_<digest>`、长前缀相同 id 均不碰撞；
- 删除后晚到的提取被代际校验跳过，不会重建 `TEAM_MEMORY.md`；重建团读取新代际；删除 tenant_a 不推进 tenant_b 的代际；
- 删除只移除 <= 被锁代际的目录，并发写入的新代内容保留；
- 记忆清理失败时 `team.delete` 返回 `DELETE_FAILED`，且在有会话路径中**不**停止运行时、不删会话目录；entity/binding 保留可重试；
- 请求体中的 `params.user_id` 不会成为新建会话的归属，也不会让删团清理对应的共享记忆；
- 已持久化的 `user_id` 在无请求身份的元数据更新中保留；
- 硬链接失败时跳过 seed，不会 unlink 并发写入的新文件；
- `team.delete` 只清理调用者的 tenant/user 命名空间，其他账号保留；`delete_team_directory` 不触碰共享记忆；
- `session.reset` / `runtime.dissolve` 保留共享记忆；
- 同目录提取串行、不同目录可并发、安装后的 core 提取函数确实串行。

命令与结果（本地 `/home/cy/workspace/playground/debug/jiuwenswarm-dev-stable`，使用 `jiuwenswarm-a2ui-10659/.venv`，`openjiuwen 0.1.16`）：

```text
PYTHONPATH=$PWD python -m pytest tests/unit_tests/agentserver/test_team_memory_scope.py \
  tests/unit_tests/server/test_request_user_id.py -q -o addopts="--asyncio-mode=auto"
# 38 passed

PYTHONPATH=$PWD python -m pytest \
  tests/unit_tests/agentserver/test_team_manager_registry.py \
  tests/unit_tests/test_lookup_bound_team_identity_reconcile.py \
  tests/unit_tests/test_team_session_reset_handler.py \
  tests/unit_tests/test_team_runtime_dissolve_handler.py \
  tests/unit_tests/agentserver/test_session_swarmflow_config.py \
  tests/unit_tests/agentserver/test_team_entity_store.py \
  tests/unit_tests/agentserver/test_team_binding_store.py \
  -q -o addopts="--asyncio-mode=auto"
# 169 passed

PYTHONPATH=$PWD python -m pytest \
  tests/unit_tests/agentserver/test_agentserver_acp.py -k team_delete \
  tests/unit_tests/test_kv_cache_root_session_product_entries.py -k team_delete \
  tests/unit_tests/test_team_session_reset.py \
  -q -o addopts="--asyncio-mode=auto"
# 9 passed
```

入口回归验证生命周期锁释放后建团取得共享目录，事件循环在等待期间仍能运行。删团期间等待超时的会话沿用会话级记忆，同团其他归属仍可加载。运行时清理失败时，响应会报告已清理的记忆。

GitCode !11650 审阅修复在 Linux 上通过 414 项相关测试，覆盖共享记忆、请求身份、会话元数据、AgentServer ACP、TeamManager、团队绑定与实体、会话创建、重置和解散；Windows 真机未验证。

GitCode !11650 后续审阅修复在同一 Linux 环境通过 422 项相关测试，新增无身份删团、首次加载与删团竞争、代际状态损坏及取消删除时的文件锁验证。

同租户删团隔离的审阅修复在 Linux 上通过 454 项相关测试。新增实际会话目录和绑定记录的回归，涵盖同团多账号、无归属会话、共享运行时冲突及共享团队记录保留。

后续删团回归覆盖两种没有可删会话的场景：旧会话缺少 `user_id`，以及绑定在当前会话根目录下无法核实。旧代码在两种情况下均返回删除成功并清理记忆。修复后均返回 `CONFLICT`，记忆文件和代际保持原状。Linux 上共通过 520 项相关测试。

全量 `tests/unit_tests/agentserver`（两次）分别出现 2 / 4 个失败，失败集合不一致；单独运行这些失败用例均通过（例如 `test_w3_callback_fail_closed.py::test_active_skill_overlay_deny_stops_native_tool`、`test_subagent_ttse_consult.py::test_scripted_model_controls_consult_invocation`）。这些用例属于 skill 权限 / subagent 域，与本变更无调用关系，判断为仓库既有的用例顺序/全局状态抖动；未在干净基线复跑全量，交付说明保留该限制。

未做真实 OfficeClaw 端到端“新开 thread 读取旧 TEAM_MEMORY.md”验证；逻辑由上述单测覆盖，端到端需在完整 relay + sidecar 环境复验。

## 防错模式与资料同步

**可复用模式**：凡“运行时身份必须 session 级、但某个产物必须逻辑级”的需求，优先找底层是否已有显式的产品级覆盖字段（本例 `team_memory_dir`），在宿主层解耦，不要为了产物去改运行时身份。

**用户身份必须显式落盘**：不要假设 session metadata 已经保存了 wire 身份；OfficeClaw 的 `session.create` 只带 `metadata.user_id`，宿主必须主动持久化或在使用点显式传递。

已同步：本 bugfix 记录、`team_memory_scope.py` 模块 docstring、相关函数注释。未新增 spec（team 域尚未立约，且本次未改变 relay wire contract）。

## 遗留与后续

- `team_memory_dir` 为 `Field(exclude=True)`，不随分布式 spawn payload 序列化；本次目标为 `spawn_mode=inprocess`。若未来需要分布式 persistent 团共享记忆，需要 core 侧支持。
- 历史其他 thread 的记忆不自动合并；仅当前 session 首次使用时 seed。可后续提供显式迁移工具。
- 共享记忆位于独立目录。解散或重置会话，以及只移除部分会话的 `team.delete`，均保留该团队的共享记忆。完整删团会清理逻辑团的共享代际。
- 删除顺序为：锁定逻辑团 → 记忆清理 → 停止运行时 → 删除会话目录 → 删 entity/binding → 解锁。若后续步骤失败，接口返回 `DELETE_FAILED`；记忆已成功清理时，响应同时带 `team_memory_deleted: true`。
- 删除会先推进代际再删目录；若删目录失败，接口返回 `DELETE_FAILED` 并保留 entity/binding，可重试；旧代记忆对读路径不可见（相当于已失效），残余文件由后续重试/GC 处理。
- 成员个人记忆仍为 session 级（非本次目标）。
