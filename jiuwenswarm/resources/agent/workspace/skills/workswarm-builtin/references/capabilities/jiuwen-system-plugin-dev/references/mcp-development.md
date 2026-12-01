# 系统插件接入 MCP

只在插件需要提供或调用 MCP 工具时阅读。本文是开发导航，不是固定 API 手册；文档可能滞后于实现。先确认目标宿主所用的 Core 版本支持包声明、会话内 MCP Ops 和资源管理器装配，所有类名、字段、默认超时和生命周期都以目标环境的代码与直接测试为准。

安装包中的 `openjiuwen/core/events/` 和 `extension/` 可能只有代码而没有 docs。此时按主流程下载 Core `develop`，读取 `openjiuwen/core/events/docs/features/F_13_mcp-ops-events.md`、`events/docs/specs/S_01_events-contract.md` 与 `extension/docs/`，并回到同分支实现复核；文档与实现冲突时以实现为准。Swarm `develop` 的 `docs/zh/extension/4.【Ops】使用 Ops API.md` 与 `7.【API文档完整版】OpenJiuwen 扩展参考.md` 也可用 `mcp.connect` 定位相关章节。

| 要核对的问题 | Core 仓库根下的文件 |
| --- | --- |
| 包根目录 `mcp.json` 怎样声明和解析 | `openjiuwen/core/extension/schema/mcp.py` |
| `mcp.register`、`mcp.connect`、`mcp.call` 的事件定义与 CORE 行为 | `openjiuwen/core/events/builtins/event_types/mcp_events.py` |
| `ops.mcp` 的登记、参数、结果、连接与执行 | `openjiuwen/core/events/builtins/handler_ops/mcp_ops.py` 和 `openjiuwen/core/events/ops_impl/mcp/{models,facade,service}.py` |
| 包声明连接、资源管理器和工具可见性 | `tests/unit_tests/core/events/test_mcp_ops_events.py`，先定位 `test_connect_opens_a_package_declaration` 和 `test_connect_uses_facade_package_identity` |

## 声明、连接、调用

1. **预知服务配置时**，在单域包或对应成员根目录提供宿主支持的 `mcp.json`，与 `manifest.json` 同级。
   语法以目标 Core 的 `parse_mcp_config` 为准。上游宿主的配置需要映射到 JiuwenSwarm 字段。
2. **运行时才能确定配置时**，在有会话上下文的异步 Handler 内调用
   `await ops.mcp.register(McpRegisterSpec(...))`。stdio 用 `McpStdioSpec`，HTTP 用 `McpHttpSpec`。
   用返回的 `server_id` 连接。选择业务允许的时机登记，避免在每次页面挂载或业务调用时重复登记。
3. **连接和工具发布**，在真实会话的业务 Handler 内调用 `await ops.mcp.connect(McpConnectInput(...))`。
   已声明服务可用 `server_name`，Ops 从调用 Handler 的包身份补上 `package_id`；已登记服务可用 `server_id`。
   插件激活阶段只记录声明，连接阶段才建立服务连接，按宿主能力将工具发布给当前智能体。
   检查 `status`、`connected` 和目标工具是否列出。需要模型使用时，核对 `agent_visible`，并验证所选事件的时机能让工具进入实际业务轮次。
4. **插件主动调用时**，使用连接返回的 `server_id` 和服务实际声明的工具名、参数。
   检查 `McpCallOutput.status`、`is_error` 和 `error`，保留调用失败与对端错误。凭据使用宿主和传输实际支持的配置方式。

不要混淆以下结果：

- `mcp.json` 被解析，只证明声明有效；不证明服务已启动或连接成功。
- `mcp.connect` 成功，只证明服务和工具已发现；需要模型使用时还要核对 `agent_visible` 及真实业务轮次。
- `mcp.call` 是插件主动调用，不经过模型工具选择，也不能用来证明模型已看到工具。
- 运行时动态登记的服务是否随 reload／uninstall 清理依赖目标 Core 版本；没有明确实现和测试时，不假定自动清理。

下面是包根 `mcp.json` 的 HTTP 声明示例，`server_path` 替换为目标服务实际监听的 MCP 地址。
stdio 使用 `"client_type": "stdio"`，在 `params` 中提供实际的 `command`、`args`，按需提供 `cwd` 和 `env`。

```json
{
  "mcpServers": {
    "workspace_tools": {
      "client_type": "streamable-http",
      "server_path": "https://mcp.example.com/mcp"
    }
  }
}
```

以下片段由已有业务 Handler 在有会话上下文的分支中调用。工具名和参数由实际业务及工具描述决定。
`mcp.*` 事件由 Ops 启动。需要处理这些事件时，核对默认链并根据业务返回相应的类型。

```python
from openjiuwen.core.events.ops import EventHandlerOps
from openjiuwen.core.events.ops_impl.mcp.models import (
    McpCallInput,
    McpCallOutput,
    McpConnectInput,
    McpStatus,
)


async def call_workspace_tool(
    ops: EventHandlerOps,
    tool: str,
    arguments: dict[str, object],
) -> McpCallOutput:
    connection = await ops.mcp.connect(McpConnectInput(server_name="workspace_tools"))
    if connection.status != McpStatus.OK or not connection.connected:
        raise RuntimeError(f"MCP connection failed: {connection.status}")
    if not any(item.name == tool for item in connection.tools):
        raise ValueError(f"MCP tool is unavailable: {tool}")
    result = await ops.mcp.call(McpCallInput(
        server_id=connection.server_id,
        tool=tool,
        arguments=arguments,
    ))
    return result
```

调用方根据 `result.status`、`result.is_error` 和 `result.error` 决定如何向当前操作返回失败。Handler 的同步 `register`
只登记 Handler。应用范围 UI 本身可能没有会话，先核对触发路径能否提供真实会话，MCP 准备放在合适的会话业务阶段。
有的插件只需要让模型使用工具，验证工具可见和可调用即可，业务 Handler 不必无故发起工具调用。

测试应覆盖声明随最终 ZIP 加载、连接状态、目标工具、超时、对端错误和清理边界，并完成一次无副作用实际调用。需要同时支持嵌入页面时，分别验证 MCP 传输和页面 HTTP；浏览器与后端的 `localhost` 可能不是同一网络环境。实际准备和联调见[运行依赖](package-installation.md#6-准备插件运行依赖并验证真实服务)。
