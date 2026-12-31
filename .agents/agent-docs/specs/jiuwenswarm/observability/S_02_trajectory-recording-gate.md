---
id: S_02_trajectory-recording-gate
title: 轨迹数据面恒记录与导出分轨契约
type: S
author: zhanglongmin
author_email: zhanglongmin@huawei.com
updated: 2026-12-31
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
---

# 轨迹数据面恒记录与导出分轨契约

本规约维护 SQLite 轨迹数据面与 OTel 导出的开关语义。SDK 侧 provider demand / export gate 机制（`openjiuwen.extensions.observability.demand`）的内部契约在 agent-core 维护，此处只约束本仓的配置决议与入口行为。

## 不变量

1. **恒记录**：`load_trajectory_store_settings` 解析出的 `enabled` 恒为 `True`。每个 Agent / Team 会话都写入本地 SQLite 轨迹库（`trajectory_ui.db_path`，默认 `<root>/.trace/sessions`），与 `trajectory_ui.enabled`、`trajectory_ui.diagnosis_enabled` 的取值无关。磁盘上界由 `retention_days`（默认 7 天，0 为永久）约束。
2. **开关仅控展示**：`trajectory_ui.diagnosis_enabled` 只控制「诊断与归因」入口展示与诊断服务可用性（`is_trajectory_diagnosis_enabled`），不控制录制；`trajectory_ui.enabled` 是兼容保留的旧键，读取方忽略其取值。写配置只落 `diagnosis_enabled`，不再镜像写 `enabled`。**轨迹读接口同一开关**：`TrajectoryHost` 的 JSON 读方法在 `diagnosis_enabled` 关闭时返回 503 `TRAJECTORY_DISABLED`（原经镜像 `enabled` 键实现，现直接读诊断开关），开启时读接口可用——录制与读取分属不同闸门，关录制不再可能，关读取仍可行。
3. **导出分轨**：`observability.enabled` 只控制导出（OTLP / Langfuse / console；`file` 已软禁——配置仍被接受但导出闸门一律视为关闭，含 debug 强制与粘滞覆盖，不写任何 trace jsonl，见 `is_trace_file_export` 与 `sync_observability_export_policy(file_blocked=)`）。出厂模板默认 `false` 且 exporter 默认 `otlp_grpc`：只落 SQLite，不产 jsonl。轨迹数据面的 capture demand 与演进 / 插件 demand 一样不打开 export gate；只有显式导出开关、debug 强制（`debug_trace.<mode>.otel_enabled`）或外部初始化的 provider 才导出（file 后端除外——软禁优先于一切导出意图）。**软禁粘滞于已安装 provider**：OTel 不允许移除 processor，provider 保留首次构建的 exporter；以 file 启动后热切其他 exporter 不解禁（闸门对已安装的 file exporter 保持关闭，直到进程重启重建 provider）——见 `trace_file_export_blocked` 与 `_provider_exporter` 跟踪。
4. **provider 恒起**：Agent 与 Team 入口（`sync_agent_observability` / `sync_team_observability`）在所有显式开关关闭时仍以 capture-only 方式拉起共享 provider；export gate 由 `observability.enabled` 决定。写库组件仅在持有方全部退出或进程关闭时停止。
5. **采集参数不受导出开关影响**：`sample_rate` / 脱敏 / `attribute_value_max_length` 在采集阶段生效，继续影响轨迹库数据（既有已知限制，保持不变）。

## 错误语义

- `trajectory_ui` 段缺失、非法或为空映射时仍恒记录，路径与限额按默认值解析；非法限额回退默认（既有行为不变）。
- 轨迹写库失败不阻断导出路径，反之亦然（两个 fan-out 独立失败隔离，既有行为不变）。

## 验证入口

- `tests/unit_tests/observability/test_trajectory_config.py`：开关组合决议与恒启用。
- `tests/unit_tests/agentserver/test_trajectory_runtime_wiring.py`：capture-only demand 与导出 gate 分轨。
- `tests/unit_tests/agentserver/test_observability_hot_reload.py`：导出热切换、旧开关惰性、写库恒续。

实现与决策记录：[F_20261223_1037_trajectory-always-record](../../../feature-impl/F_20261223_1037_trajectory-always-record.md)。
