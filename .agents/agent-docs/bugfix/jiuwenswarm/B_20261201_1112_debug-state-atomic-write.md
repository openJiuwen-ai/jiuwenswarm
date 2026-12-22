---
id: B_20261201_1112_debug-state-atomic-write
title: 调试服务状态文件采用先删除后重命名导致状态丢失
type: B
author: openjiuwen_ai
author_email: openjiuwen_ai@163.com
modules:
  - jiuwenswarm
files:
  - jiuwenswarm/debug_launcher.py
  - tests/unit_tests/test_debug_launcher.py
designs: []
design_note: 与 instance_manager.lock 的 PID 文件修复同构的局部缺陷修复，无独立设计文档。
---

# 调试服务状态文件先删除后重命名导致状态丢失修复记录

## 现象与影响

`jiuwenswarm-start debug` 启动后在状态文件记录后台 PID，`jiuwenswarm-stop` 与 `status` 读取该文件定位服务。写入过程中如果进程崩溃，或重命名失败（Windows 杀毒软件、其他进程短暂持有句柄），状态文件已被删除而新文件没有落位，表现为：

- `jiuwenswarm-stop` 找不到状态，无法停止已启动的调试服务，后台进程残留；
- `status` 误报未运行。

## 根因

`write_debug_state()` 使用固定临时名 `state_path.with_suffix(".tmp")`，并先 `state_path.unlink()` 再 `temp_path.rename(state_path)`：

1. 固定临时名在并发写入时互相覆盖；
2. `unlink` 与 `rename` 之间存在目标文件不存在的窗口，读方看到「无状态」；
3. `rename` 失败时目标文件已被删除，状态彻底丢失，临时文件残留。

与已在 `jiuwenswarm/instance_manager/lock.py` 修复的 PID 文件写入属于同一类缺陷。

## 修复决策

- 临时文件名改为 `.{name}.{uuid4}.tmp`，并发写入各自持有独立临时文件。
- 改用 `os.replace()` 一步替换：Windows 上可直接覆盖已存在目标，无需先删除，消除「目标不存在」的窗口。
- 失败时在 `except BaseException` 分支清理临时文件并向上抛出，保留原状态文件不变。
- 未引入重试：原实现同样不具备重试能力，本次只消除删除窗口与临时名冲突，不改变失败语义。

## 回归证据与适用范围

```text
python -m pytest tests/unit_tests/test_debug_launcher.py
81 passed, 5 skipped
```

新增 2 个用例：

- `test_write_debug_state_leaves_no_temp_files`：连续两次写入后目录只保留状态文件，内容为最新 PID。
- `test_write_debug_state_keeps_previous_state_when_replace_fails`：让 `os.replace` 抛 `PermissionError`，断言旧状态文件内容不变、无临时文件残留。该用例在修复前稳定失败（旧实现走 `rename`，`DID NOT RAISE PermissionError`）。

覆盖范围：仅验证写入语义，未在真实 `jiuwenswarm-start debug`／`stop` 流程中联调验证。
