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
---
# 决策与验证

自部署用户需要单独放宽浏览器任务的预算。复用 `react.subagents.browser_agent` 和现有配置转换，不修改进程环境、模型参数或其他子代理。模板用 null 表示继承 SDK 默认值；旧 SDK 可以运行未覆盖的配置，但不能静默接受不支持的显式设置。

[Agent Core #3604](https://github.com/openJiuwen-ai/agent-core/pull/3604) 合入后，本仓依赖与锁文件已对齐到[官方 GitCode 提交 906bf9ec5](https://gitcode.com/openJiuwen/agent-core/commit/906bf9ec59c256c1fc39befbf68c5a66b18d3341)。安装时不需要本地 SDK 或个人 fork。回归测试要求配置往返后由 SDK 实际读到 300/600 秒默认值及 900/1800 秒自定义值。

自部署模型的配置示例和续跑计时规则见[浏览器指南第 5 节](../../../docs/zh/浏览器.md#5-配置)，配置契约见[时限规约](../specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md)。回归见 `tests/unit_tests/common/test_tool_timeouts.py`：YAML 到 Spec 的往返、类型隔离、缺省与非法值。
