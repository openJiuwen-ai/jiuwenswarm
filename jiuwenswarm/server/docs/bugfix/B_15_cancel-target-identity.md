# B_15 — chat.interrupt 不核对执行身份：旧执行的取消会杀掉同 session 的新执行

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-10 |
| 严重程度 | 高（旧执行的迟到/并发取消会中断同会话正在输出的新任务） |
| 范围 | `jiuwenswarm/server/handlers/chat.py`、`jiuwenswarm/server/handlers/_default.py`、`jiuwenswarm/server/agent_ws_server.py`、`jiuwenswarm/server/context.py` |
| 测试基线 | `tests/unit_tests/agentserver/test_chat_cancel_target_identity.py` 7 passed；`tests/unit_tests/agentserver` + `tests/transport` 全量 |
| 关联 spec | 取消契约见 `docs/specs/S_02_request-pipeline-dispatch.md` |

## 现象

同一 session 中已有新执行 B 在流式输出时，服务端收到针对旧执行 A 的
`chat.interrupt`（`params.request_id = old-request-A`），B 被一并取消。

用 AST 提取 `handle_chat_cancel_dispatch` 原函数体、注册真实 asyncio 任务 B、
以桩隔离下游响应处理的探针可稳定复现：

```
{"probe": "stale_cancel_A_kills_current_B", "new_task_cancelled": true,
 "target_request_id": "old-request-A", "active_request": "new-request-B"}
```

## 根因

取消协议缺少执行身份：

1. 发送端已带身份。Relay `sendInterrupt` 的帧体为
   `params: {intent: "cancel", request_id: sourceRequestId, ...}`。
2. 接收端丢了身份。`wire_parse._payload_to_request` 原样保留 `params`，但
   `handle_chat_cancel_dispatch` 只解析 `session_id` / `intent`，随后遍历
   `session_stream_tasks[sid]`，对**所有未 done 的任务** `stop_event.set()` +
   `task.cancel()`，从不读取 `params.request_id`。
3. 注册表也没有身份可对。`_handle_stream_impl` 只登记 `task -> asyncio.Event`，
   没有记录本次执行的 request_id。
4. 下游清理同样是会话级：`_handle_cancel` 的团队分支 `cancel_session_runtime(sid)`、
   租户池分支 `agent.process_message` → `_process_interrupt` →
   `adapter.process_interrupt` + `session_manager.cancel_session_task(session)`、
   interaction 分支 `DeepAgent.cancel_round(reason="user_cancel")` 都不带执行身份。

引入点为 168b8096e：该提交把活动任务表从「session → 单任务」改成
「session → 多活跃流」，但保留了「取消该 session 全部」的循环——按 session 取消
从「等于按执行取消」变成了「取消该 session 的所有执行」。

## 决策

把执行身份写进登记表，并让取消在**有身份时定向、无身份时保持旧语义**：

1. `context.StreamTaskEntry(stop_event, request_id= "")`，`_handle_stream_impl`
   登记时写入 `request.request_id`。
2. `handle_chat_cancel_dispatch` 解析 `params.request_id` 与 `params.request_ids`
   （集合，兼容一次取消多个目标）：
   - 有目标、无命中、但仍有其它已登记执行存活 → 只回 `chat.interrupt_result`
     （`success=False`、`code=TARGET_NOT_RUNNING`、`has_active_task=True`），
     **不**调用 `_handle_cancel`，不碰当前执行；
   - 有目标、无命中、登记表为空 → 没有可误伤的已登记执行，回落 `_handle_cancel`：
     非流式 unary 与流式请求登记前的窗口都不在表里，只凭登记表判定「目标不在运行」
     会让它们再也停不下来；
   - 有目标且命中 → 只取消命中任务；仅当「存活的执行全是目标」时才继续走
     `_handle_cancel`（下游是会话级清理），否则回 `success=True`、
     `code=TARGET_CANCEL_PARTIAL`、`has_active_task=True` 后返回；
   - 无目标 → 保持原会话级语义（全部取消 + `_handle_cancel`）。
3. 空串身份不匹配任何非空目标：来源未提供身份的登记项不会被误当作目标。
4. 两条新回执都带 `has_active_task`，并让仓内消费方按 `code` / `has_active_task`
   而不是只按 `intent` 更新状态：`web_ws_transport` 不再把这类回执映射成
   `is_processing=False`，Web 前端不再停流/置空闲，TUI 不再记成错误态。

## 边界（刻意未改）

- **网关的取消仍不带 `request_ids`**。`message_handler._cancel_stream_tasks_for_channel`
  与断连取消是「抢占 / 连接清理」语义，作用域本就是 channel/session，按设计保留；
  服务端的「无身份 → 会话级」分支正是为它们兜底。
- **Relay 侧不做改动**。`sendInterrupt` 的发送契约（15s interrupt gate、stall /
  no-progress / session-busy 三处自动取消）已带目标身份，本次只修服务端的消费侧。
- **断连取消**（`metadata.cancel_source = client_disconnect`）按连接语义清理整个
  session runtime，显式绕过身份匹配；否则会漏掉连接消失后的 runtime 回收。
- **两者同时存活且取消其一**时，会话级清理被跳过：目标执行由 `task.cancel()`
  中止，其流式生成器随取消展开（`process_message_stream` 的 finally 会 cancel 并
  await producer，释放 runtime output lease 并中止在途 round），
  `_handle_stream_impl` 的 finally 负责注销登记。回执因此用
  `code=TARGET_CANCEL_PARTIAL` 表明这不是会话级取消。
  team 模式例外：team round 由 TeamManager 按 session 持有，`cancel_session_runtime`
  是会话级拆除，调用它会连带清理当前 session；在「另一个执行仍在跑」时只能放弃
  定向中止，这是 team round 在目标流取消后仍可能在后台收尾的原因。要彻底解决
  需要 TeamManager 提供按 request_id 的定向取消，属后续独立改动。
- **登记表为空时回落会话级语义**：此时无法区分「目标已结束」与「目标以未登记方式
  仍在运行」，选择保留旧的可停止能力，代价是这类迟到取消仍可能打断未登记的
  unary 执行；已登记执行存在时才有定向保护。
- **`supplement` 携带身份但目标已结束且同 session 仍有其它执行**：回
  `TARGET_NOT_RUNNING` 并丢弃该 `new_input`。把旧执行的补充输入套到当前执行上
  是错的，调用方应改发普通消息。

## 拒绝的方案

- **仅按 `params.request_id` 取消命中任务、其余逻辑不动**：下游 `_handle_cancel`
  仍是会话级，A、B 同时存活时命中 A 依然会连带 abort B。
- **无身份一律拒绝取消**：网关、定时任务、a2a/acp、diagnose 的取消都不带目标身份，
  改成一律拒绝会让这些入口的停止失效。
- **让每个 session 只允许一条活跃流**：会回退 168b8096e 支持的同会话多活跃流
  （团队 / 子代理并发输出）。

## 验证

`tests/unit_tests/agentserver/test_chat_cancel_target_identity.py`：

1. 旧目标取消不取消当前执行、不置停止信号、不调用 `_handle_cancel`，回
   `TARGET_NOT_RUNNING`；
2. 同 session 两条活执行取消 A 只停 A，会话级清理不执行；
3. 目标就是唯一活执行时仍走 `_handle_cancel`（普通停止不收窄）；
4. 未携带目标身份时保持会话级全取消；
5. `request_ids` 集合按交集匹配；
6. 空身份登记项不被当作目标；
7. team 模式下旧目标取消不调用 `cancel_session_runtime`；
8. 登记表为空时回落 `_handle_cancel`（非流式 / 登记窗口的可停止能力）；
9. `TARGET_NOT_RUNNING` 与「只取消目标」两条回执都带 `has_active_task=True`；
10. 断连取消不被目标身份收窄（仍清理本连接全部执行）。

下游状态断言见 `tests/unit_tests/gateway/test_web_ws_interrupt_processing.py`：
`code=TARGET_NOT_RUNNING` 或 `has_active_task=True` 时 `is_processing` 保持 true。

另在 `tests/transport/test_default_path.py` 断言登记项确实记录了本次执行的
request_id。
