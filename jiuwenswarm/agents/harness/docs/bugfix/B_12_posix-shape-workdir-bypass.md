# Linux/macOS 宿主上 mcp_exec_command 的 workdir 边界检查被 POSIX 形状判定整体绕过

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-11-30 |
| 严重程度 | 高（Linux/macOS 宿主本地模式下 workdir 边界检查完全失效，属安全边界回归） |
| 范围 | `agents/harness/common/tools/command_tools.py` |
| 测试基线 | 边界行为曾在 `test_command_workdir_boundary.py` 8 例验证通过（先红后绿）；为控制 MR 体量该文件随本 MR 精简移出，行为语义记录于本文档 |
| 关联 spec | 无（`mcp_exec_command` 的 workdir 边界不在已归档 spec 覆盖面；姊妹修复见 B_11） |
| 关联 bugfix | B_11_sandbox-path-pollution.md（同一批"远端 POSIX 路径"引入，判定口径不一致的另一半） |

## 现象

远端工作区特性引入 `_is_posix_absolute_path`（只看路径形状：`/` 开头且非 `//`）后，
`_resolve_command_workdir` 出现字符串分支。在 Linux/macOS 宿主上，**本地**路径全部
以 `/` 开头 → `_context_cwd()` 恒返回 str → 字符串分支接管全部解析 →
"workdir is outside project workspace" 边界检查（`_is_relative_to(candidate, allowed_roots)`）
**不可达**：

- 绝对路径 `/etc`、`/root`、`/usr/local/bin` 原样放行；
- 相对路径仅做字符串拼接（`f"{cwd}/{workdir}"`），`../../../etc` 逃逸不折叠不校验。

实测（模拟 Linux 宿主，行为与宿主无关——纯形状分支）：

```
cwd = '/home/user/project'
RESULT: workdir /etc ACCEPTED -> '/etc' (boundary check skipped)
RESULT: workdir ../../../etc ACCEPTED -> '/home/user/project/../../../etc'
```

Windows 宿主不受影响（本地路径非 `/` 开头，字符串分支只在远端沙箱场景激活）；但
Linux 服务器是产品主部署形态，全量受影响。`mcp_exec_command` 是注册在权限系统
（`permissions.tools` ask 名单）、配额 rail、任务 rail 的工具，边界失效意味着模型
可用 `workdir="/"` 在项目外执行命令。

## 根因

为"Windows 宿主 + 远端 Linux 沙箱"场景引入的路径形状判定，没有感知宿主 OS。
B_11（flash_bash_tool）同一周修的姊妹问题用的是 `self._operation.mode == OperationMode.SANDBOX`
（执行后端感知）——两处判定口径不一致本身就是信号：路径形状不是"这是远端路径"的
可靠证据，Linux 宿主上本地路径与远端路径同形。

配套外溢（同根因，agent-core 仓同批修复）：

- `openjiuwen/core/sys_operation/cwd.py::_resolve`：Linux 宿主上跳过 `Path.resolve()`
  规范化（`..` / `.` / 尾斜杠不再折叠），cwd 状态可持有非规范路径，破坏
  `_same_path` / `is_relative_to` 比较语义；
- `openjiuwen/harness/tools/shell/bash/_tool.py`：Linux 宿主本地模式下
  "workdir does not exist" 前置校验被跳过（不存在的目录静默放行给 shell）。

## 决策

判定加宿主感知：`_is_posix_absolute_path` 前置 `os.name == "nt"`（抽成
`_host_is_windows()` 便于单测替换）——"远端 POSIX 路径"只在 Windows 宿主上成立
（Windows 的 `Path` 会把 `/workspace` 解析成 `<盘符>:\workspace`，才需要短路）。

Linux 宿主 + 远端沙箱场景不受影响：cwd 与 project_root 均为远端 POSIX 路径，
`Path` 解析不改变其值，边界检查（相对 project_root）照常成立。

## 拒绝的方案

- **继续用路径形状判定**：Linux 宿主上本地/远端路径同形，形状不是判据。
- **按 `OperationMode.SANDBOX` 判定（对齐 B_11）**：`mcp_exec_command` 是普通函数、
  不持有 operation 引用；且 `_context_cwd` 无 op 上下文。宿主判定已是该层的最小充分条件。
- **测试里直接篡改 `os.name`**：会破坏 pathlib 在 Windows 测试宿主上的 `resolve`
  行为（`Path.resolve` 读 `os.name` 分派），故抽 `_host_is_windows()` 供替换。

## 验证

POSIX 宿主（`_host_is_windows=False`）：`/etc` 等绝对路径与 `../../../etc` 逃逸均
`ValueError: workdir is outside project workspace`；项目内相对路径照常解析。Windows
宿主 + 远端 cwd：POSIX 绝对路径原样透传、相对路径拼接到远端 cwd（远端语义不回归）。
修复前前 4 例失败（先红后绿）；用例文件为控制 MR 体量随本 MR 精简移出，复现口径
以本文档为准。

## 已知遗留

- `_build_subprocess_env` 的 trusted 目录发现依赖本机 venv（`test_empty_output_guard.py
  ::test_prepend_is_noop_without_tool_dirs` 在本机基线即失败，与本修复无关）。
