---
id: B_20261207_2317_ptc-ci-runtime-boundaries
title: PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复
type: B
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/common/config_panel
  - jiuwenswarm/server/control
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents/harness/ptc
files:
  - jiuwenswarm/common/ptc_config.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/agents/harness/ptc/config.py
  - jiuwenswarm/server/control/config_service.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
designs:
  - D-20261202-1105-ptc-mode
design_note: PTC 设计落地后的 CI 回归修复，保持 PTC 的显式启用与 full_access 门禁契约不变。
---

# PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复

## 现象与影响

CI 报告 `unit_test_report.html`（提交 `dfe7094fd23d48d6bfba5e9f894001d3dfd6fe14`）显示 33412 项测试中 25 项失败。失败集中在三类行为：旧测试替身不接受新增的 `sub_mode` 工厂参数；Front 配置查询加载了 Runtime 模块；PTC 模式未被 PCS Rail 支持模式集合识别。

## 关联设计与当前契约

本修复关联 `D-20261202-1105-ptc-mode`。PTC 仍由 `agents.harness.ptc.config` 负责 Runtime 门禁和完整配置，Front 只能读取位于 `common` 的无 Runtime 依赖投影；非 PTC 模式的 adapter 工厂调用不需要传递 PTC 专用 `sub_mode`。

## 根因与修复决策

- `JiuWenSwarm.create_instance()` 无条件向 `_ensure_adapter()` 传入 `sub_mode`，导致 CI 中保持旧签名的 lambda/fake factory 抛出 `TypeError`。修复为仅在 `mode == "ptc"` 时向工厂传递该参数，底层 adapter 的 `create_instance()` 仍完整保留原始 `sub_mode`。
- `common.config_panel.config_set_handlers` 延迟导入 `agents.harness.ptc.config`，违反 common 零本仓 Runtime 引用不变量。新增 `common.ptc_config`，承载 Front/Runtime 共用的 PTC enabled 与权限投影；Runtime 专用的 gateway capability 检测仍留在 PTC harness。
- Front 配置查询通过 `config_set_handlers` 展平 Symphony，间接加载 OpenJiuwen Runtime；同时异常回退路径又导入 PTC harness。修复为在 `server.control.config_service` 内完成 Front-safe 的 Symphony 展平，并改从 `common.ptc_config` 读取 PTC 字段。
- PCS Rail 的 supported-mode 集合只包含 `agent.*`，遗漏 `ptc`、`ptc.work.*` 和 `ptc.code.*`。补齐 PTC canonical mode，保持 Work/Code adapter 分流。

拒绝通过修改 CI 测试替身来消除 `sub_mode` 错误：该方式会掩盖生产代码对非 PTC 模式传递无效参数的问题，也不能修复 Front/Runtime 边界违规。

## 回归证据与适用范围

- 报告证据：25 项失败分别归并为 adapter `sub_mode` 兼容性、Front/Runtime import boundary、common layering 和 PTC PCS Rail 四个根因。
- 本地已通过：变更 Python 文件 `py_compile`、`scripts/check_layering.py`、`git diff --check`。
- 未完成：本机 macOS x86_64 无法安装锁定的 `onnxruntime==1.32.0`（仅提供 Linux/arm64 macOS 等 wheel），因此未能在本机执行完整 pytest 定向回归；需在 CI Linux 环境重跑报告中的失败用例集。

## 防错模式与资料同步

Front 配置投影不得导入 `agents`、`server.runtime`、OpenJiuwen Runtime 或 `common.config`；需要跨 Front/Runtime 共享的纯配置解析应放在 `jiuwenswarm.common`，并保持 Runtime SDK 检测留在 Runtime 边界。分层检查已验证本次不再产生新增违规。

## 遗留与后续

无代码遗留。应在 Linux CI 环境复跑完整定向回归及全量单元测试，确认依赖环境差异不会引入新的失败。
