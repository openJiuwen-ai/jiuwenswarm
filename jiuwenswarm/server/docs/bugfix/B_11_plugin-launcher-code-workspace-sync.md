# 插件载体下 code 适配器漏接 _sync_sandbox_workspace 同构调用点（projectless 会话共享沙箱 / 旧 key 泄漏）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-01 |
| 严重程度 | 中（AI 检视 Should Fix #205832477：仅 code 模式 + 插件载体触发；isolation_scope=session 与远端工作区主形态不受影响） |
| 范围 | `server/runtime/agent_adapter/interface_code.py`、本文档 |
| 测试基线 | `test_sandbox_workspace_sync_code.py` 2 passed；连同 code 侧既有回归全绿 |
| 关联 spec | `S_04_sandbox-lifecycle.md` N20（本缺陷即 N20 落实在 code 侧同构调用点的遗漏） |
| 检视来源 | atomgit-bot AI 检视（MR !11367，#205832477，2026-12-01 18:03） |

## 现象

deep 侧 `_apply_runtime_config_stages` 每轮调用 `_sync_sandbox_workspace(host_workspace_root)`（本 PR 新增），code 侧同构函数 `_update_runtime_config_with_path_context` 只更新 `_sandbox_active_workspace_root` 标记 + `apply_sandbox_runtime_patch`（后者对插件载体直接跳过）。插件载体 + code 模式：① projectless 会话的 isolation key 停在组卡回退值（agent 根 hash），不随 chat-N 工作区重新分槽——共享同一沙箱（F_04 §2.2 目标行为不成立）；② 会话中途工作区变化时旧 key 沙箱不释放（泄漏至 idle TTL）；③ 本地数据形态下工具 cwd 落在组卡时 policy 之外，被 provider 判越界。

## 根因

B_09 落实"同构调用点逐个确认"时只修了 code 侧两条重绑通道（remote 透传），漏掉同一函数内紧邻的 workspace 同步调用点——deep 侧该调用也是本 PR 引入的，两侧理应同构。

## 决策

code 侧在 `_seed_runtime_cwd` 后以 deep 同款 try/except 包装接入 `await self._sync_sandbox_workspace(project_workspace)`：pre_deploy / local / 工作区未变化时方法内部幂等跳过，不影响既有路径；插件载体下与 deep 完全同语义（重建 sysop → 重绑 rails → 按解析后旧 key 释放）。

## 拒绝的方案

- **只依赖 `apply_sandbox_runtime_patch`**：它对插件路径显式跳过（policy 不支持热更），正是漏点的成因。
- **在 deep 基类里统一调用**：runtime config 的两套实现（deep stages / code path context）各自组装路径，插入点不同，基类没有公共挂点。

## 验证

- `test_sync_called_with_resolved_workspace`：code 路径以解析后的 `project_workspace` 调用 `_sync_sandbox_workspace`。
- `test_sync_failure_does_not_break_runtime_config`：同步抛错只记 warning，不阻断 runtime config。

## 已知遗留

- 无（isolation_scope=session 与远端工作区形态按 #205832477 自述本就不依赖此重建）。
