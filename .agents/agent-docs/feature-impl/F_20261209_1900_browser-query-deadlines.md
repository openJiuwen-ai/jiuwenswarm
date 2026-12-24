---
id: F_20261209_1900_browser-query-deadlines
type: F
author: ShowHsiang
author_email: xiangxiaoneng@h-partners.com
designs: []
design_note: 两仓按已确认方案直接实施，无独立设计文档。
title: 通过用户配置调整浏览器整任务时限
modules:
  - jiuwenswarm/common
  - jiuwenswarm/resources
files:
  - jiuwenswarm/common/tool_timeouts.py
  - jiuwenswarm/resources/config.yaml
path_time: '19:00'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261209_1900_browser-query-deadlines.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: browser-query-deadlines
path_date: '2026-12-09'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261209_1900_browser-query-deadlines.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 41b3ff09651999341022f873cceb56fc76392486
  migration_sha256: 291f40b89b75ff3edeb4e5df11817c04db3b3e0c2d910d00112e041a1d4c8f40
- migration_source: .agents/agent-docs/features/F_20261209_1900_browser-query-deadlines.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 41b3ff09651999341022f873cceb56fc76392486
  migration_sha256: 291f40b89b75ff3edeb4e5df11817c04db3b3e0c2d910d00112e041a1d4c8f40
migration_source: .agents/agent-docs/features/F_20261209_1900_browser-query-deadlines.md
migration_revision: c00546704a147e0364155407a446d2f5a50cdf01
migration_blob: 41b3ff09651999341022f873cceb56fc76392486
migration_sha256: 291f40b89b75ff3edeb4e5df11817c04db3b3e0c2d910d00112e041a1d4c8f40
---
# 决策与验证

自部署用户需要单独放宽浏览器任务的预算。复用 `react.subagents.browser_agent` 和现有配置转换，不修改进程环境、模型参数或其他子代理。模板用 null 表示继承 SDK 默认值；旧 SDK 可以运行未覆盖的配置，但不能静默接受不支持的显式设置。

[Agent Core #3604](https://github.com/openJiuwen-ai/agent-core/pull/3604) 合入后，本仓依赖与锁文件已对齐到[官方 GitCode 提交 906bf9ec5](https://gitcode.com/openJiuwen/agent-core/commit/906bf9ec59c256c1fc39befbf68c5a66b18d3341)。安装时不需要本地 SDK 或个人 fork。回归测试要求配置往返后由 SDK 实际读到 300/600 秒默认值及 900/1800 秒自定义值。

[用户示例](../../../docs/zh/extension/tool-call-timeouts.md) 与[时限规约](../specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md) 描述使用范围。回归见 `tests/unit_tests/common/test_tool_timeouts.py`：YAML 到 Spec 的往返、类型隔离、缺省与非法值。
