# 配置工具调用超时

在用户数据目录下的 `config/config.yaml`（默认 `~/.jiuwenswarm/config/config.yaml`）中只写需要调整的设置。修改后重建 agent 或重启服务。

```yaml
react:
  tool_call_timeouts:
    tools:
      free_search: 60
      my_tool: null
    mcp:
      example_server:
        long_query: 120
  subagents:
    general_agent:
      task_timeout_s: 600
      turn_timeout_s: 1800
    browser_agent:
      simple_task_timeout_s: 900
      complex_task_timeout_s: 1800
```

| 配置 | 实际效果 |
| --- | --- |
| `tools.free_search: 60` | 父 agent 和子 agent 每次调用 `free_search` 都最多执行 60 秒。 |
| `tools.my_tool: null` | 关闭该工具单独的时间限制，仍受框架兜底上限约束，默认 3600 秒。 |
| `mcp.example_server.long_query: 120` | 通信最多等 120 秒，框架外层最多等 132 秒。其余 12 秒用于清理和返回。 |
| `general_agent.task_timeout_s: 600` | 用 `task_tool` 调用该类型子 agent 时，整个子任务最多 600 秒。 |
| `general_agent.turn_timeout_s: 1800` | 用 `subagent_spawn` 创建该类型子 agent 后，每轮工作最多 1800 秒。 |
| `browser_agent.simple_task_timeout_s` / `complex_task_timeout_s` | 同一浏览器任务的总秒数，省略或填 `null` 分别使用 300 / 600 秒。上例为自部署模型调整到 15 / 30 分钟。 |

浏览器在首次派发时选定预算；启动、模型推理、工具执行以及等待续跑的间隔都计时。一次定向续跑只使用剩余时间，不会重新获得一份预算。显式设置的更短父任务期限或浏览器整体 `task_timeout_s` 仍然有效。提高这两个值不会更改单次模型请求、Playwright 动作或其他子代理的超时。

`tools` 下的名称是 `ToolCard.name`。MCP 使用配置中的服务名称和 MCP 原始工具名称，不需要加 `mcp_` 前缀。`general_agent` 对应运行时的 `general-purpose`；其他子 agent 按实际类型名称填写。

数值必须是有限正数，0、负数、无穷大均会在配置加载时报错。整个子任务的两个字段也支持 `null`，表示使用默认 3600 秒的框架兜底。省略字段则保留原值，不能把“没写”和“写了 null”混为一谈。

## 没有配置时保持什么行为

- 普通工具仍使用代码中 `ToolCard.call_timeout` 的值；没有特殊值时使用环境变量 `DEFAULT_TOOL_CALL_TIMEOUT`，默认 300 秒。
- 现有特殊值原样保留：`task_tool` 默认 720 秒，常驻子 agent 每轮默认 2400 秒；设计视频模型 1500 秒或 7200 秒，音乐模型 900 秒。原来声明不限单工具时间的工具改用 `call_timeout=None`。
- `generate_image`、`generate_video` 没有新增长超时，仍是原来的默认值。它们内部的网络请求、重试时间没有调整。
- 新版本 core 已把 MCP 调用预算传给通信层。本次继续这一行为：外层增加预算的 10%，最少 5 秒、最多 60 秒。普通默认预算 300 秒对应外层 330 秒；`None` 使用硬上限时不再额外加时间。直接调用 HTTP/SSE 客户端时仍保留原服务配置和默认通信规则。

## 转发工具和子 agent 怎么计时

`tool_call` 仅用于渐进式工具调用。例如 `tool_call(name="free_search", args={...})` 转发到 `free_search`。前者的外层时间取后者完整执行预算再加 10 秒，因此不会先被固定的 300 秒截断。

子 agent 内部每个工具都继承父 agent 的同一份配置。工具还受到子 agent 本轮剩余时间约束：本轮还剩 20 秒，即使工具设 60 秒，也会先由整轮超时结束。

`subagent_spawn` 只负责创建和提交，自己的默认超时仍是 300 秒。`subagent_wait` 等待已经启动的子 agent，默认等待 2400 秒；本次请求的 `timeout_ms` 被限制在 10000～3600000 毫秒，外层再加 10 秒。等待结束不会因此取消子 agent。

## 自定义工具的写法

```python
from openjiuwen.core.foundation.tool import ToolCard, tool

@tool(card=ToolCard(name="my_tool", description="查询数据", call_timeout=60))
async def my_tool() -> str:
    return "ok"
```

YAML 覆盖值优先于工具定义值；没有 YAML 时，显式 `call_timeout` 优先于兼容保留的旧 `properties["resilience"]["timeout_s"]`。超时配置在注册时应用到 agent 的卡片，不通过进程环境变量覆盖同名工具。
