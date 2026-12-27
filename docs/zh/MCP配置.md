# MCP 服务配置

JiuwenSwarm 支持通过 MCP（Model Context Protocol）接入外部工具服务。MCP 使 Agent 可以调用由第三方提供的工具，扩展能力范围。

---

## 两种 MCP 使用场景

| 场景 | 配置方式 | 说明 |
|------|---------|------|
| **浏览器运行时 MCP** | 环境变量（`.env`） | Playwright 浏览器自动化的 MCP 封装，详见 [浏览器工具](浏览器.md) |
| **通用 MCP Server** | `config.yaml` → `mcp.servers` | 接入任意 MCP 服务（stdio / sse / streamable-http），本文档重点 |

---

## 配置 MCP Server

在 `config/config.yaml` 中添加 MCP 服务：

```yaml
mcp:
  servers:
    - name: my-local-tool
      enabled: true
      transport: stdio
      command: python
      args: ["path/to/server.py", "--transport", "stdio"]
      cwd: .
      env:
        LOG_LEVEL: INFO

    - name: remote-api
      enabled: false
      transport: sse
      url: http://127.0.0.1:9000/sse
      headers:
        Authorization: Bearer your-token-here
      timeout_s: 30

    - name: remote-streamable
      enabled: true
      transport: streamable-http
      url: http://127.0.0.1:8000/mcp
      timeout_s: 60
```

---

## 字段说明

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `name` | string | 是 | 服务标识，需全局唯一 |
| `enabled` | bool | 是 | 是否启用该服务 |
| `transport` | string | 是 | 可选 `stdio`、`sse`、`streamable-http`。`http` 是 `streamable-http` 的别名，不改变 URL 的协议。 |
| `command` | string | stdio 时必填 | 启动命令（如 `python`、`npx`） |
| `args` | list | 否 | 命令参数列表 |
| `cwd` | string | 否 | 工作目录 |
| `env` | map | 否 | 传给子进程的环境变量 |
| `url` | string | sse/streamable-http 时必填 | 服务端地址 |
| `headers` | map | 否 | 请求头（如 Authorization） |
| `timeout_s` | int | 否 | 请求超时秒数 |
| `server_tls_verify` | bool | 否 | 是否校验此 MCP 服务端的 HTTPS 证书，默认 `true`。显式设为 `false` 后，客户端无法验证对端身份。此设置适用于 SSE 和 Streamable HTTP 的探活、工具调用和重连。动态 token 端点仍由 `ssl_verify` 单独控制。 |

AgentOS 默认使用 AgentServer 所在系统的信任库校验 MCP 服务端证书。容器部署时，请将企业根 CA 安装到 AgentServer 容器的信任库中，并确保服务端提供完整的中间证书链。个人版沿用 HTTPX 和 MCP SDK 的默认证书策略。两种环境都可以通过 `server_tls_verify: false` 单独关闭某个服务的校验。

---

## 传输协议对比

| 协议 | 适用场景 | 说明 |
|------|---------|------|
| **stdio** | 本地工具服务 | Agent 启动子进程，通过标准输入/输出通信。适合本地 Python/Node 脚本 |
| **sse** | 远程 HTTP 服务 | Server-Sent Events 协议。适合已有 HTTP 服务端 |
| **streamable-http** | 远程 HTTP 服务（推荐） | 基于 HTTP 的流式协议，性能优于 SSE。推荐远程服务使用 |

---

## Agent 侧管理命令

在对话中使用 `/mcp` 命令管理 MCP 服务：

```
/mcp list              # 列出已配置的 MCP 服务及状态
/mcp reload            # 重新加载所有 MCP 服务
/mcp enable <name>     # 启用指定服务
/mcp disable <name>    # 禁用指定服务
```

---

## CLI 连接器授权

在连接器广场、详情页或扩展依赖流程中连接飞书、钉钉等 CLI 连接器时，授权弹窗会自动等待授权结果。

- 后端提供授权地址时，每轮连接或显式重试中，每个授权步骤的同一地址自动打开一次。页面状态刷新或切换语言时，当前等待继续复用。
- CLI 已自行打开浏览器时，弹窗直接等待授权完成。
- 如果浏览器拦截了自动开窗，可点击“打开授权页面”手动打开。等待失败后，可点击“重试”重新打开当前授权地址并等待授权。
- 多步授权会按返回的步骤继续。后端返回同一步骤仍需授权时，会继续发起下一次等待。点击“取消连接”会通知后端结束当前连接流程。

---

## MCP Apps 与 Agent 交互

支持 MCP Apps 的服务可在 Web 对话的工具结果中展示交互界面，无需增加单独的 MCP 连接配置。

- App 请求发送文本消息时，宿主会展示消息正文，只有用户点击“发送”后才进入正常聊天流程；取消不会发送。会话正在处理任务或队列暂停时，不接受 App 发起的新消息。
- App 可以更新当前界面的模型上下文，例如地图选中的位置或预算表里的数值。每个已挂载 App 实例只保留最新状态，在该会话下一次普通聊天发送时附带；这不会自动触发模型调用，也不会替换用户输入。
- 同一个 UI 资源可以被多个工具调用复用，但它们的实例状态独立，按会话隔离；界面卸载即清理，不作为持久化会话数据恢复。
- 上下文仅支持文本和 JSON 对象：单实例最多 32 KiB、每会话总计最多 64 KiB，JSON 深度最多 16。后端再次校验，并将其标记为不可信应用状态，而不是用户授权或系统指令。
- App 直接调用 MCP 工具仍需用户批准；服务声明的只读属性仅作为提示，不能绕过批准。

---

## 浏览器 MCP 运行时

浏览器自动化使用独立的 MCP 运行时配置，通过环境变量控制：

| 环境变量 | 说明 | 默认值 |
|----------|------|--------|
| `BROWSER_RUNTIME_MCP_ENABLED` | 是否启用浏览器 MCP 运行时 | `1` |
| `BROWSER_RUNTIME_MCP_CLIENT_TYPE` | 客户端类型：`streamable-http` / `sse` / `stdio` | `streamable-http` |
| `BROWSER_RUNTIME_MCP_SERVER_PATH` | MCP 服务地址 | `http://127.0.0.1:8940/mcp` |
| `BROWSER_RUNTIME_MCP_TIMEOUT_S` | 超时秒数 | `300` |
| `BROWSER_RUNTIME_MCP_HOST` | 本地包装器主机 | `127.0.0.1` |
| `BROWSER_RUNTIME_MCP_PORT` | 本地包装器端口 | `8940` |

详见 [浏览器工具](浏览器.md)。

---

## 环境变量

| 变量 | 说明 |
|------|------|
| `BROWSER_RUNTIME_MCP_ENABLED` | 启用/禁用浏览器 MCP 运行时 |
| `BROWSER_RUNTIME_MCP_CLIENT_TYPE` | 浏览器 MCP 客户端类型 |
| `BROWSER_RUNTIME_MCP_SERVER_PATH` | 浏览器 MCP 服务地址 |
| `BROWSER_RUNTIME_MCP_TIMEOUT_S` | 浏览器 MCP 超时 |

---

## 详见

- [浏览器工具](浏览器.md) — 浏览器 MCP 运行时详细配置
- [配置说明](配置信息.md) — 完整配置参考
---

## 返回导航

- [返回文档首页](../README.md)
- [返回项目首页](../../README_CN.md)
