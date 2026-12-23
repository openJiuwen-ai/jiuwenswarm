---
id: F_20261204_1150_tool-call-timeout
title: Swarm 单工具超时配置接入
type: F
author: lizhiyuan
modules:
  - jiuwenswarm/common
  - jiuwenswarm/agents/harness
  - jiuwenswarm/server/runtime
  - jiuwenswarm/resources/agent/workspace/plugins/agent_groups/designer
files:
  - jiuwenswarm/common/tool_timeouts.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/agents/harness/code/spec.py
  - jiuwenswarm/server/runtime/designer/node_agent.py
designs: []
design_note: 依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。
path_time: '11:50'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261204_1150_tool-call-timeout.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: tool-call-timeout
path_date: '2026-12-04'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261204_1150_tool-call-timeout.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 8a841f207a7ae6fd16e9aa41ab66a09e1461ef8f
  migration_sha256: 31b1fdeb1514f30e6e4046cc5c386100b6c5b68b660630d99ff6c8ff87b6d199
- migration_source: .agents/agent-docs/features/F_20261204_1150_tool-call-timeout.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 8a841f207a7ae6fd16e9aa41ab66a09e1461ef8f
  migration_sha256: 31b1fdeb1514f30e6e4046cc5c386100b6c5b68b660630d99ff6c8ff87b6d199
migration_source: .agents/agent-docs/features/F_20261204_1150_tool-call-timeout.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 8a841f207a7ae6fd16e9aa41ab66a09e1461ef8f
migration_sha256: 31b1fdeb1514f30e6e4046cc5c386100b6c5b68b660630d99ff6c8ff87b6d199
---

# 实施记录

2026-12-04。本记录维护该特性进度与验证；当前契约见 [S_06](../specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md)。

只读取用户显式填写的超时项并传入 core。直接 DeepAdapter 和 Code Spec 共用转换，general_agent 映射到 general-purpose。YAML 不写入环境变量，普通工具不补写默认值；Designer / Symphony 原有数值和 None 声明迁移到新字段。配置说明见 [使用文档](../../../docs/zh/extension/tool-call-timeouts.md)。

经用户确认的差异：ToolCard 数值严格大于 0，None 表示只保留硬上限；MCP 保留最新 core 的 10%（最少 5、最多 60 秒）清理余量，不采用桌面旧稿的通信减 10 秒。框架默认与已有特殊值不延长。

## 验证与边界

使用本地 agent-core 工作区和 Swarm Python 3.12 环境：58 项通过，覆盖配置加载、Code Spec、Designer 既有行为、MCP 补丁和配置模板兼容性。执行入口为 `test_tool_timeouts.py`、`test_code_deep_agent_spec.py`、`test_designer_node_tools.py`、`test_call_timeout_patch.py`、`test_config_template_key_coverage.py`、`test_config_open_ended_maps.py`；使用项目的 asyncio auto 模式。真实模型和外部 MCP 服务未联调。

初次实施时，Swarm 的本地路径依赖仅用于用户测试，pyproject.toml 未进入提交；后续正式依赖更新见下节。未改旧未跟踪设计和其他用户文档。

## 2026-12-08：合入 core 后的依赖与回归适配

依据用户确认，pyproject.toml 和 uv.lock 固定 agent-core 到 `786194219701c7947e82c0cd449bb9f20d690bd2`；保持上游的包版本 `0.1.22` 和其他依赖不变，`uv lock --check` 通过。

- Symphony 原先只识别旧超时提示，无法将新版 `execution failed: timed out` 转为图谱构建超时结果。现兼容两种格式，保持超时后终止本轮、不重试的既有行为；回归同时检查原因、超时秒数、禁止重试及最终展示结果。
- `tool_call` 已按目标工具的完整预算加 10 秒清理余量执行。并发清理测试改为给目标工具设置 `call_timeout=0.1`，等待外层真实超时取消排队中的校验，并继续检查其他调用完成、路由状态和文件锁释放；不再依赖包装工具的旧 1 秒配置。

验证环境为 Windows / Python 3.12，测试加载上述 Git 提交的 core 源码，未使用本地 editable core。对照基线为 Swarm `f0c608d625d3086f0a91777581a2bb1b60e7884a` 与 core `cbd31069173ffd732b993f2d605127f35cdf63df`。

| 验证范围 | 结果 |
| --- | --- |
| 用户 HTML 报告的 66 个失败用例，修复前 | 53 通过、10 跳过、3 失败；基线为 56 通过、10 跳过 |
| 同一批 66 个用例，修复后 | 56 通过、10 跳过；跳过项是上游已标记的 MoA 适配用例 |
| 上述用例加 Symphony、并发清理及原有 6 个超时配置测试文件等扩展范围 | 158 通过、11 跳过、1 个既存失败 |

扩展范围中的 `test_queued_guard_reads_new_content_instead_of_reusing_previous_success` 在 Windows 上因文本换行导致文件大小由 44 变为 48 字节；独立运行基线同样失败，按用户要求不修改。额外跳过项依赖 Linux 的僵尸进程状态。未运行全仓 UT、真实模型或外部 MCP 联调。

本地验证记录位于 `.pytest_cache/core-pin-{baseline,current,verified}.xml`，额外失败的基线结果为 `.pytest_cache/core-pin-extra-baseline.xml`，均不提交。候选使用 `pytest` 的 `--asyncio-mode=auto`，覆盖报告节点以及 `test_agentserver_regressions_2.py`、`test_skillpack_inventory_guard_concurrency.py`、`test_symphony_orchestration_interactions.py` 和上节列出的 6 个测试文件。后续更新 core 或相关生命周期代码时需重新验证。

## 2026-12-08：非字典 subagents 配置的检视修复

已 rebase 到 Swarm `997a3d4fe`，无冲突，core 仍固定为 `786194219701c7947e82c0cd449bb9f20d690bd2`。检视意见成立：非空列表、字符串、布尔值和数字会在 `.items()` 处抛出 `AttributeError`。转换函数现对齐 Code Spec 和 DeepAdapter 的既有容错方式，将非字典 `react.subagents` 视为空配置；不影响正常工具超时覆盖，也不放宽字典内超时值的校验。

新增参数化用例覆盖 None、空列表、非空列表、字符串、布尔值和数字，修复前为 4 失败、2 通过。修复后，在上述 core 源码和 Windows / Python 3.12 环境下，上节的 6 个超时配置测试文件，加 Symphony 外层超时及 tool_call 并发生命周期用例，共 69 项通过。使用 `pytest --asyncio-mode=auto`，记录为 `.pytest_cache/subagents-type-verified.xml`，不提交测试产物；未重跑全仓 UT。
