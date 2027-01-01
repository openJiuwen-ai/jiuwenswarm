# MCP 示例：xizhao-case-api（纯标准库 stdio MCP 服务 → JiuwenSwarm 集群模式）

本示例演示如何用**零第三方依赖**的 Python 标准库脚本，把任意本地 REST 服务封装为 MCP（stdio）工具服务，在 `config/config.yaml` 的 `mcp.servers` 中挂载，然后在 Web UI **集群模式**（TeamLeader + Teammates）里由多个 Agent 自主规划、调用这些工具完成多步任务。

## 文件

| 文件 | 说明 |
|---|---|
| `connector.py` | REST 连接器（9 个标准动作 + 通用 `request`；双令牌鉴权、错误归一；仅标准库） |
| `connector_mcp.py` | MCP stdio 服务（JSON-RPC over stdio；10 个工具：`health` / `login` / `list_cases` / `case_overview` / `agent_chat` / `agent_run` / `reflect` / `add_todo` / `usage` / `request`） |
| `config.mcp.example.yaml` | 合并到 `config/config.yaml` 的 `mcp.servers` 配置示例 |

> 示例来自开源项目「犀照 · 刑侦全流程 AI 办案中枢」的真实适配层（被调服务是同一作者的本地办案系统，示例数据为脱敏演示数据）。

## 1. 配置 `mcp.servers`

把 `config.mcp.example.yaml` 里的片段合并进你本机的 `~/.jiuwenswarm/config/config.yaml`，把 `command` / `args` / `cwd` 改为你本机的 Python（3.9+）和本目录 `connector_mcp.py` 的绝对路径，按需填写 `env` 中的服务地址与令牌。

**Windows 下务必保留 UTF-8 环境变量**（或在 `args` 中加 `-X utf8`）：

```yaml
env:
  PYTHONIOENCODING: "utf-8"
  PYTHONUTF8: "1"
```

原因：MCP 客户端按 UTF-8 严格解码子进程 stdout，而 Windows 下 Python 子进程 stdout 管道默认是系统代码页（GBK/CP936）。服务端只要输出中文，就会触发 `UnicodeDecodeError`，表现是服务连接失败（`mcp server add failed ... Cancelled via cancel scope`）。服务端自身也调用了 `sys.stdout.reconfigure(encoding="utf-8")` 作为双保险。

## 2. 启动并验证

```bash
pip install workswarm          # Python 3.11+
jiuwenswarm-init               # 初始化 ~/.jiuwenswarm
jiuwenswarm-start all          # Web UI http://localhost:5173；AgentServer 18092 / WebChannel 19000 / Gateway 19001
```

- 启动日志中应能看到 `xizhao-case-api` 注册成功、10 个工具可见；
- 打开 http://localhost:5173 → 新建任务 → 模式切换为 **集群模式** → 输入任务指令，例如：

  > 请调用 xizhao-case-api 工具读取办案系统中指定案件的真实数据，然后按六个维度（程序、证据、期限、文书、一致性、七何要素）分维度给出主要问题、风险清单与补正建议，并注明仅作办案辅助、须人工复核。

- 实测（`workswarm==0.2.10`，Windows 11 + Python 3.12，真实后端）：TeamLeader 自动组建 **7 名成员**、拆 **7 个任务**（数据底稿 → 五维并行审查 → 汇总），**7/7 完成（约 8 分钟）**；日志 `Executing tool` 共 234 次，其中真实 MCP 工具调用 **19 次**；最终产出约 67 KB 的六维审查报告。

## 3. 改造为你自己的 REST 服务

1. `connector.py`：修改类内动作（对应你服务的 URL 路径 / 参数 / 鉴权头）；可用 `python connector.py --self-test` 做离线 mock 自测；
2. `connector_mcp.py`：修改顶部 `TOOLS` 列表（`name` / `description` / `inputSchema`）与 `main()` 中 `tools/call` 的 `invoke` 分发；
3. 重新启动 `jiuwenswarm-start all`（或使用 `/mcp reload`）即可加载新工具。

## 4. 常见问题

- **连接失败 `Cancelled via cancel scope` / 日志出现 `UnicodeDecodeError`**：见上文 Windows UTF-8 编码说明；
- **工具列表为空**：检查 `transport: stdio`、`command` 是否可执行、`args` 里的脚本路径是否为绝对路径；
- **MCP 调用超时**：连接器内部每次 HTTP 请求默认 30s 超时（`XizhaoCaseConnector(timeout=...)`）；`mcp.servers[].timeout_s`（示例 60s）是 MCP 客户端等待工具调用的超时，可按需调大。

---

## English summary

A dependency-free Python stdlib stdio MCP server wrapping a local REST service (10 tools), plus a copy-ready `mcp.servers` configuration snippet. On Windows, set `PYTHONIOENCODING=utf-8` and `PYTHONUTF8=1` in `mcp.servers[].env` (or pass `-X utf8` in `args`); otherwise the MCP client fails with `UnicodeDecodeError` because Python subprocess stdout defaults to the system code page (GBK/CP936). Verified end-to-end in `workswarm==0.2.10` Web UI cluster mode: a TeamLeader spawned 7 teammates, ran 7 tasks to completion with 19 real MCP calls, and produced a ~67 KB report.
