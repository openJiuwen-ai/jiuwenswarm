---
id: B_20261230_1058_git-bash-discovery
title: Windows 上提示词与命令执行找到的 Git Bash 不一致
type: B
author: chenran (L)
author_email: chenran0522@gmail.com
modules: [agent-harness]
files:
  - jiuwenswarm/agents/harness/common/tools/command_tools.py
  - jiuwenswarm/agents/harness/common/prompt/shell_environment.py
  - tests/unit_tests/agents/test_git_bash_discovery.py
designs: []
design_note: "普通缺陷修复，依据 GitHub #16585 / GitCode #8756，无独立设计。"
---

# Windows 上提示词与命令执行找到的 Git Bash 不一致

## 现象与影响

提示词（`shell_environment.py`）和 `mcp_exec_command`（`command_tools.py`）各自查找 Git Bash，结果可能不同：

- 只有 `usr/bin/bash.exe` 时，提示词说可用，执行端却找不到。
- 用户级安装在 `LocalAppData\Programs\Git`，提示词查的是 `LocalAppData\Git`。
- PATH 中是 `mingw64/bin/git.exe` 或安装目录不叫 `Git` 时，两端推断安装目录的方式不同。
- 执行端启动的 `bin/bash.exe` 只是 launcher，超时结束它后真正的 shell 仍继续执行。

## 关联设计与当前契约

查找规则由 agent-core 的 `openjiuwen/core/sys_operation/shell_discovery.py` 统一维护，
背景见 agent-core 的 `B_20261229_1540_git-bash-discovery`。本仓只调用，不再保留副本。

## 根因与修复决策

同一规则有多份实现并各自演化。两端改为导入 agent-core 的公共函数（agent-core `2923f35ee` 起提供，当前固定版本已包含）。

公共函数返回真实的 `usr/bin/bash.exe`。绕过 launcher 会丢失 `MSYSTEM`，bash 内可能找不到 `git`，
所以前台和后台启动 bash 时都合并 `git_bash_environment()`。
JiuwenMate 通过 agent-core 的 `ShellOperation` 执行，已自带该处理。

## 回归证据与适用范围

Windows 11 / Python 3.12 / 本机 Git for Windows，基于 develop `98838da23`：

- 新增 7 个用例全部通过：两端结果一致；PATH 中没有 git 时，前台和后台 bash 都能执行 `git`；超时后真正的 shell 不再继续执行。
- 反向验证：去掉 `git_bash_environment()` 后，前台和后台用例失败；换回 `bin/bash.exe` 后，超时用例失败。
- 相关用例 1519 个通过、3 个失败（均在 `agentserver/permissions`），未改动的 develop 放在同一磁盘下同样失败。

其他安装布局用临时目录模拟；未运行全量测试，也未在 Linux、macOS 上运行。

## 防错模式与资料同步

启动 Git Bash 的代码应同时使用 `available_bash()` 和 `git_bash_environment()`，不要自行拼接路径。

## 遗留与后续

TUI 状态栏的 `statusline-runner.ts` 是独立的 TypeScript 实现，本次未改。
