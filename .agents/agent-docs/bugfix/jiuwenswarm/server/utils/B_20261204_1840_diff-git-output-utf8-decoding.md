---
id: B_20261204_1840_diff-git-output-utf8-decoding
title: DiffService 的 git 输出严格 UTF-8 解码导致变更信息丢失
type: B
author: openjiuwen_ai
author_email: openjiuwen_ai@163.com
modules: [jiuwenswarm/server/utils]
files:
  - jiuwenswarm/server/utils/diff_service.py
  - tests/unit_tests/server/test_diff_service.py
designs: []
design_note: 局部修复对齐同文件与 project_git.py 既有的 errors="replace" 约定，无独立设计。
---

# DiffService 的 git 输出严格 UTF-8 解码导致变更信息丢失

## 现象与根因

`DiffService` 中 `_run_git_command`、`_get_git_toplevel`、`_is_in_transient_git_state` 三处调用 `subprocess.run` 时使用 `text=True, encoding="utf-8"`，未指定 `errors`。当 git 输出包含非 UTF-8 字节时，Python 的读取线程抛出 `UnicodeDecodeError`，`CompletedProcess.stdout` 变为 `None`，三个函数分别静默返回 `None` / `None` / `False`：

- `_run_git_command` 为空时，`diff --numstat`、`status --porcelain`、`ls-files --others` 的解析全部落空，前端「变更」栏无法展示文件与 `+N -M` 统计；
- `_get_git_toplevel` 为空时，无法定位仓库根目录；
- `_is_in_transient_git_state` 返回 `False` 会把处于 merge/rebase 的状态误判为普通工作区。

触发条件是 git 输出中的路径字节不是合法 UTF-8。同文件读取 diff 正文的 `_run_git_diff_limited`、以及 `project_git.py` 早已使用 `errors="replace"`，这三处属于遗漏，导致「正文能显示、元信息解析失败」的不一致行为。

## 修复与决策

- 三处 `subprocess.run` 统一补 `errors="replace"`，与同文件 `_run_git_diff_limited`（读取 diff 正文）及 `project_git.py` 的既有写法一致。
- 不做字节级路径还原：`errors="replace"` 会把不可解码字节替换为 `U+FFFD`，路径展示可能出现替换字符，但不会再让整份变更信息丢失；若要完整还原需按 `surrogateescape` 二次处理路径，超出本次缺陷范围。

## 回归证据

新增 2 个用例于 `tests/unit_tests/server/test_diff_service.py`：用输出 `b"\xd6\xd0\xce\xc4"`（GBK 字节、非 UTF-8）的子进程替换 git 可执行文件，分别验证 `_run_git_command` 返回非 `None` 文本且包含 `U+FFFD`、`_get_git_toplevel` 仍能返回根目录。

修复前在 Windows、Python 3.11 上运行这两个用例：`_run_git_command` 返回 `None`，`_get_git_toplevel` 返回 `None`，且 pytest 报出读取线程的 `UnicodeDecodeError`（`PytestUnhandledThreadExceptionWarning`）。修复后该文件 22 项通过、1 项跳过。

端到端复现需要仓库中存在非 UTF-8 文件名字节；Windows NTFS 文件名均为合法 UTF-16，无法直接构造，因此以子进程字节注入覆盖真实解码路径，未做 Linux/macOS 上的真实仓库联调。
