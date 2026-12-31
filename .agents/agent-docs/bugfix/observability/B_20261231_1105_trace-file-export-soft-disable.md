---
id: B_20261231_1105_trace-file-export-soft-disable
title: trace file 导出软禁：jsonl 落盘占用磁盘且 debug 强制可绕过导出开关
type: B
author: zhanglongmin
author_email: zhanglongmin@huawei.com
date: 2026-12-31
designs: []
design_note: 接续 issue #8864（B_20261223 恒记录修复，导出默认已关闭）的配置语义收敛：file 导出软禁为开关职责拆分的延续，无独立 D。
modules:
  - jiuwenswarm/agents/harness
  - jiuwenswarm/observability
  - jiuwenswarm/resources
files:
  - jiuwenswarm/agents/harness/observability_runtime.py
  - jiuwenswarm/agents/harness/agent_observability.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/resources/config.yaml
  - tests/unit_tests/agentserver/test_observability_hot_reload.py
---

# trace file 导出软禁：jsonl 落盘占用磁盘且 debug 强制可绕过导出开关

## 故障现象

- 接续 !13135 / !13219（issue #8864，`observability.enabled` 默认关闭）后，`exporter: file` 仍是合法取值：用户切回 file 时全量 trace jsonl 落盘问题复发（实测单日 20~64MB，9 天 `.trace/` 累计 353MB）。
- `debug_trace.<mode>.otel_enabled=true` 的 `/debug` 强制导出与粘滞覆盖（`_force_ever_enabled`）在 file 配置下同样写盘——即使用户从未打开导出开关，一次 `/debug` 后进程内持续落 jsonl。
- 初版实现曾把模板默认改为裸 `otlp`：该值不在 SDK `ObservabilityConfig.exporter` 合法枚举内，恒记录场景（`want_enabled=True`）下 pydantic ValidationError 被入口 except 吞掉，provider 拉起失败连带 SQLite 轨迹恒记录静默失效（检视 CR-13784-N1 抓出，已改 `otlp_grpc`）。

## 根因

- 采集与导出虽已分轨（capture-only demand / export gate），但 file 后端本身没有禁用路径：显式开关、force 与粘滞覆盖三条导出意图都直达 file exporter。
- `sync_observability_export_policy` 的 force_export 覆盖会在 file 过滤后把导出闸门重新打开（实现 `set_export_demand(runtime, (enabled or force_export) and not file_blocked)` 前的口子，测试抓出）。

## 修复决策

- **软禁**（用户确认方案 c，统一拦截口径）：`exporter: file` 配置仍被接受（存量配置不破坏启动），但导出闸门一律视为关闭——`enabled` 开关、`/debug` force、粘滞覆盖统一拦截，零 jsonl 写盘；运行时一次性 WARNING 提示改用 otlp_grpc / otlp_http / langfuse / console（模板默认 exporter 同步改 `otlp_grpc`）。
- 实现落点：`is_trace_file_export()` 判定 + agent/team 两侧 `export_wanted` 三路 `and not file_trace_export` 过滤 + `sync_observability_export_policy(file_blocked=)` 统一拦截（force_export 或入后的过滤，软禁优先于一切导出意图）。
- **不受影响**（用户确认边界）：provider 采集（SQLite 轨迹恒记录、演进采集）、`telemetry_logs.exporter: file`（插件遥测日志，独立信号）、`deploy/observability/upload_traces_to_langfuse.py` 与文档第 5 节两阶段方案本体（仅加"当前版本不可用"标注）。
- S_02 契约不变量 3 已同步软禁语义；文档 4.4.3 / 5.2 / 5.5 / 6.1 / FAQ 五处加软禁标注（中英对称）。

## 修复决策（第二轮：检视追加）

真人检视（weichenhao，!13784）抓出软禁可被热切换绕过：OTel provider 保留首次构建的 exporter（demand.py 明示热重载只刷闸门），以 file 启动后热切 `otlp_grpc` 并开导出，旧 file exporter 被闸门放行重新写盘（且 OTLP 不发——装的仍是 file）。修复（方案 a）：进程内跟踪 provider 首次构建时的 exporter（`remember_provider_exporter`，仅在 provider 不存在时记录），`trace_file_export_blocked = 配置为 file OR 已安装 exporter 为 file`，agent/team 两侧与 `sync_observability_export_policy(file_blocked=)` 统一使用；acquire 后追加一次 policy 刷新（rebuild 到非 file exporter 时解封）。新增真实 exporter 的 file→otlp 热切换回归（`test_file_to_otlp_hot_switch_keeps_the_gate_closed`：真实构建、磁盘零 jsonl 为准）。

## 回归证据

- `tests/unit_tests/agentserver/test_observability_hot_reload.py::test_file_exporter_is_soft_disabled_for_every_export_demand`：file 下显式开关 / force / 粘滞三路径断言零导出（InMemory exporter 无 span）+ 磁盘 `export/` 目录零 jsonl + provider 在（SQLite 照写）+ 热切 `otlp_grpc` 后仍不解封（闸门粘滞于已安装 exporter），shutdown 重建后解封。
- `test_file_to_otlp_hot_switch_keeps_the_gate_closed`：真实 exporter（不 mock transport）下 file 启动 → 热切 otlp_grpc + 开导出 → 磁盘全程零 jsonl、`demand.is_export_enabled()` 为 False。
- hot_reload 全套 30 passed；`test_observability_config.py` 等关联套件全过；0.2.12 backport 基线同套件通过。
