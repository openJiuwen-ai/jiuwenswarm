# 自定义方法示例

这是一个 AgentServer 插件包，同时演示方法调用者和方法实现者。安装后可在受支持的原生会话发送：

```text
/request_method_demo example.sum {"values":[2,3]}
/request_method_demo example.echo {"text":"你好"}
/request_method_demo example.session {"session_id":"不会改变实际绑定"}
/request_method_demo example.missing
```

前三条分别返回 `{"value":{"total":5}}`、原样 JSON 数据、当前实际绑定的会话 ID 及原参数；第四条返回 `METHOD_NOT_FOUND`。sum 的参数须为包含 values 数组的对象，最多 100 个数值；空数组之和为 0。echo 和 session 接受任意合法 JSON，省略参数时为 null。

调用链：原命令业务整理 SessionContext → server.run_command 的本包 USER Handler → `await ops.request.method(method, args)` → 新的 request.method 事件 → 按 method 精确匹配的本包 USER Handler → 返回 value/error → Ops 解包 → 原命令以 JSON 文本回传。自定义方法未被处理时才到默认 CORE，返回明确的未找到错误。没有 ui.render 调用。

插件不自行收集会话上下文；Ops 从平台外层事件继承。参数中的 session_id 只是业务 JSON，不能重绑 Ops。生产 Ops 只能在活跃的插件 Handler 中调用；普通辅助函数可接收该次 Ops 并 await，不能保存后在 Handler 结束时继续使用。

输入输出按事件字段契约校验，不依赖额外的私有调用帧。USER 可改写合法的 method/args；当前链仍按入口匹配的 Handler 执行。要调用另一个方法的实现，请再次 `await ops.request.method(...)`。

本包注册：

| 事件 | Matcher | USER Handler 的工作 |
| --- | --- | --- |
| server.run_command | command=request_method_demo | 解析方法名和 JSON，调用 Ops，输出 JSON |
| request.method | method=example.sum | 检查数值数组并求和 |
| request.method | method=example.echo | 返回传入的数据 |
| request.method | method=example.session | 返回平台已绑定的 session_id 与业务参数 |

将 manifest.json、extension.py、README.md、README_EN.md 放在 ZIP 根目录，按现有系统插件安装方式安装。仓库测试会真实打包、安装该 ZIP 并调用验证；不需要模型或网络服务。
