---
id: B_20261201_1050_hub-install-state-lock
title: Hub 安装账本读-改-写缺乏跨进程锁导致安装记录丢失
type: B
author: openjiuwen_ai
author_email: openjiuwen_ai@163.com
modules:
  - jiuwenswarm/server/runtime/marketplace
files:
  - jiuwenswarm/server/runtime/marketplace/hub_install_state.py
  - tests/unit_tests/server/marketplace/test_hub_install_state.py
designs: []
design_note: 复用同目录 extension_install_state 已有的事务与 portalocker 锁实现，属缺陷修复，无独立设计文档。
---

# Hub 安装账本读-改-写缺乏跨进程锁导致安装记录丢失修复记录

## 现象与影响

Gateway 与 AgentServer 共存时，两侧都通过 `HubInstallStateStore` 记录从 Hub 安装的包。并发安装不同包后，先完成的安装记录在账本中查不到：「已安装」判定失效，重复安装、包 id 冲突校验、卸载清理都会基于错误事实。

## 根因

1. `upsert()` 与 `remove()` 都是「`self._read()` 全量读取 → 修改内存字典 → `self._write()` 全量覆盖」，类内没有任何进程内锁，也没有跨进程文件锁。两个写者同时读取同一份旧快照时，后写者用旧快照覆盖先写者的结果，先完成的记录消失。
2. `_read()` 对 `OSError`/`ValueError` 直接返回空字典。若账本文件被写坏（半截 JSON）或暂时不可读，下一次 `upsert()` 会把这个空集合连同新记录写回磁盘，**清空全部历史记录**。
3. 同目录的 `extension_install_state.py` 已经提供了正确的实现（`_transaction` + `portalocker.Lock` + 唯一临时文件），本模块没有沿用。

## 修复决策

- 新增 `HubInstallStateStore._transaction(change)`：在 `hub_state.json.lock` 上持有 `portalocker` 文件锁（超时 5 秒），锁内读取账本、执行 `change(records)`，返回 `True` 时才写回。与 `extension_install_state` 保持同一口径，锁文件与数据文件同目录。
- `upsert()` 与 `remove()` 改为在事务内完成读-改-写；`remove()` 原有的三种查找顺序（显式 source、默认 Hub 槽位、唯一 `asset_id` 匹配）保持逐字不变，只把判断移入 `change()`，未命中返回 `False` 不产生写入。
- `_read()` 拆为 `_load(strict=False)` 与 `_load(strict=True)`：只读查询在文件损坏时仍返回空结果（保持既有调用方语义），事务内读取使用严格模式，损坏时抛 `ValueError`，阻止用空账本覆盖磁盘上的既有记录。
- 写入仍保留既有 `NamedTemporaryFile` 唯一临时名 + `replace`，临时文件在 `finally` 中清理。

## 回归证据与适用范围

在仓库根目录执行：

```text
python -m pytest tests/unit_tests/server/marketplace/test_hub_install_state.py
12 passed
```

新增 3 个用例：

- `test_writes_take_a_cross_process_lock`：写入后存在 `hub_state.json.lock`。
- `test_corrupt_ledger_is_reported_instead_of_erased`：账本为半截 JSON 时 `upsert` 抛 `ValueError`，且磁盘内容原样保留。该用例在修复前的实现上稳定失败（`DID NOT RAISE ValueError`，且文件被清空），修复后通过。
- `test_concurrent_processes_keep_both_records`：两个子进程各自 `upsert` 不同 `asset_id`，结束后两条记录都在。

覆盖范围：仅验证文件锁与损坏保护，不覆盖真实 Hub 下载与安装流程；跨主机并发写入依赖底层共享文件系统对 `portalocker` 的支持，未在此次单元验证范围内。

## 2026-12-23 补充回归：安装或卸载时保留无法解析的条目

当 `hub_state.json` 本身可读，但 `packages` 中一条记录缺少版本号时，查询仍能找到其他包。此前，安装或卸载其他包会把查询结果写回文件，遗漏这条记录中的来源、包名和校验值。单进程也能复现。

现在，事务在持锁期间单独保留无法解析的条目。查询和包名检查继续只使用有效记录。写入时先保存预留条目，再写入当前有效记录。这样即使后续版本能读懂旧条目，同一来源、同一资产的当前记录仍优先。整个文件无法解析时仍拒绝写入。

在 `tests/unit_tests/server/marketplace/test_hub_install_state.py` 中，分别验证新增包、移除包和 `kind` 类型异常的情况。另用本地测试包执行 MCP 安装和卸载，核对包目录与账本。两条路径都保留了缺少版本号的记录和列表中的空值，旧格式记录仍可查询。
