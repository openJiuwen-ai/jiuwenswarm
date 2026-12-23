# 请求流水线与分发注册表

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_02 / request-pipeline-dispatch |
| 关联模块 | jiuwenswarm/server/{dispatch.py, pipeline.py, context.py, wire_parse.py, wire_truncate.py, ws_send.py, handlers/, transports/} |
| 最近一次修订日期 | 2026-12-16 |
| 关联 feature | F_01_outbound-event-stream-hook.md |

## 范围 / 边界

### 本规约管什么

- HANDLERS 注册表（`dispatch.HANDLERS: dict[ReqMethod, HandlerSpec]`）的条目结构、注册时机、动态注册路径（permissions.*）。
- HandlerSpec frozen dataclass 契约（fn + args + kwargs + stream_fn）与 `resolve_fn(is_stream)` 分支。
- RequestContext frozen dataclass 与 AgentServerServices 门面窄面。
- `pipeline.dispatch_parsed_request` 通用流水线的处理顺序、hook 点、错误处理契约（CancelledError 必须重抛）。
- 默认路径 fallback（`handlers._default._handle_stream / _handle_unary`）：HANDLERS 未命中的请求 → openjiuwen Runner.invoke。
- Sink 三大家族（`ResponseSink` 基类 + `WSSink` / `UnaryHTTPSink` / `SSESink`）契约。
- 出站事件流扩展（`transports/intercept.py`）：按 `outbound_stream.channels` 选择用户扩展，
  在 sink 外层做 E2A → 自定义协议的映射（含 raw 帧与失败隔离）。
- PushRegistry（`transports/push_registry.py`）的推送订阅管理与异常注销语义（Gateway WS 用 `_GatewayWSPushSink` 例外）。
- wire_truncate 字节预算常量（history / team_history / workflow_snapshot）。

### 本规约**不**管什么

| 子主题 | 归属 spec |
|---|---|
| runtime/agent_manager、AgentWarmPool、agent_adapter 三路 | [[S_03]] runtime-agent-management |
| sandbox auto-start 条件链、JiuwenBoxRunner | [[S_04]] sandbox-lifecycle |
| im_connector Plugin、im_hosting 托管 | [[S_05]] im-channel-integration |

## 不变量

1. **HandlerSpec.fn 必填且可调用**：`__post_init__` 里 `fn is None → ValueError` / `not callable → ValueError`；`stream_fn` 可选但若有必须 callable。
2. **动态注册不覆盖已有**：`_register_permissions_methods()` 重复注册同一个 ReqMethod → RuntimeError（防双注册）。
3. **`resolve_fn(is_stream=True)` 优先 stream_fn**：仅当 `stream_fn is not None` 且 `is_stream=True` 才用 stream_fn；否则用 fn。
4. **schedule.* / issue.* 共用一个 handler**：`_schedule(action)` 工厂返回同一个 `handle_schedule_request`，以 `args=(action,)` 区分。新加 schedule/issue 子命令走这条路径，不要单独写 handler。
5. **connection_id 跨请求稳定**：WS = `str(id(ws))`；HTTP = 常量 `HTTP_CONNECTION_ID`。取每请求唯一值会让 ACP 客户端能力、session.switch 切换锁退化为零互斥。
6. **SERVICE_MEMBERS 是唯一通道**：业务层 handler 只能经 `ctx.services.<公有名>` 访问，AgentWebSocketServer 上的受保护属性名（`_xxx`）不在清单里就不可见不可写；越界 `AttributeError`。
7. **CancelledError 必须重抛**：`dispatch_parsed_request` 的 except 分支里 `asyncio.CancelledError` 不能吞；吞掉会让 `asyncio.gather` 拿不到 CancelledError → `task.cancelled()` 为 False → chat cancel 链断裂。
8. **Sink 基类五方法全实现**：`ResponseSink` 要求 `send_unary / send_chunk / send_error / send_wire / send_raw`。新增传输类型必须继承它，不要搞平行类。`send_raw` 是不装 E2A 信封的逃生口：WS 写 JSON 文本、SSE 入队 raw 标记、一元 HTTP 返回 `False`。
9. **出站事件流扩展不混协议**：一旦扩展模式已向客户端发出过改造帧（含 raw），后续 `map_frame` 失败只能终止本轮（`on_error` 提供的帧或空），**不得**回落成 E2A 原帧；尚未发出改造帧时允许回落原生。
10. **Gateway WS 推送不注销**：`agent_ws_server._GatewayWSPushSink` 把 WSSink 的异常吃在内部、返回 False，PushRegistry 因此不会注销。**不要把裸 WSSink 塞进 PushRegistry 给 Gateway WS**。
11. **wire_truncate 是字节预算单一真相源**：`wire_truncate.py` 的 `_HISTORY_WIRE_* / _TEAM_HISTORY_* / _WORKFLOW_SNAPSHOT_*` 常量在 handler 里被 import 使用；预算改了先改这里，不要硬编码。
12. **默认路径 fallback 不绕过 HANDLERS**：`dispatch_parsed_request` 里 `dispatch_with_context` 必须先于 fallback 调用；新增 handler 逻辑先登记 HANDLERS。

13. **流末正文补齐**。主流正文 delta 后收到主流 usage，却未收到 final 时，`JiuWenSwarm` 在正常结束帧前或正常 EOF 时将正文写入历史，向客户端补一帧空正文 `chat.final`，避免重复显示。单独的 usage、子流、审批等待、错误和取消不能触发补发。完成帧、序号和异常处理仍由原有路径负责。

## 接口契约

### dispatch.HANDLERS（模块加载时静态构建）

约 100+ 条目，分域：
- bootstrap ：INITIALIZE / SESSION_CREATE / SESSION_FORK / ACP_TOOL_RESPONSE
- session_prepare ：SESSION_PREPARE（handlers/session_prepare.py；只读解析后立即应答，构建在 TenantAgentPool 后台进行，HTTP `POST /sessions/{session_id}/actions/prepare`；契约见 runtime [[S_02]] N10-N12 / P6）
- session ：SESSION_LIST / SESSION_RENAME / SESSION_SWITCH / SESSION_DELETE / SESSION_REWIND / SESSION_REWIND_AND_RESTORE（同 fn + kwargs restore_files=True）/ SESSION_REWIND_COMPACT（同 fn + kwargs compact=True）/ SESSION_REWIND_CONTEXT / HISTORY_GET（fn + stream_fn 分支）
- chat ：CHAT_CANCEL / CHAT_STEER / CHAT_STEER_STATUS / CHAT_STATUS / CHAT_REATTACH
- file_transfer（3）：按 event_type 分派
- team ：TEAM_* 全域
- commands ：COMMAND_* + COMMAND_MCP / COMMAND_SANDBOX（外借）
- mcp_servers ：MCP_SERVER_ADD / REMOVE / UPDATE / LIST / GET / RESCAN
- agents ：AGENTS_*
- extensions ：EXTENSIONS_* + HOOKS_LIST + HARNESS_PACKAGES_*
- schedule ：SCHEDULE_CHECK_CONFIG / UPDATE_CONFIG / CREATE / RUN / LIST / STATUS / LOGS / CANCEL / DELETE + ISSUE_WATCH_ONCE / ISSUE_STATE_LIST / ISSUE_DELETE / ISSUE_MATRIX（共用 handle_schedule_request）
- ops ：PROACTIVE_TICK / LONG_HORIZON / BROWSER_RUNTIME_RESTART / CONFIG_CACHE_CLEAR / AGENT_RELOAD_CONFIG / SYNC_AGENTS_CONFIGS / AGENT_PREWARM_SYNC
- workspace ：WORKSPACE_*（共用 handle_workspace）
- im_hosting（若干）：IM_HOSTING_STATUS / im_hosting_list / im_hosting_poll
- permissions（动态注册）

### pipeline.dispatch_parsed_request

```python
async def dispatch_parsed_request(
    ctx: RequestContext,
    request: AgentRequest,
    *,
    peer: Any = None,
) -> None: ...
```

处理顺序：bind_log_session → acp_client_capabilities 透传 → BEFORE_CHAT_REQUEST hook → dispatch_with_context（命中 HANDLERS return）→ _ensure_auto_team_binding_for_chat → 默认路径 _handle_stream / _handle_unary。

Todo输出策略在进入此流水线前由宿主绑定：WS按连接身份，HTTP按已有宿主身份，读取
`todo.snapshot_modes[app_id]`，缺省legacy。请求的channel/client名称、params或metadata
不能启用versioned。请求内固定选择，实时与历史共享；退出时恢复调用者上下文。

history.get 的 Todo 快照通过所属会话 adapter.read_todo_snapshot 读取，返回实际工具后端的快照和同会话 generation 标记，再按当前接入策略输出。管理器选择沿用聊天的 `_uses_tenant_pool` 判定：租户请求经 `services.tenant_pool()` 按请求身份取得管理器，其他请求使用 `services.agent_manager`；租户读取失败不回退默认管理器。冷会话依据既有 metadata 的 adapter_mode/channel/project 解析运行宿主；不执行用户任务，不新增请求字段。无法确定所属后端（包括没有运行宿主）或读取失败时不回退宿主旧副本、不发伪空表，历史消息仍返回。common.todo_snapshot 的本地文件读取接口保持原兼容能力，但不能替代运行会话的实际后端。

冷恢复在请求副本上复用 `resolve_request_runtime_mode`，兼容旧 `mode + work_mode` 与新 `adapter_mode` 记录；业务 mode 归一化后为空或 unknown 时回退 adapter_mode。副本仅为宿主解析使用 CHAT_SEND 方法身份，使 OfficeClaw 前台沿用聊天的显式选型策略，其他渠道及后台来源保持各自的默认规则；不发送聊天请求。普通办公会话保留已记录的 Flash 归属，显式 Code 不被旧 work_mode 改写。`get_agent` 传入与聊天一致的 manager mode、sub_mode、project_dir 和 session_id，避免无项目会话建立另一份宿主缓存；普通 Team 保留 manager mode=team，由既有工厂映射为 DeepAdapter，不降级为另一份 agent 缓存。解析不得改写历史原请求或触发聊天准备、元数据写回。

解析副本同时用 metadata 中的业务 mode 填入既有 `_session_previous_mode`，让 OfficeClaw 已进入的 Plan 通过原恢复门控，不降级为普通 Flash；不由历史请求生成新的 Plan 准入标记。调用管理器前沿用聊天的 `auto_harness → agent` 映射，保留实际子模式和会话缓存参数。

### OfficeAce 可恢复流

- 直连 WS 的 `officeclaw` 流式 `chat.send` 默认保留异常断连时的执行任务，不要求客户端启用。
  `connection.ack.payload.stream_recovery=1` 声明服务端支持查询与接管。需要接管的 Relay
  在首次请求顶层携带 `stream_recovery_token`，每个原请求独立生成 32 字节随机值，
  编码为 64 位小写十六进制。解析器记录日志前移除明文，摘要只进入请求上下文。
- `StreamRegistry` 持有独立的 pipeline task，沿用原 session 流登记和 `chat.interrupt`。
  异常断连或写入断开的连接后解除订阅，继续消费输出。无人接管满 300 秒触发取消。
  显式 `cancel_source=client_disconnect` 仍执行会话清理。进程退出清空。
- 无凭据时沿用原帧格式，不缓存、不允许查询或接管。正常关闭（1000、1001）取消任务，
  异常断连后跳过网络发送。任务结束立即移除登记，Relay 仍可能显示结果未知。
- 带凭据的任务结束后再保留 300 秒。E2A 帧另带从 1 开始的顶层 `recovery_seq`，保留原 `sequence`。按编码后的 UTF-8
  字节数保留单流 8 MiB、进程 64 MiB，淘汰最早消息。带凭据的流写出扩展 raw 帧时遇到断连，
  解除对应订阅并继续执行。raw 帧不支持重放，跨越该帧的续传请求返回 `REPLAY_GAP`。
- 非流式 `chat.status` / `chat.reattach` 用独立请求 ID，携带原 `stream_recovery_token`
  和 `params.original_request_id`。服务端逐项比较解析后的 `channel_id`、`session_id`、
  `service_id`、`agent_id`、`workspace_key`、`metadata.user_id`。原请求缺省的可选字段
  保持缺省，已提供的字段不得遗漏。用户 ID 按 E2A 归一化后的值比较。
  服务端还会比对从 IdentityStore 获取的宿主身份 `principal`（`domain_id`、`app_id`、
  `user_id`，无身份时为 None），客户端无需构造此字段。
- `chat.reattach` 还需 `params.last_sequence`
  （最后连续收到的 recovery_seq，未收为 0）。成功返回原请求 ID、status、attached、
  earliest_sequence 和 last_sequence。接管按流串行，先回控制响应，再用原 ID 补帧并继续实时输出。
  记录不存在或身份不符返回 NOT_FOUND，游标非法返回 INVALID_CURSOR，缓存缺失返回 REPLAY_GAP。
  禁止用业务 `chat.resume` 或重发原请求代替传输恢复。

### context.RequestContext（frozen dataclass）

```python
@dataclass(frozen=True)
class RequestContext:
    request: AgentRequest
    sink: ResponseSink
    connection_id: str
    services: AgentServerServices
    recovery_digest: bytes | None = None
    # properties: params (安全访问 request.params) / request_id / channel_id / session_id
```

### context.AgentServerServices（门面窄面）

```python
SERVICE_MEMBERS: dict[str, str] = {
    # 共享状态
    "agent_manager": "_agent_manager",
    "session_stream_tasks": "_session_stream_tasks",
    "recoverable_streams": "_recoverable_streams",
    "scheduler_service": "_scheduler_service",
    "scheduler_agent": "_scheduler_agent",
    "jiuwenbox_runner": "_jiuwenbox_runner",
    "proactive_engine": "_proactive_engine",
    "model_cache": "_model_cache",
    "default_model": "_default_model",
    # 跨域行为
    "prepare_session_switch_owner": "_prepare_session_switch_owner",
    "dispatch_session_switch_kvc": "_dispatch_session_switch_kvc",
    "ensure_persistent_checkpointer_response": "_ensure_persistent_checkpointer_response",
    "resolve_adapter": "_resolve_adapter",
    "build_model_cache": "_build_model_cache",
    "tenant_pool": "_tenant_pool",
    # 沙箱端口
    "is_tcp_port_bindable": "_is_tcp_port_bindable",
    "pick_free_tcp_port": "_pick_free_tcp_port",
    # 其他
    "stateless_fallback_agents": "_stateless_fallback_agents",
    "get_acp_client_capabilities": "_get_acp_client_capabilities",
    # 公有名直穿透（不是受保护成员）
    "send_push": "send_push",
    "set_acp_client_capabilities": "_set_acp_client_capabilities",
}
```

### transports.sink.ResponseSink

```python
class ResponseSink:
    async def send_unary(self, resp: Any, *, response_id: str | None = None) -> bool: ...
    async def send_chunk(self, chunk: Any, *, sequence: int, response_id: str | None = None) -> bool: ...
    async def send_error(self, request_id: str, message: str, *, code: str, channel_id: str = "") -> bool: ...
    async def send_wire(self, wire: dict[str, Any]) -> bool: ...
    async def send_raw(self, data: Any) -> bool: ...   # 出站事件流扩展：不装 E2A 信封
```

三大家族：WSSink（WebSocket 二进制推送，最终调 send_wire_payload）/ UnaryHTTPSink（HTTP 单次，HTTP status code 回写）/ SSESink（HTTP SSE 推送，按 session 过滤，有 budget 截断）。

发送预算采用最终 JSON 的 UTF-8 字节数。`enforce_send_budget` 区分原样发送、缩减后发送、终止错误；Sink 的布尔返回值表示是否可以继续（前两种为 True，终止错误为 False）。HTTP/SSE 必须保存并输出预算处理后的消息，不能因可继续而重新使用原始大对象。

仅对已知契约的 `chat.tool_result` 中间帧缩减发送副本：`fetch_webpage` / `mcp_fetch_webpage` 省略原始网页数据；`deepresearch_execute` / `deepresearch_stream` 保留终态、错误、用量与报告关联字段，省略正文。未知工具或未知深度研究信封不猜测裁剪；不能安全缩减时保留 `response_too_large` 终止错误。

缩减消息保留身份、序号、路由、真实工具状态和原有终止标志，带 `result_truncated=true` 和可见提示；完整省略原始数据时另带 `raw_output_omitted=true`，仅保留结构化控制字段时带 `raw_output_truncated=true`。展示正文最多保留前 60000 字符，仍超预算时按最终整帧大小进一步缩短。不得原地修改模型工具结果或共享的 raw_output 对象；不得把交互态改成完成或把失败改成成功。

`send_raw` 语义：WS 把 `data` 序列化为 JSON 文本直发；SSE 入队 `{"type": "raw", "data": ...}`，由 `_pump_sse` 只发 `data:` 行；一元 HTTP 无流语义，返回 `False`。
`send_raw` 的 `data` 必须可 JSON 序列化：序列化在 sink 内部完成、处于扩展失败隔离之外，因此 `InterceptingSink._validate` 在发送前探测（含 `data` 字段存在性），不可序列化按"扩展返回非法"降级，不允许异常漏到传输层。
WS 增量背压（`chat.delta` / `chat.reasoning` 的 32KiB 积压闸门）在 `WSSink.send_wire` 内按 `body.event_type` 判定，扩展改写后的帧同样经过；`send_raw` 无法判别语义，无条件过闸门。

## 数据结构

| 结构 | 位置 | 谁写 | 谁读 | 生命周期 |
|---|---|---|---|---|
| HANDLERS dict | dispatch.py 模块级 import 时 | handlers/__init__.py 的 `from . import xxx` 副作用 + _register_permissions_methods() | pipeline.dispatch_with_context / dispatch_to_handler | 进程级 |
| HandlerSpec frozen dataclass | dispatch.py 模块级静态构建 | 进程启动一次性 | resolve_fn / 调用点参数展开 | 进程级 |
| RequestContext frozen dataclass | context.py | WS _connection_handler / HTTP _make_ctx | 所有 handler | 单请求 |
| SERVICE_MEMBERS dict | context.py 模块级 | 一次性手工维护 | AgentServerServices.__getattr__ | 进程级 |
| PushRegistry | transports/push_registry.py 单例 | AgentWebSocketServer 连接注册 / SSE endpoint 注册 | send_push / gateway_push.build_server_push_wire | 进程级 |
| 出站流扩展表 | extensions/registry.py `_outbound_stream_extensions` | 扩展启动时 `register_outbound_stream_extension` | `resolve_outbound_stream` | 进程级 |
| InterceptingSink | transports/intercept.py | pipeline 按请求构造 | handler 的 `ctx.sink` 调用 | 单请求 |
| wire_truncate 常量 | wire_truncate.py 模块级 | 一次性手工维护 | session_history / workflow_snapshot handler | 进程级 |

## 执行路径 / 装配关系

### P1：HANDLERS 填充时机

```
server/__init__.py import
  → handlers/__init__.py 的 import dispatch 模块
  → dispatch.py 模块级 HANDLERS = {...}（静态构建 100 条目）
  → _register_permissions_methods()（permissions.* 动态注册）
  → 双重注册 → RuntimeError
```

### P2：单次请求处理（WS / HTTP 汇合）

```
[WS] _connection_handler → wire_parse.parse_inbound(envelope) → AgentRequest
[HTTP] routes 路由 → server.invoke_unary() → _make_ctx() → pipeline.dispatch_parsed_request

  1. bind_log_session(session_id)
  2. 出站事件流扩展：resolve_outbound_stream(request)（仅流式 chat.* 请求）
      命中 → extension.on_open(ctx) → ctx = replace(ctx, sink=InterceptingSink(...))
      未命中 → ctx.sink 保持原对象（零行为变化）
  3. acp_client_capabilities → metadata（非 initialize 的 acp 信封）
  4. BEFORE_CHAT_REQUEST hook（ExtensionRegistry.trigger）
  5. dispatch_with_context(ctx, request) → HANDLERS[req_method].resolve_fn(is_stream)(ctx, *args, **kwargs) → True
     ↓ False
  6. _ensure_auto_team_binding_for_chat(ctx, request)
  7. 默认路径: _handle_stream(ctx, request) 或 _handle_unary(ctx, request)
     ↓ openjiuwen Runner.invoke
     ↓ 响应生成
  8. ctx.sink.send_wire(wire) → [InterceptingSink.map_frame] → transports / gateway_push.wire
  9. finally: outbound_sink.close()（通知扩展 on_close，含取消路径）

CancelledError → 必须重抛（chat cancel 链依赖）
WebSocketConnectionClosed → 记 info 并放弃回包
Exception → 编码 error_resp + sink.send_wire(error_wire)
```

### P3：send_push（服务端主动推送）

```
AgentWebSocketServer.send_push(msg)
  → gateway_push.wire.build_server_push_wire(msg)  # E2A chunk wire + E2A_WIRE_SERVER_PUSH_KEY
  → PushRegistry.push(wire)
     → 遍历 WS + SSE 订阅者
     → Gateway WS 用 _GatewayWSPushSink.send_wire → 内部 WSSink.send_wire + 异常吞噬
     → 普通订阅者异常 → PushRegistry 当场注销（超时自动移除）
```

### P4：chat.interrupt 的执行身份与作用域

默认 OfficeClaw 流式对话在请求前钩子通过后、等待会话模式与 JSONL 准备前登记当前任务。
进入流处理时复用同一登记项。提前返回、准备失败和取消均须注销本任务，保留同会话其他任务。

取消是「定向操作」，作用域按请求是否携带目标身份决定（见 B_15）：

```
chat.interrupt → handle_chat_cancel_dispatch
  params.request_id / params.request_ids → 目标执行身份集合（空 = 旧客户端）
  session_stream_tasks[sid]：task -> StreamTaskEntry(stop_event, request_id)
    有目标 + 无命中 + 仍有其它存活登记项 → 回 chat.interrupt_result(success=False,
      code=TARGET_NOT_RUNNING, has_active_task=True)，不碰当前执行
    有目标 + 无命中 + 登记表为空 → 回落 _handle_cancel（未登记执行仍可停止）
    有目标 + 命中 → 只取消命中任务；存活执行全是目标才继续 _handle_cancel，
      否则回 success=True + code=TARGET_CANCEL_PARTIAL + has_active_task=True
    无目标 → 会话级语义不变：取消 session 内全部活任务 + _handle_cancel
  断连取消（cancel_source=client_disconnect）→ 始终按连接语义清理整个 session runtime
```

`_handle_cancel` 的下游（team `cancel_session_runtime`、`_process_interrupt` →
adapter abort / `session_manager.cancel_session_task`）都是会话级的，因此「有命中但
仍有非目标存活执行」时不能调用它，否则会误伤同 session 的其它执行。

回执里的 `code=TARGET_NOT_RUNNING` / `has_active_task=True` 表示会话仍在执行；
`web_ws_transport`、Web 前端与 TUI 必须据此保持 processing 状态，不能只按
`intent=cancel` 置空闲。

## 边界 case 清单

| 场景 | 现行为 | 风险 | 测试覆盖 |
|---|---|---|---|
| HANDLERS 里 ReqMethod 未匹配 | dispatch_with_context 返回 False → 走默认路径 | handler 漏注册让 chat.send 走 runner，但 session.list 也会走 runner（语义错） | dispatch 注册表完整性 |
| history.get is_stream=True | stream_fn 分支走 handle_history_get_stream | stream_fn 忘记注册 → fn 被调，流式被截断 | dispatch.stream_fn 分支 |
| connection_id 取每请求唯一值 | ACP 能力、session.switch 切换锁零互斥 | 静默错，不报错 | WS 连接跨请求稳定性 |
| Wire 消息超大（history/workflow） | wire_truncate 常量截断 | 截太短 → 用户看不到完整历史；截太长 → WS 单帧超限 | wire_truncate 字节预算 |
| Gateway WS send_push 瞬时失败 | PushRegistry 抛异常 → 普通订阅者被注销 | Gateway 被踢出推送名单 → 后续推送丢失 | _GatewayWSPushSink 异常吞噬 |
| WS / HTTP sink 不一致 | 同一个 handler 输出在两种传输下不同 | 用户体验差 + 难复现 | handler 双路径一致性 |
| permissions.* 动态注册 + 重复 | _register_permissions_methods RuntimeError | 进程启动崩溃 | 防双注册 |
| CancelledError 被 except Exception 吞 | task.cancelled()=False → chat cancel 链断裂 | 用户取消不了任务 | dispatch.CancelledError 重抛 |
| chat.interrupt 带旧执行身份 | 只取消命中任务；无命中回 TARGET_NOT_RUNNING | 漏读身份 → 旧执行的取消杀掉同 session 新执行 | test_chat_cancel_target_identity |
| 扩展模式中途失败 | 已发过改造帧 → 发 `on_error` 帧后停流 | 回落原生会把两种协议混给客户端 | test_outbound_stream_hook：failure after engagement |
| 扩展把一元响应也映射 | 只有流式 chat.* 请求会包装 sink | session.create/history 被扩展丢掉 → 渠道不可用 | resolve 只认 is_stream + chat.* |
| 扩展 raw 帧 `data` 不可序列化 | `_validate` 提前探测，按"返回非法"降级（未 engaged 回落原生 / 已 engaged 终止） | 若放到 sink 内 `json.dumps` 才抛错，会击穿请求或让 SSE 无声中断 | test_outbound_stream_hook：non-serializable raw before/after engagement |

## 修改检查单

- **加 HANDLERS 条目** → 加 ReqMethod 枚举值 → 写 handler（async def ctx → None）→ 注册 HANDLERS（fn / args / kwargs / 可选 stream_fn）→ 如果有 RESTful 入口同步 agent_http_routes.py → tests/unit_tests/server/test_dispatch.py → 对应 handler 测试。
- **改 HandlerSpec.fn/args/kwargs** → 同步 HANDLERS 条目 → 确认没有重复注册 → 跑 dispatch 测试。
- **改 wire_truncate 常量** → 所有 import 了 `_HISTORY_WIRE_* / _TEAM_HISTORY_* / _WORKFLOW_SNAPSHOT_*` 的 handler 重审截断逻辑 → 跑 history.get / team.history.get / team.snapshot 大 payload 测试。
- **改 sink 基类** → 同步 WSSink / UnaryHTTPSink / SSESink 三实现（含 `send_raw`）→ 所有 send_wire 调用点不摸具体 sink 类型 → 跑 handler 双路径一致性测试。
- **改出站事件流扩展（intercept.py / sdk/outbound_stream.py）** → 保持"未命中零变化""已进入扩展模式不混协议""on_close 在取消路径也调用" → 跑 `tests/transport/test_outbound_stream_hook.py`。
- **改 PushRegistry 注销语义** → 确认 Gateway WS 的 _GatewayWSPushSink 异常吞噬仍在 → 跑 server 重启推送测试。
- **改 RequestContext 字段 / AgentServerServices 门面** → SERVICE_MEMBERS 同步 → 所有 handler 的 `ctx.services.xxx` 调用是否越界 → 加新能力不要绕门面直摸 server._xxx。
- **改 pipeline.dispatch_parsed_request 顺序** → hook 点位置确认 → CancelledError 分支不被意外覆盖 → 跑 chat.send cancel 测试。
- **改 chat.interrupt / 活动流任务表** → 登记项必须带 request_id → 有身份时定向取消、无身份保持会话级 → 跑 `tests/unit_tests/agentserver/test_chat_cancel_target_identity.py`。

## 与其它 spec 的关系

- [[S_01]] 提供子模块划分与启动链总览
- [[S_03]] runtime/agent_manager 与默认路径 fallback 的 agent 装配链
- [[S_04]] sandbox auto-start 条件链（agent_ws_server.start() 的最后一步）

## 中断回执的发送顺序

普通 cancel / supplement 先获取适配器结果，再最多等 5 秒确认选中的流退出。
这段等待仅限流收尾，不包含适配器耗时。未退出时将原本成功的回执改为
CANCEL_CLEANUP_PENDING，明确拒绝则保留原错误。业务失败在分发出口映射为
wire ok=False，内部团队响应不变。pause / resume 不取消流。

断连沿用原顺序，在请求内等待目标流退出，再清理会话运行态并回执。
不登记会话级拦截状态，不自动补发取消。chat.send、chat.resume 继续走原有路由。
停止未确认不代表旧任务已退出，后续请求仍可能与它重叠。
回归见 tests/unit_tests/agentserver/test_chat_cancel_settlement.py。
详见 ../bugfix/B_19_cancel-ack-after-stream-settlement.md。
