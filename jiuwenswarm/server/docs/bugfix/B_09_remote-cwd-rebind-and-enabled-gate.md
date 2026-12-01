# 远端工作区：轮任务重绑丢失 remote 标记 + enabled=false 仍进远端模式（MR !11367 评审 #205588030/#205588087）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-01 |
| 严重程度 | 高（#205588030 Must Fix：远端拒绝守卫在工具执行上下文失效，Linux 宿主可静默写穿；#205588087 Should Fix：enabled=false 时本地工具拿沙箱路径执行，首轮即失败） |
| 范围 | `server/runtime/agent_adapter/interface_deep.py`、`server/runtime/agent_adapter/interface_code.py`、`agents/harness/common/rails/stream_event_rail.py`、`agents/harness/common/rails/runtime_prompt_rail.py`、连带 specs（[[S_04]] N22(e)/N24、harness [[S_20]] N5、context [[S_07]] N6）、本文档 |
| 测试基线 | `test_sandbox_remote_workspace.py` 10 passed（新增 4：disabled 门控 / 运行时开关 / 两条 rail 重绑透传）；`test_projectless_agent_workspace.py` 19 passed（2 处断言随 remote 键同步）；连同 `test_sandbox_workspace_rebind.py`、`test_command_workdir_boundary.py`、`test_deep_adapter_sys_operation_release.py` 合计 64 passed；rail 域 664 passed（rebind / workdir 两文件后为控制 MR 体量随本 MR 移出，处置见 B_08 / F_04 12.4） |
| 关联 spec | `S_04_sandbox-lifecycle.md` N22(e)/N24（判定含 enabled + 重绑透传）、`agents/harness/docs/specs/S_20` N5（remote 随路径存取）、`server/runtime/context/docs/specs/S_07` N6（判定口径） |

## 现象

两条 MR !11367 评审意见（renquanjia，2026-12-01 09:34）：

1. **#205588030（Must Fix）**：`_seed_runtime_cwd()` 在请求任务里
   `init_cwd(remote_ws, ..., remote=True)` 打了标记，但
   `set_runtime_cwd_paths()` 只保存 cwd/workspace（远端 `/workspace`），`project_root`
   仍取宿主路径；`StreamEventRail.before_invoke` / `RuntimePromptRail._bind_execution_paths`
   在交互轮任务里用这份路径 `init_cwd(...)`（不带 remote）**替换** CwdState——请求任务的
   init_cwd 不随 ContextVar 传播，工具恰在被替换后的任务里执行。结果：工具执行上下文
   `get_cwd_remote()` 恒 False，`mcp_exec_command` 的远端拒绝分支永不触发（cwd 是沙箱
   路径、`get_project_root()` 却是宿主路径——Linux 宿主若恰有同名目录即静默写穿宿主
   文件系统，Windows 解析成不存在的 `C:\workspace`）。
2. **#205588087（Should Fix）**：`_remote_sandbox_workspace()` 只读
   `launcher_type`/`sandbox_workspace`，不校验 `sandbox.enabled`。配置插件载体 +
   `sandbox_workspace` 后再 `/sandbox disable`：`_resolve_sys_operation` 因
   `runtime.get("enabled")` 为假走**本地** sysop（并打"配了插件载体却走本地"告警），但
   本方法仍返回远端路径 → agent cwd/身份/remote 打标照切远端 → 本地 sysop 拿 `/workspace`
   执行，与"enabled=false 时本地执行"的既定语义冲突。

## 根因

1. **重绑通道的存储结构只含路径三元组**。`CwdState.remote` 是请求任务里打的运行期标记，
   两条重绑通道（StreamEventRail / RuntimePromptRail）的 per-request 存储没有它的位置，
   轮任务重建 CwdState 时标记天然丢失；同时远端模式下 stream rail 的 `project_root`
   回落宿主 `project_dir`，与 remote cwd 撕裂。code 适配器是同构调用点（`_seed_runtime_cwd`
   继承自 deep，远端短路同样生效），两处 rail 调用同样只存宿主路径。
2. **判定口径不对称**。`use_sandbox_sysop`（组卡）含 `runtime.get("enabled")`，
   `_remote_sandbox_workspace`（cwd/身份切远端）不含——同一份配置在两条链路上得出
   "本地 sysop + 远端 cwd"的混合态。

## 决策

1. **remote 随路径持久化并在两条重绑通道透传**：`set_runtime_cwd_paths` /
   `set_execution_paths` 增加 `remote: bool = False`；`_rebind_runtime_cwd(replace=True)` 与
   `_bind_execution_paths` 在远端模式 `init_cwd(..., remote=True)`，远端模式下两条通道的
   `project_root` 一并为 `remote_ws`（不回落宿主 project_dir）。mutate 分支
   （`replace=False`）不碰 remote——replace 装入的 CwdState 已带标记，mutate 只改路径。
   deep 与 code 适配器同步修（同构调用点）。
2. **`_remote_sandbox_workspace` 补 enabled 门控**：返回前判
   `get_sandbox_runtime().get("enabled")`（与 `use_sandbox_sysop` 同口径），关闭时返回
   None 维持宿主语义。**enabled 是运行时可切换开关，不进实例缓存**——静态 launcher 参数
   照旧缓存（本方法一次请求被调用多次），开关状态每次判定。

## 拒绝的方案

- **无条件 `init_cwd(..., remote=remote)`（含本地模式）**：remote kwarg 来自 agent-core
  配套 MR，本地模式也无条件传会让尚未更新 uv.lock 的 CI（旧 SDK 无此参数）上全部重绑
  用例 TypeError——与 `_seed_runtime_cwd` 的"仅远端传参"口径保持一致。
- **把 enabled 结果写进实例缓存**：`/sandbox enable|disable` 是运行时开关，缓存会把一次
  disable 钉死到实例重建为止（或反过来 disable 后 re-enable 不生效）。
- **只修 deep、不动 code 适配器**：code 继承 `_seed_runtime_cwd` 的远端短路，重绑通道
  同样会把宿主路径盖回去——同构调用点必须逐个确认（仓内检视规约）。
- **兼容 shim 吞掉 remote kwarg**：会让签名漂移再次静默（同 B_08 的教训）。

## 验证

- `test_stream_rail_rebind_preserves_remote_flag`：远端路径 set + replace 重绑 → fake
  init_cwd 收到 `remote=True`；本地模式不回归（remote=False 且不传参路径照常）。
- `test_prompt_rail_execution_paths_bind_preserves_remote`：RuntimePromptRail 同口径。
- `test_remote_workspace_none_when_sandbox_disabled` / `..._follows_runtime_enable_toggle`：
  enabled=false → None；同一实例 disable → enable 翻转即时生效（不进缓存）。
- 回归面：rail 域 664 passed + 远端/重绑相关 64 passed（见元信息测试基线）。

## 已知遗留

- 远端模式的端到端行为（真实 init_cwd 打标 → 工具拒绝）依赖 agent-core 配套
  MR openJiuwen/agent-core!4067 合入后更新 uv.lock（同 B_08 已知遗留，非本修复
  引入；相关边界用例文件为控制 MR 体量随本 MR 精简移出，见 B_08 处置更新）。
- skill_turbo executor 的 `set_runtime_cwd_paths` 调用（effective_project_dir 兜底）是
  宿主路径语义，remote 缺省 False，无需改动。
