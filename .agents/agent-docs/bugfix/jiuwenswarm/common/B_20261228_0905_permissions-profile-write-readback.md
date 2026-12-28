---
id: B_20261228_0905_permissions-profile-write-readback
title: 权限档位写盘无回读校验，残留旧全局 permissions.enabled
type: B
author: xiaozouwyx
author_email: 552408653@qq.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/config.py
  - tests/unit_tests/test_config.py
designs: []
design_note: 仅给既有 update_config 增加可选的写后回读校验，并在权限档位写入处使用；不改 permissions 配置结构与会话级权限契约。
---

# 权限档位写盘无回读校验，残留旧全局 permissions.enabled

## 现象与影响

B_20261217_1159 的 e2e 安全批次里，全局配置残留旧的 `permissions.enabled=false` 与其它写盘问题叠加，导致 A4P 卡片/审批条不弹、命令静默放行。`update_permissions_profile_in_config` 写完 `permissions.enabled/mode` 后直接返回成功，不确认落盘值是否真为本次档位——写入被吞、被并发写者覆盖或只写了半截时，调用方（`config.set` 的 `commit_pending_permission_profile`、TUI 权限开关）仍拿到成功应答，残留值留在盘上继续影响后续会话。

## 关联设计与当前契约

沿用 `config_write_lock` 的 load→mutate→dump 临界区（`update_config`）与 `PERMISSION_PROFILES` 三档定义；`commit_pending_permission_profile` 已把 `(OSError, ValueError)` 映射为 `ConfigPanelInternalError`，本修复只让写盘失败在此暴露。不改 `permissions` 的字段结构，也不改会话级 `session.permission.*` 契约。

## 根因与修复决策

- `update_config(mutator, *, lock_timeout=10.0, verify=None)`：新增可选 `verify`；在**同一把写锁内** dump 后重新 `load_yaml_round_trip` 读盘并把回读结果交给 `verify`，抛错则本次写盘视为失败。回读放在锁内，避免并发写者在 dump 与回读之间替换内容造成误判。
- `update_permissions_profile_in_config`：传入 `_verify` 校验回读的 `permissions.enabled` / `permissions.mode` 与目标档位一致，不一致抛 `OSError`（由既有调用方映射为错误响应），不再静默成功。

## 回归证据与适用范围

- `tests/unit_tests/test_config.py` 新增：
  - `test_permissions_profile_write_reads_back_and_fails_on_stale_disk`：monkeypatch `dump_yaml_round_trip` 为 no-op（写入被吞），断言抛 `OSError("permissions profile write not persisted…")` 且磁盘仍为旧值；修复前该用例直接成功返回（无异常），修复后按预期失败。
  - `test_permissions_profile_write_reads_back_and_passes_when_persisted`：正常落盘通过并保留 evolution `auto_save` 推导。
- 运行：`pytest -o addopts="" -p no:cacheprovider tests/unit_tests/test_config.py -q -k "permission"` → 14 passed；未跑整文件（178 deselected）。

## 防错模式与资料同步

关键配置写入需要确认落盘值时用 `update_config(..., verify=...)`，不要在锁外另起一次读盘做校验；需要原子多段写时应并入同一 mutator。

## 遗留与后续

- 档位持久化 `enabled/mode` 双键的单一事实源（合并为 profile 字段）仍需独立设计，本次未动配置结构。
- 预热池在全局权限变更后的 evict/刷新仍由调用方触发 `sync(config=...)`，未在本次收编。
