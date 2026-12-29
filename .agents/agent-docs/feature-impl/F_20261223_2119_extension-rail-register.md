---
id: F_20261223_2119_extension-rail-register
title: 扩展事件 rail.register 宿主接入与文档同步归档
type: F
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - extension-runtime
  - agent-harness
  - work-agent
  - code-agent
  - team-agent
files:
  - jiuwenswarm/agents/swarm/registry.py
  - jiuwenswarm/agents/swarm/config_specs.py
  - jiuwenswarm/agents/harness/code/spec.py
  - jiuwenswarm/server/runtime/agent_adapter/rail_registration.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agents/swarm/test_rail_registration.py
  - docs/zh/extension/1.【概览】OpenJiuwen 扩展性概览.md
  - docs/zh/extension/3.【事件】使用事件响应宿主流程.md
  - docs/zh/extension/7.【API文档完整版】OpenJiuwen 扩展参考.md
  - docs/zh/extension/8.【API文档索引快查】OpenJiuwen 扩展 API 索引.md
designs:
  - D-20261222-1956-extension-rail-register
design_note: 跨仓设计方案位于仓外 Obsidian（D:\wiki\extension\Term-2-feature-skill-and-rail\D-20261222-1956-extension-rail-register.md）；Core 契约与 DeepAgent 钩子归档见 agent-core 的 F_20261223_2119_extension-rail-register。
---

# 扩展事件 rail.register 宿主接入与文档同步归档

## 关联依据

- rail.register 的事件契约与装配钩子见 [agent-core 实施记录](https://gitcode.com/openJiuwen/agent-core/blob/d9b35d900264495db0c601b8b82a5255ada13c99/.agents/agent-docs/feature-impl/F_20261223_2119_extension-rail-register.md)。
- 设计：`D-20261222-1956-extension-rail-register`（仓外 Obsidian：`D:\wiki\extension\Term-2-feature-skill-and-rail\D-20261222-1956-extension-rail-register.md`）。
- 分支：`feat/extension-swarm-rail-v2`（基于 `origin/develop` `d1ac5f597e`）；联调本地 `agent-core` `feat/extension-core-rail-v2`。
- 日期：2026-12-23。
- 实际实施范围：新增 `supports_rail_registration_event()` 完整能力探测与 `rail_registration.py` 归一化 helper，将 `work`、`code`、`team` 三条主 Agent 装配路径接入 `rail.register`，并同步 `docs/zh/extension/` 文档与定向测试。

## 实际实现与开发决策

1. **能力探测（`jiuwenswarm/agents/swarm/registry.py`）**：新增 `RAIL_REGISTRATION_MODE = "event"` 与 `supports_rail_registration_event()`，联合校验 `DeepAgentSpec` / `DeepAgentConfig` 字段、`rail_register` 模块契约符号、`DeepAgent` 钩子与 `ExtensionEventBus.trigger(..., trigger_context=...)` 签名，确保旧版 `agent-core` 下自动退回无事件路径。
2. **共享 helper（`jiuwenswarm/server/runtime/agent_adapter/rail_registration.py`）**：统一提供 `resolve_rail_profile()`（归一化到 `work` / `code` / `team` / `team_code` / `design`，复用 `agent_gateway.common.mode_matrix` 常量）、`build_rail_registration_meta()` 与 `resolve_rail_registration_bus()`（统一处理 `eval` 跳过与探测门控）。
3. **三条主路径接入**：
   - `team`（`jiuwenswarm/agents/swarm/config_specs.py`）：非 `eval` 且探测通过时写入 `rail_registration_mode` 与 `rail_registration_meta`（复用 `assembly.py` 既有 `extension_bus` 传递）；
   - `code`（`jiuwenswarm/agents/harness/code/spec.py`）：非 `eval` 且探测通过时注入 `context.extension_bus` 与 `rail_event_kwargs`，冷启动与热重载均经 `DeepAgentSpec` + `ensure_initialized()` 自然触发 `init` / `reload`；
   - `work`（`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`）：冷启动向 `create_deep_agent` 透传 `extension_bus` 与 `rail_registration_*`；热重载在 `configure(deep_cfg)` + `_drop_pending_progressive_tool_rail()` 后显式调用 `await self._instance.apply_pending_rails_for_reload()`。
4. **文档同步**：更新 `docs/zh/extension/` 下 1、3、7、8 四篇文档（`docs/en/extension/` 当前仅含 `BuiltInSystemPlugins.md`，无 1/3/7/8 对应英文文档）。

## 与设计的偏差

- `docs/en/extension/` 中无 1/3/7/8 对应英文文档，本次仅更新中文扩展文档。
- 实际测试在 Windows 沙箱下受 `CreateJunction` `WinError 5` 限制，使用 `--noconftest` 与独立 `JIUWENSWARM_DATA_DIR` 执行。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-23 / `V-09 ~ V-12`、能力探测、`profile` 映射 | `jiuwenclaw` `feat/extension-swarm-rail-v2` + 本地 `agent-core` `feat/extension-core-rail-v2`，Python 3.14.9，pytest 9.2.0 | `pytest tests/unit_tests/agents/swarm/test_rail_registration.py -v --no-cov --noconftest --basetemp=<scratch>` | `21 passed in 21.02s` | 未跑完整 `JiuWenSwarmDeepAdapter` / `JiuwenSwarmCodeAdapter` `create_instance()` + `reload_agent_config()` 真实集成与跨事件循环实测 |

## 验证结论

- 已证明范围：本地 v2 `agent-core` 能力探测通过、缺失钩子时降级返回 `False`、全部 14 种模式映射、`eval` 跳过、`DeepAgentSpec` 元信息与 `BuildContext.role` 透传、`PermissionRailGroup.verify()` 与新增扩展 Rail 共存。
- 已知遗留：带主 loop 对象的 USER Handler 在 `work` `_PersistentAgentEventLoop` / `code` 线程池下的跨事件循环表现、以及完整适配器级 `create_instance()` + `reload_agent_config()`（含 `install_session_input_guard(reload=True)`）端到端测试待补跑。
