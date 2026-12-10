# 会话子 Adapter 跨事件循环复用导致「Queue is bound to a different event loop」

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-10 |
| 严重程度 | 中——命中后该会话后续每一轮都确定性失败（用户连续重试 5 次全部「会话失败」），只能新开会话 |
| 范围 | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`、`jiuwenswarm/server/runtime/agent_adapter/deep/pure_helpers.py`、`tests/unit_tests/agentserver/test_session_adapter_event_loop_rebuild.py` |
| 关联问题 | issue13：【1.8.6】【微信小程序】【对话报错】会话失败，asyncio.Queue 跨 event loop 绑定 RuntimeError |

## 现象

云端（AgentArts 容器，`agent_server` 宿主）一个已有多轮历史的会话，2026-12-08 11:16:30–11:17:00 连续 5 次 `chat.send` 全部在约 0.7s 内失败，尚未调用模型：

```
interface_deep: [JiuWenSwarmDeepAdapter] 流式任务异常: <Queue at 0xff72c5703da0 maxsize=0 tasks=5780> is bound to a different event loop
RuntimeError: <Queue at 0xff72c5703da0 maxsize=0 tasks=5780> is bound to a different event loop
```

5 次是同一个 Queue 对象，`tasks` 依次 5780→5784。chat-service 收到 `chat.error`（`retryable: true`），重试同样失败。

## 根因

1. **报错的对象是会话 DeepAgent 的输出队列**。`openjiuwen.harness.schema.interaction.OutputLeaseManager._queue`：无界（`maxsize=0`）、随会话 DeepAgent 常驻、只 `get()` 不 `task_done()`，所以 `tasks=` 就是该会话累计输出的条数（5780 与一个多轮生成海报的长会话相符）；队列为空时 `next_item()` 里的 `queue.get()` 会调用 `_get_loop()`，若队列已绑定到别的 loop 就抛出上面的 RuntimeError——正是流式任务开头等待首个输出块的位置。本地用同一个 `OutputLeaseManager` 在两个 `asyncio.run` 上各跑一轮，可逐字复现该报错，且之后每轮都失败、`tasks` 递增。
2. **失败从宿主一次 `ws_handler init` 之后开始**。宿主 `agent_server`（与 swarm 同进程，pid 146；通过 swarm Extension 的 `AGENT_RELOAD_CONFIG` hook 挂入 `on_reload_config`）只在 5 次请求的第一次（11:16:30.160）打印了 `WS请求头 → [ws_handler] init开始 → 开始初始化 watchdog`，后 4 次没有再打印（chat-service 侧每次都打印 `Connection ack received`）。失败从这次 init 之后的第一个请求开始，之后一直持续；之前的轮次（同一个 DeepAgent 输出了 5780 条）都正常完成。由此推断宿主在这次 init 中换了服务用的事件循环；但 `agent_server` 不在 jiuwenswarm/agent-core/agent-runtime/relay-claw 任何仓库、任何分支中，这一点无法从代码确认，日志也是按关键字捞取的，不完整。
3. **Server 侧缺少不变量**：`_get_or_create_session_adapter` 按 session_id 缓存会话子 Adapter，复用时只检查配置版本、技能版本和企业身份，不检查当前运行的 loop 是否就是创建它的 loop。DeepAgent 的输出队列、监督/转发后台任务、`Event`/`Lock` 都属于创建时的 loop，换 loop 后整个子 Adapter 都不可用。
4. **排除项**：每轮对话前 chat-service 都会先发一次 `agent.reload_config`，「marked 1 session adapters stale」每轮都会出现，失败前的正常轮次也一样，所以它不是触发因素。惰性重载只重新应用配置，不会重建 DeepAgent，因此也不能自愈。

## 决策

- **会话子 Adapter 记录所属 loop**：`start_interaction` 成功后写入 `owner_event_loop`；`_get_or_create_session_adapter` 复用前比对，不一致则丢弃重建（`_discard_session_adapter_for_loop`），并保留磁盘历史（`remove_runtime_state=False`），新实例由 `warmup_session_context` 从磁盘恢复上下文。存 loop 对象而不是 `id(loop)`，避免 id 复用误判（与 `TenantAgentPool._get_lock` 同理）。
- **旧实例在它自己的 loop 上清理**：旧任务/Future 属于原 loop。原 loop 仍在运行（另一个线程）时，用 `run_coroutine_threadsafe` 把 `cleanup()` 投递回原 loop 执行，才能真正停掉它的后台任务；若在新 loop 上直接清理，会报 `got Future … attached to a different loop`，旧 DeepAgent 的任务会留在原 loop 上泄漏（端到端验证中实测出现过）。原 loop 已关闭时，只能在当前 loop 上做部分清理。两种情况都用 `wait_for(..., 5s)` 限时；清理的调度本身（原 loop 可能恰好在判断之后关闭，`run_coroutine_threadsafe` 报 `Event loop is closed`）也放在 `try` 内，失败只记 warning，并关闭没来得及调度的 `cleanup()` 协程；移除缓存放在 `finally` 里，无论清理成败（包括请求被取消）都会把旧实例移出缓存，不会退化成「重试必败」。
- **被动兜底**：流式任务捕获到跨 loop RuntimeError（`is bound to a different event loop` / `attached to a different loop`）时，给该子 Adapter 置 `_event_loop_poisoned`，下次取用强制重建。这样也能覆盖「对象被临时 loop（线程内 `asyncio.run`）绑定」这一类变体，不会再出现「重试必败」。
- **会话锁按 loop 分开，同一 loop 内始终是同一把**：`asyncio.Lock` 只能在一个 loop 内互斥，别的 loop 上的协程一等待就会报同样的错。`_session_adapter_lock` 记录每把锁属于哪个 loop：别的 loop 接手会话时，给它一把新锁；原 loop 仍在运行时，把原 loop 的锁暂存起来，原 loop 上的请求再来时拿回同一把锁。所以同一 loop 内不会出现两把锁让两个请求同时进入临界区；原 loop 停止后暂存的锁会被清掉。会话锁的所有取用点（对话取实例、预热会话重载、技能刷新推送、会话清理）都统一走这个方法。跨 loop 的同会话并发请求无法用 asyncio 锁互斥，只能靠宿主固定 loop 根治。
- **不改 agent-core**：只在 `OutputLeaseManager` 里换一个新队列解决不了问题——监督/转发任务仍在旧 loop 上，只会把报错变成挂死。以会话子 Adapter 为单位整体重建才是正确的粒度。

## 遗留

- 宿主 `agent_server`（闭源，不在本仓）若确实按连接切换事件循环，进程内其他长生命周期的 asyncio 对象（模块级锁、MCP worker、定时器等）同样有风险。根治需要宿主把所有连接放在同一个长生命周期 loop 上运行，即 `extensions/clawee.py` 为 FaaS 入口采用的做法。需要宿主方确认并修改。
- 新连接的首轮会因重建 DeepAgent 多出一次冷启动（日志 `session adapter created`），这是可接受的代价。

## 测试

`tests/unit_tests/agentserver/test_session_adapter_event_loop_rebuild.py`：

- 真实 `OutputLeaseManager` 在 loop A 跑一轮后，旧子实例在 loop B 上复现原报错；经 `_get_or_create_session_adapter` 在 loop B 上取到新子实例且能正常出流，同 loop 再取不重建；
- 同 loop 复用不重建；被标记 `_event_loop_poisoned` 的子实例下次重建；旧实例 `cleanup()` 抛错仍完成重建；原 loop 仍在运行时清理在原 loop 上执行；原 loop 在判断后关闭导致清理调度失败时仍完成重建，且没有 `never awaited` 告警；
- 会话锁：loop B 接手会话时，loop A 上正持有锁的请求不受影响，loop A 的下一个请求拿到的仍是同一把锁；原 loop 已关闭时换新锁且不暂存；外部创建的锁被当前 loop 接管；
- 回退源码改动后，换 loop 重建、锁按 loop 分开、清理调度失败等用例失败。

端到端验证（真实链路，本地，未入库）：参照 `extensions/clawee.py`，用 `FakeWs` 把请求喂给 `AgentWebSocketServer._handle_message`；数据目录隔离；模型换成本地 OpenAI 兼容的 SSE 假模型；渠道 `officeclaw`、会话 `session_default`。每轮先发 `agent.reload_config` 再发 `chat.send`，和云端 chat-service 一致。第 1 轮在 loop A 上跑，第 2 轮在 loop B 上跑：

| 场景 | 修复前 | 修复后 |
|---|---|---|
| 同一 loop 两轮（基线） | 正常 | 正常，不触发重建 |
| loop A 已结束（`asyncio.run` 返回）后在 loop B 跑第 2 轮 | 第 2 轮 `chat.error: <Queue at … maxsize=0 tasks=9> is bound to a different event loop`，与线上一致 | 第 2 轮完整出流；日志 `rebuilding session adapter … reason=event_loop_changed`；无其它跨 loop / `Event loop is closed` 报错 |
| loop A 仍在别的线程运行时在 loop B 跑第 2 轮 | 同上报错 | 第 2 轮完整出流；旧实例清理在 loop A 上完成，无报错 |

重建后第 2 轮发给模型的消息数与同 loop 基线相同（3→5），说明历史已从磁盘恢复。重建额外耗时约 0.2s（假模型环境下，第 2 轮总耗时 0.6s，基线为 0.4s）。
