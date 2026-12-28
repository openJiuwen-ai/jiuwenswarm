---
id: S_29_server-start
title: Worker 启动事件 server.start
type: S
author: 刘瑜
author_email: liuyu524@huawei.com
modules: [extension-runtime, worker-dispatch]
files:
  - jiuwenswarm/extensions_v2/event_types/server_start.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/server/worker/service.py
---

# Worker 启动事件 server.start

## 触发与范围

AgentServer Worker 首次完成 `dispatcher.mark_ready()` 后，在后台发送一次 `server.start`。无需创建会话或发送消息。IPC 开始监听、启动失败、预热重试都不会提前通知。Worker 已进入关停或扩展总线不可用时跳过。

每个 Worker 独立通知。Front 重连、切换会话、安装或重载插件均不补发。新 Worker 启动后，已激活且匹配的插件可再次收到通知。没有主动触发此事件的 Ops。

## 订阅示例

插件可用 `{}` 订阅所有启动通知，也可用 `{"reason": "worker_start"}` 按启动原因匹配。原因不匹配时，平台跳过该 Handler。

事件只提供宿主上下文，`ops.session_context` 为 `None`，可调用 `ops.session.version()`，无法读取当前会话 ID。

```python
def register(self, registrar):
    registrar.register_event_handler("server.start", self.on_start, {}, "user")

async def on_start(self, event, ops, next_handler):
    self.host_version = (await ops.session.version())["version"]
    return await next_handler(event)
```

## 输入与回执

平台传入只读的 `ServerStartInput`，插件通过 `event.event_input.reason` 读取启动原因。

```json
{"reason": "worker_start"}
```

USER Handler 调用 `next_handler(event)` 后，继续执行其余匹配的 USER、可选 BUILTIN 和默认 CORE。CORE 仅返回 `ServerStartOutput`。

```json
{"completed": true}
```

回执不控制 Worker 就绪状态。直接返回回执可能跳过后续 Handler。平台不为通知链设置统一超时，通知失败不重试，Worker 停机时取消未完成的任务。

## 并发边界

首条请求可能早于通知完成。需要在插件首次参与输入前准备的资源可用 `session.start`，或在实际使用时等待就绪。同步阻塞操作仍会占用 Worker 的事件循环。

如果一个 Handler 在调用 `next_handler(event)` 前一直等待，后续 Handler 也会等待。需要限时的插件可以在 USER Handler 中单独为自己的初始化设置超时，处理超时后再调用 `next_handler(event)`。将该调用放在超时范围之外，避免取消其他插件的处理。
