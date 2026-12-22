# 处理接入请求和应用外观

需要在请求转发、握手或连接生命周期中处理业务时，使用 `gateway`。从 `agent_gateway.extensions_v2` 导入该域的模型和接口，替换模板中 AgentServer 专用的导入和处理函数。仅需在浏览器内处理的界面功能见[独立前端插件](frontend-development.md#独立前端插件)。

## 请求与连接

| 需要做什么 | 从哪里接入 |
| --- | --- |
| 处理握手 | `gateway.handshake`。确认认证发生在哪个入口，未处理的请求保留宿主原有判断 |
| 处理业务请求 | `gateway.request`。用 `GatewayRequestInput` 的 `method`、`transport`、`path` 等限定范围，按 `GatewayRequestOutput` 返回 |
| 保存或清理临时状态 | 连接状态按 `connection_id` 隔离。`gateway.disconnect` 后释放该连接的任务和缓存，不能影响其他连接 |

只给转发请求补参数时，在处理函数取得下游结果后按下面的方式合并。`defaults` 由插件按目标业务协议提供。显式输入和其他处理函数已经写入的参数优先。

```python
from dataclasses import replace

from agent_gateway.extensions_v2.models import GatewayRequestInput, GatewayRequestOutput


def merge_defaults(
    request: GatewayRequestInput,
    result: GatewayRequestOutput,
    defaults: dict[str, object],
) -> GatewayRequestOutput:
    if result.route != "forward":
        return result
    params = result.params if result.params is not None else request.params
    return replace(result, params=defaults | dict(params))
```

涉及登录时，分别核对 HTTP 和 WebSocket。`client.requestBindings` 只负责从当前插件的客户端存储取值并随请求携带，服务端仍要验证身份。放行登录所需的具体操作，不能整类放行 `webui.dispatch`。需要客户端存储或页面重载时查 `agent_gateway.extensions_v2.webui.ops.with_client_ops(ops)`，不在日志、示例或交付包里保存真实凭据。

## 应用外观

- 背景用 `application.background`，开场用 `application.splash`，根组件为 `MediaSurface`。包内资源用 `ops.ui.asset_url` 取得可访问的地址，手动预览开场可查 `ops.splash.preview`。
- 桌面形态用 `application.presentation` 和 `ApplicationSurface`。配色与透明度查 `ops.appearance.apply`。核对目标客户端支持的字段，不把本机文件路径直接发给页面。
- 这些视图属于应用连接。用当前请求的目标构造渲染目标，保留连接作用范围，不借用某个会话的 ID。
