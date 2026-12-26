---
id: B_20261201_1112_user-todos-atomic-write
title: 用户待办文件直接截断写导致写入失败时整份清单丢失
type: B
author: openjiuwen_ai
author_email: openjiuwen_ai@163.com
modules:
  - jiuwenswarm/agents/harness/common/tools
files:
  - jiuwenswarm/agents/harness/common/tools/user_todo_tool.py
  - tests/unit_tests/test_user_todo_writes.py
designs: []
design_note: 单函数原子写改造，无契约变化，无独立设计文档。
---

# 用户待办文件直接截断写导致写入失败时整份清单丢失修复记录

## 现象与影响

`user_todos` 工具把当前通道的待办清单序列化后写回 Markdown 文件。若写入过程中进程崩溃、磁盘写满或编码异常，文件只剩前半截甚至为空，下次读取解析不到任何条目，用户的待办清单整份丢失。

## 根因

`_write_todos_file()` 直接以 `"w"` 模式打开目标文件：

```python
with open(file_path, "w", encoding="utf-8") as f:
    f.write(content)
```

`"w"` 在写入前即截断目标文件，因此任何写入失败都会破坏原有内容；文件系统层面没有可回退的旧版本。

同时该函数对前一行 `os.makedirs(os.path.dirname(file_path), exist_ok=True)` 无条件调用，`file_path` 为不带目录的文件名时 `dirname` 为空串，`makedirs("")` 抛 `FileNotFoundError`，工具在相对路径场景下直接失败。

## 修复决策

- 先在目标目录写唯一临时文件 `.{name}.{uuid4}.tmp`，成功后 `os.replace()` 一步替换目标文件；失败时删除临时文件并向上抛出，原文件保持不变。
- 目录创建改为仅在 `dirname` 非空时执行，支持不带目录的文件名。
- 输出内容与文件格式（Markdown 结构）不变，调用方无需调整。

## 回归证据与适用范围

```text
python -m pytest tests/unit_tests/test_user_todo_writes.py
4 passed
```

新增 4 个用例：

- 写入后目录只保留目标文件，内容正确；
- 再次写入完整替换旧内容；
- `os.replace` 抛 `PermissionError` 时旧文件内容不变、无临时文件残留（修复前稳定失败：`DID NOT RAISE PermissionError`，且旧内容已被截断）；
- 传入不带目录的文件名可正常写入（修复前抛 `FileNotFoundError: [WinError 3] ... ''`）。

覆盖范围：仅验证文件写入语义，未覆盖工具在真实会话中的调用链。
