# 沙箱模式下 Windows PATH 硬化污染 Linux 沙箱 PATH

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-11-30 |
| 严重程度 | 高（沙箱内裸命令名全部失效，`python`/`ls`/`run-parts` 等 `command not found`，agent 反复撞墙） |
| 范围 | `agents/harness/flash/tools/flash_bash_tool.py` |
| 测试基线 | `test_flash_bash_history.py` 16 passed（含新增 2 例沙箱/本地硬化分流；该 2 例为控制 MR 体量随本 MR 精简移出，行为语义记录于本文档） |
| 关联 spec | 无（工具实现细节，不在 S_05/S_09 覆盖面；无需修订） |

## 现象

远端工作区模式（Windows 宿主 + WSL/远程 Linux jiuwenbox）下，沙箱内 bash 的 `PATH`
被宿主机 Windows 路径污染：

```
[BashEnv] merged 3 trusted + 0 workspace tool dirs into subprocess PATH:
trusted=['D:\jiuwenswarm\...\.venv\Scripts',
         'C:\...\OfficeAce\tools\python',
         'C:\...\office-claw-skills\common_binary\windows']
```

后果（会话 `web_1a22a4eba79` 实测）：沙箱内 `python`/`python3`/`ls`/`head`/`run-parts`
全部 `command not found`（Exit 127），连带 `/etc/profile: line 21: run-parts: command not found`
等登录 shell 噪音；但用绝对路径 `/usr/bin/python3` 可正常执行——二进制都在，只是 PATH
解析不到 `/usr/bin`、`/bin`。

## 根因

`FlashBashTool._hardened_inputs`（`flash_bash_tool.py:99`）在每次 bash 调用前对
`inputs` 注入 `environment`，逻辑是：

1. `_build_filesystem_rail()`（`interface_deep.py:7113`）在 **agent（deep）模式也**构造
   `FlashBashSysOperationRail`，把 stock `BashTool` 换成 `FlashBashTool`
   （`flash_bash_tool.py:238-242`）；
2. `FlashBashTool.invoke` → `self._hardened_inputs(inputs)` → `_build_subprocess_env(None)`
   （`command_tools.py:756`）；
3. `_build_subprocess_env` 只看 `os.name == "nt"`（宿主是 Windows），于是
   `_prepend_windows_tool_paths` 把 Windows 工具目录塞进 PATH（`command_tools.py:763-765`）；
4. 该 `environment` 经 `BashTool.execute_cmd(environment=...)` → jiuwenbox provider →
   HTTP `/exec` 透传到沙箱，污染沙箱 bash 的 PATH。

缺陷点：`_hardened_inputs` 只判了**宿主 OS**（`os.name != "nt"`），没有判**执行后端**
（`self._operation.mode`）。远端沙箱模式下宿主是 Windows、执行载体是 Linux，于是
Windows PATH 硬化被错误地应用到了 Linux 沙箱。同文件 `_history_recording_enabled`
（`flash_bash_tool.py:58`）已经用了 `self._operation.mode == OperationMode.SANDBOX` 做
沙箱判定，`_hardened_inputs` 漏了同样的判断。

## 决策

`_hardened_inputs` 由 `@staticmethod` 改为实例方法，在 Windows PATH 硬化前增加沙箱短路：

```python
if getattr(self._operation, "mode", None) == OperationMode.SANDBOX:
    return inputs
```

本地（LOCAL）模式维持原硬化行为不变。修复后：
- 沙箱模式：不注入 `environment`，沙箱 bash 用 jiuwenbox 自身继承的 Linux PATH；
- 本地 Windows 模式：维持 PATH 硬化 + not-found 提示。

## 拒绝的方案

- **在 `command_tools._build_subprocess_env` 里判沙箱**：该函数是本地 `mcp_exec_command`
  的通用 subprocess env 构造器，不持有 `operation.mode` 上下文；把沙箱判定下沉到这里
  会引入 harness common 对 sys_operation mode 的依赖，且 mcp_exec_command 本就走本地
  Popen、不会进沙箱。判定应放在最靠近调用点的 `FlashBashTool`。
- **按 `os.name` 再叠一层 Linux 探测**：不可靠——宿主机 Windows 但载体 Linux 时
  `os.name` 仍是 `nt`，无法用宿主平台区分执行后端。

## 验证

- `test_hardened_inputs_skipped_in_sandbox_mode`：SANDBOX 模式不调 `_build_subprocess_env`、
  `inputs` 原样返回。
- `test_hardened_inputs_still_injects_in_local_mode`：LOCAL 模式仍注入 `environment`。
- `test_flash_bash_history.py` 全量 16 passed（含既有双账本删除探测回归）；其中 2 例新增
  沙箱/本地硬化分流用例为控制 MR 体量随本 MR 精简移出，行为语义记录于本文档。

## 已知遗留

- 该修复只覆盖 `FlashBashTool`（deep + flash 的 bash 工具）。`mcp_exec_command` 走本地
  Popen，不经过沙箱 exec，无此问题；`powershell` 工具在沙箱下本就被 `jiuwenbox.py`
  硬编码 `/bin/bash -lc`（见 `B_02_remote-sandbox-prompt-identity.md` 关联的 shell_type
  丢弃问题，属于另一条链），不在本次范围。
