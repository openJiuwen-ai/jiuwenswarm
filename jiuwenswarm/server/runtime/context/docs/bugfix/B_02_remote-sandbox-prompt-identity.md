# 远端工作区模式（模型 B）下 system prompt 环境身份未随沙箱切换

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-11-30 |
| 严重程度 | 中（功能可用，但模型被误导：误探本地 Windows 路径、误选 PowerShell，多轮撞墙） |
| 范围 | `server/runtime/agent_adapter/interface_deep.py`、`agents/harness/common/prompt/prompt_builder.py`、`agents/harness/common/rails/runtime_prompt_rail.py` |
| 测试基线 | `test_remote_sandbox_prompt_identity.py`（5 passed，含第二轮目录上下文标注 2 例；为控制 MR 体量随本 MR 精简移出）+ `test_shell_environment.py`（11 passed）+ `test_runtime_prompt_rail_event_loop_stall.py`（1 passed）+ `test_sandbox_remote_workspace.py` |
| 关联 spec | S_07_system-prompt-layering.md（contract 有变） |

## 现象

远端工作区模式（插件 `launcher_type` + `sandbox_workspace`，如 `/workspace`）激活时，agent 的
cwd/workspace 与工具 sysop 已切到沙箱（`_seed_runtime_cwd` 种 `/workspace`、`OperationMode.SANDBOX`），
但注入给模型的 system prompt 仍按**宿主机**描述环境：

- `platform` 字段仍是 `Windows AMD64`（宿主），而非 `Linux`；
- 静态 identity 段与 RuntimePromptRail 的「运行环境」段仍写 "当前运行平台：win32" + "PowerShell 可用"；
- RuntimePromptRail 的「运行时目录上下文」里 cwd 被回退成本地 `C:\...\agent_default\agent\jiuwenclaw_workspace`。

后果（本实例实测，会话 `web_1a22a0e5d64`）：模型既 `list_files("/workspace")` 又
`list_files("C:\...\jiuwenclaw_workspace")`（后者 404 "Directory not found"），并倾向选择
`powershell`（实际落到 Linux bash 报 `syntax error`）。

## 根因

模型 B（F_01_sandbox-backend-plugin）落地时，只把「真实执行侧」切换到了沙箱：

- `interface_deep._remote_sandbox_workspace()` 正确算出 `/workspace`；
- `_seed_runtime_cwd` 把 `/workspace` 种给了工具 cwd（跳过宿主 `os.path.isdir`，见 [[S_04]] N22）。

但「prompt 描述侧」三处仍各自从宿主取身份，且没有收到远端信号：

1. `interface_deep.py` 的 `platform` 字段 = `f"{platform.system()} {platform.machine()}"`（宿主）。
2. `prompt_builder._identity_prompt` 用 `os_type = sys.platform` → `build_shell_environment_prompt`
   走 Windows 分支（"PowerShell 可用，优先 powershell/cmd"）。
3. `RuntimePromptRail.before_model_call`：
   - 「运行环境」段 `os_type = sys.platform`；
   - 「目录上下文」里 `runtime_cwd = self._existing_dir(self._cwd) or ...`——`_existing_dir` 对远端
     `/workspace` 做**宿主机** `os.path.isdir` 校验必然失败，于是回退到本地 `agent_workspace_dir`
     （`C:\...\jiuwenclaw_workspace`）。这是模型去探本地路径的直接诱因。

## 决策

引入显式的「远端沙箱工作区」信号，从 adapter（唯一知道 `_remote_sandbox_workspace()` 的层）
向下传到 prompt 构建层，遵守依赖方向（server → harness 经参数，harness 不反向读 server）：

- `prompt_builder.build_agent_identity_prompt(language, os_type=None)` / `_identity_prompt(language, os_type=None)`：
  `os_type` 非空时覆盖 `sys.platform`；adapter 远端时传 `"linux"`。
- `RuntimePromptRail` 新增 `set_remote_workspace(remote_workspace)`；`before_model_call` 里：
  - `_remote_workspace` 非空 → `os_type="linux"`、`shell_name="bash"`、`os_version="Linux (remote sandbox)"`；
  - 「目录上下文」的 `runtime_cwd` 直接用远端路径（跳过宿主 `os.path.isdir`），
    而 `agent_workspace_dir`（skills/memory/todo 内部数据目录）**保持本地**——它们本就是本地状态。
- `interface_deep`：`platform` 字段远端时写 `"Linux"`；新增 `_remote_sandbox_os_type()`；
  `build_agent_identity_prompt` 调用点传 `os_type=self._remote_sandbox_os_type()`；
  `_update_runtime_config` 里 `set_remote_workspace(remote_ws)`。

判定口径（与需求确认一致）：`_remote_sandbox_workspace()` 非空（即 `launcher_type` 为插件 + 配置
`sandbox_workspace`）。本地 / 无沙箱 / `pre_deploy` 一律维持宿主语义，行为不变。

> 2026-12-01 修订（B_09）：上述口径补 `sandbox.enabled` 门控（与 `use_sandbox_sysop` 同口径）——
> `enabled=false` 时同样维持宿主语义、不出现远端标注；判定细节见 server 模块
> `S_04_sandbox-lifecycle.md` N22 与 `server/docs/bugfix/B_09_remote-cwd-rebind-and-enabled-gate.md`。

## 拒绝的方案

- **ContextVar / 模块级全局态传信号**：隐藏全局状态、难测、跨 session 易串。
- **`shell_environment` 反向读 sandbox config**：harness → server 反向依赖，破坏分层铁律。
- **`path_map: "wsl"` / `workspace_only: true`**：模型 A 遗留，F_01 已明确移除（`F_01_sandbox-backend-plugin.md`）。

## 验证

- 远端模式激活时，system prompt 不再出现 "PowerShell 可用"、"win32"、"Windows 命令差异" 的
  宿主误导；platform 字段为 `Linux`；目录上下文 cwd = `/workspace`。
- 本地 / `pre_deploy` 模式 prompt 与改动前逐字一致（不回归）。
- 回归点见 S_07 修改检查单。

## 已知遗留

- 「内部数据目录（skills/memory/todo）在远端模式下如何供沙箱内 agent 读取」仍是
  F_01「待业务对齐」第 4 项，本缺陷只保证 cwd/环境身份正确，不改变状态目录的本地归属。
- `interface_code`（code 模式）走 `build_code_system_prompt`，不在本次范围；如 code 模式也要
  支持远端沙箱，需单独评估。

## 后续修复：目录上下文的宿主路径标注（2026-11-30 第二轮）

首轮修复只切了 cwd / platform / shell 三处，目录上下文段仍把**宿主绝对路径**成批喂给
模型：`_format_agent_data_paths` 无条件注入 agent workspace / skills / memory / todo /
config 五条宿主路径，`project_dir` 展示宿主绑定路径，`trusted_dirs` 以"其他可访问目录"
名义展示宿主路径。模型把这些路径拿去沙箱里 `list_files` / `read_file` → 404——这是
"路径映射失败"的直接诱因，且在 Linux+Linux 部署下同样存在（宿主文件系统与沙箱隔离，
只是 POSIX 形态不像 `C:\` vs `/workspace` 那样刺眼）。

处置（对齐 F_01「待业务对齐」第 4 项的最小改方案：**标注，不改状态归属**）：

1. **agent 内部数据目录**：路径照常展示（todo/memory/skill 状态确实留在本地），但追加
   明确标注"位于宿主机、不在当前沙箱文件系统内，文件工具无法访问，请通过 todo / 记忆 /
   技能工具访问内部数据"（中英双语，`_format_agent_data_paths(remote_sandbox=True)`）；
2. **project_dir**：远端模式切为 `remote_workspace`（用户项目数据在沙箱内，宿主绑定路径
   在沙箱里不可见，展示只会诱导探测）；`workspace_boundary` 随之一致；
3. **trusted_dirs**：宿主概念（bind_request 的宿主目录），远端模式不再作为"其他可访问
   目录"注入。

**拒绝的方案**：把内部数据目录也改成 `/workspace`——错误，状态确实在本地，改路径等于
教模型用错误的地址访问正确的数据；落地 F_01 第 4 项（本地状态经远端接口暴露）才是根治，
但工程量大，属独立特性。

**验证**：`test_remote_sandbox_prompt_identity.py` 曾补
`test_runtime_prompt_rail_remote_directory_context_annotations`（project 段切远端、
宿主路径不出现、标注存在、trusted_dirs 不注入）与本地态回归
（`test_runtime_prompt_rail_local_directory_context_no_remote_annotation`）；该文件为
控制 MR 体量随本 MR 精简移出，复现口径以本文档与 S_07 N6 为准。
