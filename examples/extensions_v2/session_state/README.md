# 会话状态查询示例

本包订阅已有的 `server.run_command`，匹配 `/session_state`，调用
`await ops.session.state()`。平台负责收集并绑定会话上下文，插件不传 `session_id`，
不创建 EventBus 或 Agent。另一个 `session.state` USER Handler 使用 `next_handler`
取得默认平台查询结果，不在查询 Handler 内再次调用同名 Ops。

将本目录中的 `manifest.json`、`extension.py`、`README.md`、`README_EN.md`
打包到 ZIP 根目录，通过现有 `extensions.v2.install` 包管理入口安装到 AgentServer。
源码示例不会随 Worker 启动自动安装。安装后在目标会话输入 `/session_state`，命令返回 JSON。
当前宿主必须装配状态读取服务。

宿主须在可信上下文中提供与会话记录一致的 `channel_id`、`user_id`：每项两侧有值必须相同，
只允许两侧都缺少时兼容；单边缺少返回 `STATE_ACCESS_DENIED`。插件不自行收集或补造身份。
原生 unary/stream 请求会从宿主已确认的请求 envelope 自动绑定身份，命令入口继承该作用域；
用量通知也会在调度前复制同会话身份，无需把身份填写到命令参数中。
Runtime 仍属于已被替换的管理器时返回 `STATE_UNAVAILABLE`，查询不会触发重建。

查询抛出 `SessionQueryError` 时，`/session_state` 只返回错误码，例如
`{"error":"STATE_ACCESS_DENIED"}`。插件主动拒绝查询时返回 `{"error":"DENIED"}`。
两种情况下命令都在示例插件内结束，不返回会话状态或拒绝原因，也不调用原生命令。

示例返回：

```json
{"session_id":"session-a","loaded":true,"generation":1,"state":"ready","executions":[]}
```

`loaded=false` 表示会话存在，但当前宿主没有其运行实例，此时 generation/state 为 null、
executions 为 []。不存在的会话返回 null。`active` 可包含排队、运行或等待输入的任务，
具体查看 executions；命令本身也可能属于宿主记录的执行任务。
查询返回的是时点视图，不提供自动状态变化推送，不改变会话状态。

该包只展示返回数据，不接入 UI 渲染。单元验收入口：
`tests/unit_tests/extensions_v2/test_session_state.py`；真实服务验收需安装本包后从命令入口验证。
