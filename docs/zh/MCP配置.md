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
| `transport` | string | 是 | 传输协议：`stdio`、`sse`、`streamable-http` |
| `command` | string | stdio 时必填 | 启动命令，仅允许 `node` / `python`、`pythonw`（可带版本号，如 `python3.11`）/ `npx` / `uvx`（含 `.exe/.cmd/.bat` 后缀与绝对路径） |
| `args` | list | 否 | 命令参数列表；禁止 `-e` / `--eval` / `-c` / `--command` / `-i` 及 `-e=` / `--eval=` / `-c=` / `--command=` 前缀（内联执行代码） |
| `cwd` | string | 否 | 工作目录 |
| `env` | map | 否 | 传给子进程的环境变量（明文写入配置文件，勿直接填密钥） |
| `url` | string | sse/streamable-http 时必填 | 服务端地址 |
| `headers` | map | 否 | 请求头（如 Authorization） |
| `timeout_s` | number | 否 | 工具调用超时秒数，stdio 与远程通用；正数（整数或小数），`0`、负数、布尔与字符串会被忽略，缺省 30s |

---

## 传输协议对比

| 协议 | 适用场景 | 说明 |
|------|---------|------|
| **stdio** | 本地工具服务 | Agent 启动子进程，通过标准输入/输出通信。适合本地 Python/Node 脚本 |
| **sse** | 远程 HTTP 服务 | Server-Sent Events 协议。适合已有 HTTP 服务端 |
| **streamable-http** | 远程 HTTP 服务（推荐） | 基于 HTTP 的流式协议，性能优于 SSE。推荐远程服务使用 |

---

## stdio 准入限制

后端对 stdio 形态的 MCP 配置做权威校验（配置写盘与注册路径共用同一套规则）：

| 限制 | 规则 | 违反结果 |
|------|------|----------|
| 命令白名单 | 仅 `node`、`python` / `pythonw`（可带版本号，如 `python3.11`）及其 `.exe/.cmd/.bat`、`npx`、`uvx`；支持绝对路径 | 拒绝写入配置（`ValueError` / `MCP_BAD_REQUEST`） |
| 危险参数 | `args` 禁止 `-e` / `--eval` / `-c` / `--command` / `-i` 及 `-e=` / `--eval=` / `-c=` / `--command=` 前缀 | 同上 |
| 企业版 | stdio 一律拒绝 | `MCP_FORBIDDEN` |

被拒绝的配置不会写入 `config.yaml`、不会触发 reload，也不会拉起子进程；`config.yaml` 中已存在的非白名单 stdio 条目在注册阶段会被跳过并记录告警。

## `timeout_s` 说明

| 项 | 说明 |
|------|------|
| 适用形态 | stdio 与远程 `sse` / `streamable-http` 均支持 |
| 取值 | 正数秒（整数或小数）；`0`、负数、布尔与字符串会被丢弃 |
| 生效位置 | 写入 `config.yaml` 条目，并应用到 MCP 客户端工具调用超时 |
| 缺省 | 不填则不写该字段，按既有默认（30s）执行 |

> `env` 以明文写入 `config.yaml`：请勿直接填写密钥，改用部署注入或 `${VAR}` 占位。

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

## MCP Apps 与 Agent 交互

支持 MCP Apps 的服务可在 Web 对话的工具结果中展示交互界面，无需增加单独的 MCP 连接配置。

- App 请求发送文本消息时，宿主会展示消息正文，只有用户点击“发送”后才进入正常聊天流程；取消不会发送。会话正在处理任务或队列暂停时，不接受 App 发起的新消息。
- App 可以更新当前界面的模型上下文，例如地图选中的位置或预算表里的数值。每个已挂载 App 实例只保留最新状态，在该会话下一次普通聊天发送时附带；这不会自动触发模型调用，也不会替换用户输入。
- 同一个 UI 资源可以被多个工具调用复用，但它们的实例状态独立，按会话隔离；界面卸载即清理，不作为持久化会话数据恢复。
- 上下文仅支持文本和 JSON 对象：单实例最多 32 KiB、每会话总计最多 64 KiB，JSON 深度最多 16（前端限额）。上下文随消息附带后，当前版本后端尚未消费该上下文，也未执行不可信标注（已知限制，待后续版本落地）；它不代表用户授权或系统指令。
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
