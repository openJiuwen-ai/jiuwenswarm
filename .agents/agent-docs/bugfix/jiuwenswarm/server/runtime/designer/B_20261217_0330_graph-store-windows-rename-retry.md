---
id: B_20261217_0330_graph-store-windows-rename-retry
title: Windows 上落盘图文件偶发 WinError 5，误判为保存失败
type: B
author: alexbhyeo
author_email: yeo.boon.hong@huawei.com
modules:
  - jiuwenswarm/server/runtime/designer
files:
  - jiuwenswarm/server/runtime/designer/graph_store.py
  - tests/unit_tests/design/test_graph_store.py
designs: []
design_note: 本地在 Windows 上复现后直接修复，无独立设计；镜像 common/config.py::_atomic_replace 已有的重试写法，不新增机制。与 [[B_20261217_0323_designer-node-label-consistency]] 同属 fix-8066 分支但是独立的可靠性问题，不是命名一致性问题。
---

# Windows 上落盘图文件偶发 WinError 5，误判为保存失败

## 现象与根因

在 Windows 上保存 Designer 图（`DesignerGraphStore.save_graph` → `_atomic_write_json`）偶发抛出 `PermissionError: [WinError 5] 拒绝访问`，导致一次正常的编辑/改名被误判为保存失败并抛给调用方，而图的内容本身并无问题。

根因是 `_atomic_write_json` 最终落盘走 `os.replace(tmp_path, path)`：Windows 下把临时文件原子替换为目标文件时，若目标文件此刻被杀毒软件、文件索引器等第三方进程短暂持有句柄，`os.replace` 会直接抛出 `PermissionError([WinError 5])`，而不是像 POSIX 的 `rename` 那样允许替换一个被打开的文件。这个窗口通常是毫秒级的瞬时占用，重试即可穿过，但原实现没有任何重试，第一次撞上这个窗口就直接失败。`jiuwenswarm/common/config.py::_atomic_replace` 已经为同类问题实现过重试，`graph_store.py` 此前没有复用这个模式。

## 修复

新增 `_replace_with_retry(src, dst, max_attempts=10)`，`_atomic_write_json` 改为调用它而不是直接调用 `os.replace`：

- 捕获 `PermissionError` 并重试，每次重试前按尝试次数做短暂线性退避（`0.002 * (attempt + 1)` 秒）。
- `max_attempts` 是总尝试次数（含首次），不是重试次数，保证至少尝试一次。
- 重试预算耗尽后仍然抛出原始 `PermissionError`，不吞掉异常、不把失败伪装成成功——与仓库规则"不吞掉异常或将部分成功、结果未知改写为完整成功"一致。

## 验证

单元测试（`tests/unit_tests/design/test_graph_store.py`，2 项全部通过；已按另一条检视修复把 `workspace` fixture 的 patch 目标改为 `jiuwenswarm.common.paths.get_agent_root_dir`，确保测试确实写入隔离的临时目录而非真实数据目录）：

- `test_save_graph_retries_a_transient_permission_error`：模拟 `os.replace` 前两次抛出 `PermissionError`、第三次成功，断言保存最终成功且重试了 3 次。
- `test_save_graph_raises_when_the_permission_error_never_clears`：模拟 `os.replace` 持续抛出 `PermissionError`，断言重试预算耗尽后原始异常仍被抛出，不被静默吞掉。

本次会话重新执行 `uv run pytest tests/unit_tests/design/test_graph_store.py -q --no-cov` 确认 2 passed。
