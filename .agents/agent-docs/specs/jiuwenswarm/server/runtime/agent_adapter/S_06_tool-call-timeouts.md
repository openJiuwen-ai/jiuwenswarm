---
id: S_06_tool-call-timeouts
title: 单工具与子任务超时配置
type: S
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents/harness/code
files:
  - jiuwenswarm/common/tool_timeouts.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/agents/harness/code/spec.py
---

# 配置契约

- `~/.jiuwenswarm/config/config.yaml` 的 `react.tool_call_timeouts.tools` 按 ToolCard.name 覆盖，`react.tool_call_timeouts.mcp` 按服务名和原始工具名覆盖。值是有限正数或 null，启动构建 agent 时验证。
- 直接 DeepAgent 装配、重配置和 Code DeepAgentSpec 都使用 `deep_agent_timeout_kwargs` 转换。配置不写入环境变量，不在工具模块导入时读取。
- `react.subagents.<类型>.task_timeout_s/turn_timeout_s` 分别控制同步子任务、常驻子 agent 每轮工作；general_agent 转换为 general-purpose，其他名称保持原样。省略字段保留 core 默认值，null 使用 core 硬上限。
- 父子 agent 使用同一份工具覆盖配置。普通默认工具不新增显式 YAML 值；已有特殊超时原样迁移到 ToolCard.call_timeout。
- 仅 `react.subagents.browser_agent` 读取 `simple_task_timeout_s` 和 `complex_task_timeout_s`。有限正数按秒传入 SDK，省略或 null 使用 SDK 的 300/600 秒默认值。首次调用与定向续跑共享截止时间，不改变其他子代理或单工具时限。旧 SDK 不支持显式配置时提示升级。
- MCP 沿用 core 的通信预算加清理余量规则，120 秒通信对应 132 秒外层；HTTP/SSE 补丁的直接客户端默认规则不变。
- 配置示例：浏览器任务的共享时限见[浏览器指南第 5 节](../../../../../../../docs/zh/浏览器.md#5-配置)；通用工具、MCP 和其他子代理的超时见[工具调用超时](../../../../../../../docs/zh/extension/tool-call-timeouts.md)。
- 验证：`tests/unit_tests/common/test_tool_timeouts.py` 和 `tests/unit_tests/agents/harness/code/test_code_deep_agent_spec.py`。
