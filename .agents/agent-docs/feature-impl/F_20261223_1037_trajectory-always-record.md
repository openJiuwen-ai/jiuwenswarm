---
id: F_20261223_1037_trajectory-always-record
title: 轨迹数据面恒记录与导出默认关闭实施记录
type: F
author: zhanglongmin
author_email: zhanglongmin@huawei.com
modules:
  - observability
  - web-ui
files:
  - jiuwenswarm/observability/config.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/agents/harness/agent_observability.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/trajectory/host.py
  - tests/unit_tests/common/test_observability_config.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/observability/test_trajectory_config.py
  - tests/unit_tests/agentserver/test_trajectory_runtime_wiring.py
  - tests/unit_tests/agentserver/test_observability_hot_reload.py
  - tests/unit_tests/agentserver/test_debug_trace.py
  - tests/unit_tests/agentserver/test_ttse_plugin_runtime.py
  - tests/unit_tests/channel/test_trajectory_http.py
  - tests/unit_tests/channel/test_channel_regressions.py
designs: []
design_note: 配置语义收敛型变更（开关职责拆分），方案与取舍在 2026-12-23 会话中与用户确认，无独立 D。
---

# 轨迹数据面恒记录与导出默认关闭实施记录

## 背景与目标

用户要求：SQLite 轨迹恒记录（不受 `trajectory_ui` 开关控制），前端开关只控制诊断入口展示；`observability.enabled`（导出开关）在出厂模板改为默认 `false`，使 jsonl / OTLP / Langfuse 导出默认不发生。此前 `diagnosis_enabled` 同时控制录制与展示，`update_trajectory_diagnosis_in_config` 镜像写 `trajectory_ui.enabled`，模板导出默认开启。

SDK 侧 provider demand / export gate 机制（capture-only demand、`_ExportGate`）已支持采集与导出分轨，本变更只调整本仓的配置决议与开关语义，不触碰 agent-core。

## 实际实现

- `jiuwenswarm/observability/config.py`：`load_trajectory_store_settings` 的 `enabled` 恒解析为 `True`；`trajectory_ui.enabled` / `diagnosis_enabled` 不再参与数据面决议。`is_trajectory_diagnosis_enabled` 保留为纯展示开关读取。`TrajectoryStoreSettings.enabled` 字段保留（runtime 的防御性停用路径与 settings 相等性比较仍依赖它）。
- `jiuwenswarm/common/config.py`：`update_trajectory_diagnosis_in_config` 只写 `diagnosis_enabled`，不再镜像写 `enabled`；删除无调用方的 `update_trajectory_ui_in_config`（死代码）。
- `jiuwenswarm/resources/config.yaml`：模板 `observability.enabled` 默认 `false`（存量用户配置不受模板合并影响）；`trajectory_ui` 两键注释改为「兼容保留 / 仅控展示」，注释块说明恒记录语义。
- `agent_observability.py` / `team_manager.py`：docstring 与注释同步新语义，行为不变（`trajectory_settings.enabled` 恒 True → capture demand 恒在）。
- 前端：`zh.json` / `en.json` 的 `trajectory_ui_diagnosis_enabled.description` 改为「轨迹数据始终记录，开关只控制入口展示」。
- 文档同步：根 `AGENTS.md` 观测轨迹库条目、`docs/zh|en` 的配置信息 / 调试追踪、前端 `features/trajectory/AGENTS.md`、jw-diagnose 的 `preparation.md` 与 `host.py`（`session_trace_configured` 恒 True）。

## 检视意见处理（2026-12-24，PR !13135）

- 检视意见（atomgit-bot Medium）：恒记录改动使 `TrajectoryHost` 读接口的 `TRAJECTORY_DISABLED` 503 闸门不可达，读接口在两个开关全关时仍可读已录制轨迹，与 S_02 契约分叉。**采纳**：`host.py` 的 JSON 读闸门改读 `is_trajectory_diagnosis_enabled()`——诊断入口、诊断服务与轨迹读 API 共用同一用户开关，关读取仍可行；诊断服务自身走独立 `AsyncTrajectoryReader`，不受该闸门影响。
- CI UT 3 个失败均为本次修改导致的旧断言失效，已更新：模板默认值断言（`test_template_ships_the_single_switch`：True→False）；normal-path teardown 断言（恒记录 capture demand 下 provider 不再被拆，改为断言保持存活）；插件 lease 释放后 provider release 计数（最后一个 lease 释放不再触发 release，恒记录 demand 仍在）。另为读闸门迁移补齐 `test_trajectory_http.py` / `test_channel_regressions.py` 的开关 patch（无 config 测试环境诊断开关默认 False，读会 503）。

## 与设计的偏差和限制

- `trajectory_ui.enabled` 键保留在模板与存量配置中（模板是升级键白名单，删除键会连带迁移剪枝语义），读取方忽略其取值；未做删键迁移。
- 存量用户配置中已被镜像写为 `true` / `false` 的 `enabled` 值成为无害历史值；不主动清理。
- 企业版共享卷约束不变：SQLite WAL 留在数据根 Pod 本地（根 AGENTS.md 既有约定），恒记录只增加本地盘占用，由 `retention_days` 兜底。
- `docs/zh|en` 设计文档（设计.md / Design.md）中 designer 轨迹文件「`trajectory_ui.enabled` 开启后写入」的说法未在本次核实写入方（仓内未找到对应代码），留待 designer 链路单独核实。
- jw-diagnose 两个单测失败为环境既有问题（干净树同样失败：本机常驻 worker 进程干扰 + 快照回放环境依赖），与本次改动无关。

## 验证

[!13135](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13135/discuss) 的自动检视记录（评论 `213318083`）单独报告了 R2 增量复测。对比基线为 `19547a49f30`，候选为 `34544e1854b9`。在独立工作树中运行轨迹 HTTP、公共观测配置及指定的调试、插件释放和会话用量用例，共 71 项通过。该轮结果只覆盖上述候选，不能据此确定下列各次本地测试的提交。最终合入差异可用 `git diff 7c3f7b5c5 175dff136` 查看。

- `uv run pytest tests/unit_tests/observability/test_trajectory_config.py`：7 passed（开关组合恒启用、路径与限额解析、retention 边界）。
- `uv run pytest tests/unit_tests/agentserver/test_trajectory_runtime_wiring.py`：18 passed（capture-only demand、旧开关惰性、显式导出并存）。
- `uv run pytest tests/unit_tests/agentserver/test_observability_hot_reload.py`：26 passed（导出热切换、sink 恒续不重启、plugin lease 边界）。
- 检视修复后补跑：`tests/unit_tests/common/test_observability_config.py`、`tests/unit_tests/agentserver/test_debug_trace.py`、`tests/unit_tests/agentserver/test_ttse_plugin_runtime.py`、`tests/unit_tests/channel/test_trajectory_http.py`（含新读闸门语义）、`tests/unit_tests/channel/test_channel_regressions.py` 全部通过。
- `uv run pytest tests/unit_tests/gateway/test_app_web_handlers.py -k "trajectory or diagnosis"`：1 passed（设置写链路）。
- `npm run test:i18n-locales`（前端）：9 pass / 0 fail（zh/en 对称）。
- 未完成项：全量 `make test` 未执行（Windows 环境限制）；jw-diagnose 2 个既有环境失败不在本次范围。

契约见 [S_02_trajectory-recording-gate](../specs/jiuwenswarm/observability/S_02_trajectory-recording-gate.md)。
