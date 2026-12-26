# 连接器安装超时

`mcp.install` 的包下载与安装阶段最多等待 120 秒，随后自动连接阶段最多等待 30 秒。两个阶段共用同一套 HTTP 与 WebSocket 服务端处理逻辑。

下载或安装超时返回 `ok=false`，结果类型为 `install_failed`，错误码为 `MCP_INTERNAL`。底层文件操作可能已经开始，重试前应通过 `mcp.show` 检查是否安装成功。

包已安装但自动连接超时时，返回 `ok=true`、`type=installed` 和 `item`，同时 `connect.type=connect_failed`。包不会被删除，可以使用 `mcp.connect` 单独重试连接。客户端应展示连接失败原因，不应将连接超时当成包安装失败。

请求取消或连接超时会请求取消连接流程。已经启动的 CLI 安装子进程可能继续运行到其自身超时；该次调用的取消标记随工作线程保留，即使用户开始重试，旧调用也不会在安装结束后继续启动认证。

正常连接仍返回 `connected`、`auth_required` 或 `credentials_required`，交互方式不变。
