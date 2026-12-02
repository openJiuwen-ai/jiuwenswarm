# B_11 — claw_version 跨仓写入契约：客户端版本字段未进 telemetry Resource，回流样本无法区分分身版本

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_11 / claw-version-otel-resource-contract |
| 关联模块 | `jiuwenswarm/telemetry/config.py`、`jiuwenswarm/telemetry/provider.py`、`jiuwenswarm/telemetry/attributes.py` |
| 修复日期 | 2026-11-30 |
| 关联 spec | 无（telemetry Resource 属性契约不在已归档 spec 域内） |
| 关联测试 | `tests/unit_tests/telemetry/test_provider.py::test_claw_version_written_into_resource_and_absent_when_unset` |
| 配套修复 | trace 回流治理线：relay-claw MR 6450（`patches/trace-reflux/relay-claw/0001-fix-telemetry-Resource-claw_version.patch`）补 sidecar env 注入；B_10（call_goal 团队条款门控） |

## 复现场景

trace 回流样本进云端后，无法区分「哪个分身（客户端）版本」产生的调用——
`service.version` 承载的是 jiuwenswarm 包版本，所有分身同包同版本；云端需要的
「客户端/分身版本」（claw_version）在 telemetry Resource attributes 里缺失，
幽灵调用（如 B_10 的 spawn_teammate 误调）无法按分身版本归因与召回。

## 根因

跨仓链路的写入端缺环（读取端 jiuwenswarm 早已具备）：

1. **读取端（jiuwenswarm，本仓）已通**：`config.py:280` 读
   `OTEL_CLAW_VERSION`（env 优先，yaml `claw_version` 兜底）→
   `TelemetryConfig.claw_version`；`provider.py:182-185` 在构建默认
   providers 时 `if cfg.claw_version is not None:` 写入 Resource attributes
   （键 `claw_version`，`attributes.py:56`）。
2. **写入端（relay-claw）缺环**：relay 只把 claw_id / trace 域信息透传给
   sidecar，没有把分身版本写进 `OTEL_RESOURCE_ATTRIBUTES`——环境变量缺失时
   jiuwenswarm 读取端 `claw_version = None`，字段静默缺席（fail-safe 但契约
   断链）。

## 修复口径（契约留档）

**字段**：Resource attribute 键为下划线形式 `claw_version`
（`JIUWENCLAW_CLAW_VERSION = "claw_version"`，`attributes.py:53-56`）——
云端契约字段，与 relay-claw 写入 `OTEL_RESOURCE_ATTRIBUTES` 的键名对齐；
独立于 `service.version`（后者恒为 jiuwenswarm 包版本，不承载分身版本）。

**写入端（relay-claw，MR 6450 补齐）**：

1. `buildRelayClawSidecarOtelEnv`（relayclaw-sidecar.ts:140）：
   `claw_version: resolveRelayClawVersion()` 随 sidecar OTEL env 下发。
2. `applyLoginTraceOtelEnv`（apm-login-config.ts:203）：登录路径若
   `OTEL_RESOURCE_ATTRIBUTES` 尚无 `claw_version`，则
   `mergeResourceAttribute(env, 'claw_version', identity['claw.version'])`
   ——该变量透传给 sidecar 探针并合并进其 Resource。

**优先级**：显式预设（环境变量已带 `claw_version`）> relay 登录路径
`applyLoginTraceOtelEnv` 合并 > relay sidecar 静态组装
`buildRelayClawSidecarOtelEnv`。同时 `OTEL_ENABLED=false`（telemetry 关闭）
时整链不生效——claw_version 属于 telemetry Resource 契约，不随非 telemetry
路径兜底。

**读取端（jiuwenswarm，本仓无代码变更，仅补测试锁行为）**：
`config.py:280` env `OTEL_CLAW_VERSION` > yaml `claw_version`；
`provider.py:182-185` 仅在非 None 时写入（未配置时字段缺席而非空串，
保持 Resource 干净）。

## 验证

- **新增测试**（`test_provider.py::
  test_claw_version_written_into_resource_and_absent_when_unset`）：
  - 配置 `claw_id="claw-123"` + `claw_version="1.9.0"` 构建 bundle，断言
    Resource attributes 两键齐备（`claw_id` 与 `claw_version` 键名下划线
    形式入 Resource）。
  - 再建未配置 claw_version 的 bundle，断言 `JIUWENCLAW_CLAW_VERSION not
    in attributes`——字段缺席而非空串占位。
  - 两段均经 `_shutdown_bundle` 清理，不泄漏全局 provider。
- **回归**：`tests/unit_tests/telemetry/test_provider.py` 44 passed /
  0 failed（含新用例；.venv）。
- **跨仓联调**：relay-claw 侧见 MR 6450 patch 自带测试；端到端需线上
  重启 relay 后核对回流样本 attributes 里 `claw_version` 是否齐备。

## 防错教训

- **跨仓契约要有单一权威键名**：`claw_version` 下划线形式是云端契约，
  任何一端自行改成 camelCase / `claw.version` 都会静默断链（OTEL_RESOURCE_
  ATTRIBUTES 解析按 `=` 切分，键名错则字段错位）。
- **「未配置」应缺席而非空串**：`claw_version is not None` 门控保证字段
  缺席语义；若写空串，云端无法区分「旧版本未上报」与「新版本空值」。
- **读取端通不等于链路通**：本仓读取端早已完备，但写入端缺环导致线上
  字段长期缺席——跨仓 env 契约必须两端各有测试 + 一次端到端样本核对。

## 遗留与后续

- 线上重启 relay（生效 MR 6450）后，抽查回流样本 Resource attributes 的
  `claw_version` 覆盖率。
- agent-core #3953（fix/trace-reflux，qwen3 修复）合入 dev-stable 后，
  jiuwenswarm 需再次 `uv lock --upgrade-package openjiuwen` 带入（本次
  lock 已升 dev-stable 当前 HEAD，见提交说明）。
