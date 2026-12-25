---
id: B_20261217_1524_mixed-root-archive-reject
title: 混合根资产包被当作单根包接受，顶层散落文件被静默忽略
type: B
author: owen_20251203
author_email: 124065276@qq.com
designs: []
design_note: 无独立设计文档；属既有单根包判定契约的小范围修复，只补全判定口径，不改变解包流程与产物结构。
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/safe_archive.py
  - tests/unit_tests/test_safe_archive.py
---

# 混合根资产包被当作单根包接受，顶层散落文件被静默忽略

## 现象与影响

资产包要求为「单层根目录」结构，上传流程通过 `extract_archive_safely` 返回的
`root_name` 判定：恰好一个顶层目录时视为合法单根包，否则拒绝。

当压缩包同时包含一个顶层目录和顶层散落文件时（如 `pkg/a.txt` + `readme.txt`），
`root_name` 仍返回 `"pkg"`，被上传流程当作合法单根包接受：

- 顶层散落文件 `readme.txt` 虽被解出到目标目录，却不在单根目录之内，后续按
  `root_name` 组装的资产内容中不会包含它，用户看到的是「上传成功但文件丢失」；
- 「资产包必须为单层根目录结构」的校验被绕过，混合结构包可以进入资产流程。

## 根因

单根判定只采集了「目录型顶层名」：

1. `_extract_entries` 维护 `top_level_dirs: set[str]`，仅在条目被证明是目录时加入
   顶层名；顶层文件不参与记录。
2. `extract_archive_safely` 以 `len(top_level_dirs) == 1` 作为单根判据，
   `len(...) != 1` 时 `root_name=None`。

因此判定实际只回答「是否恰好只有一个顶层目录」，无法区分「单目录包」与
「单目录 + 顶层文件」的混合根包。纯顶层文件包（如单个 `readme.txt`）此前已被
`top_level_dirs` 为空正确处理为 `None`，混合根是唯一遗漏的组合。

## 修复决策

- `_extract_entries` 增加 `has_top_level_file: bool`，遍历条目时记录是否出现顶层
  文件，并随返回值 `(files, actual_total, top_level_dirs, has_top_level_file)`
  一并传出。
- `extract_archive_safely` 的单根条件收紧为
  `len(top_level_dirs) == 1 and not has_top_level_file`；存在顶层文件时强制
  `root_name=None`，由既有上传校验按 `INVALID_PACKAGE` 拒绝。
- 解包流程、路径安全校验、限额校验与 `ExtractedArchive` 结构均不变；标准单目录包、
  纯顶层文件包、多目录包行为不变。

## 回归证据

- 新增 `tests/unit_tests/test_safe_archive.py::test_extract_top_level_file_with_single_dir_has_no_root_name`：
  构造 `pkg/a.txt` + `readme.txt`，断言 `files` 含两类条目且 `root_name is None`。
- `python -m pytest tests/unit_tests/test_safe_archive.py -q --no-cov -k "single_top_level or single_dir or multiple_top_level"`：
  3 passed。
- 全量该文件 72 passed；另有 3 条依赖 POSIX 可执行位的用例在 Windows 本地失败
  （`chmod` 语义差异，与本次改动无关）。

## 遗留风险

- 用户可见行为变化：此前被静默接受的混合根包现在会以 `INVALID_PACKAGE` 拒绝，
  导入失败面扩大；需要按提示重新打包为单层根目录结构。
- 该变化为预期收紧，不回退；若后续确需支持混合根，应在资产流程层显式定义合并
  语义，而不是恢复旧的静默忽略。
