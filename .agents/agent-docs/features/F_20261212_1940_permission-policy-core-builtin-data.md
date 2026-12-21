---
id: F_20261212_1940_permission-policy-core-builtin-data
title: 控制面改读 core 新内置数据模块
type: F
author: GYHHelloworld
author_email: guoyihu1@huawei.com
modules:
- jiuwenswarm/common
files:
- jiuwenswarm/common/permission_policy.py
- tests/unit_tests/common/test_permission_policy.py
designs: []
design_note: "无独立 D：延续 F_20261204_0808_swarm-shield-cutover 的控制面只读保护语义，仅随 core 侧模块迁移改 import 目标。"
---

# 控制面改读 core 新内置数据模块

## 背景

core 在 P4 删除 `openjiuwen/harness/security/permission_engine/` 后，本仓控制面
`jiuwenswarm/common/permission_policy.py` 仍从被删模块 import 包内内置数据读取入口
（`package_builtin_rules_enabled` / `load_package_command_rules` /
`inline_package_command_rules` / `load_package_sensitive_paths` /
`load_package_net_urls`），生产路径 `ModuleNotFoundError`。

core 侧新增纯数据模块 `openjiuwen/harness/security/builtin_rules.py`（数据源仍为包内
`harness/resources/builtin_rules.yaml`，只读数据、不做判定），本仓随之改指该模块。

## 实现

- `permission_policy.py`：7 处函数内 import 全部改为
  `openjiuwen.harness.security.builtin_rules`；控制面读取语义不变（内置规则 / 路径 /
  URL 仍只读，用户写入命中内置项仍 `BUILTIN_READONLY`）。
- `tests/unit_tests/common/test_permission_policy.py`：三个 monkeypatch 目标合并为
  单一模块常量 `_BUILTIN`。

宿主**发布链路不改动**：core 的 `PermissionInterruptRail.update_config` 在发布给
PermissionManager 的副本上附带包内数据（`rules` 带 `layer="builtin"`、
`builtin.sensitive_paths`、`builtin.net_urls` 底线；12-14 起 URL 底线经 `builtin.net_urls`
显式通道交给 shield，`net_guard.urls` 不再被改写），宿主快照与落盘层不受影响；
`permission_compose` 产物仍不预合并内置数据。

## 验证证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 | 实际结果 | 未覆盖项 |
| --- | --- | --- | --- | --- |
| 2026-12-12 / 控制面 | 工作区（restruct_dev_1203，未提交）+ 本地 core 源码（PYTHONPATH 覆盖 venv 内旧 openjiuwen） | `pytest tests/unit_tests/common/test_permission_policy.py -q` | 11 passed | 无 |
| 2026-12-12 / 权限域回归 | 同上 | `pytest tests/unit_tests/agentserver/permissions -q --no-cov` | 2162 passed / 2 failed / 35 skipped | 2 个失败（`test_native_path_alignment`、`test_path_guard_exemptions[defaults]`）在 core 基线（cutover 提交 4a6f756a4 的独立 worktree）上同样失败，非本批引入 |

## 遗留

- venv 内 `openjiuwen` 为旧 commit，本地验证靠 PYTHONPATH 覆盖；core 提交推送并更新
  本仓 pin 后按常规 `uv sync` 复验。
