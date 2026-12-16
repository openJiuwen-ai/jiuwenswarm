# B_05 · 请求资源清理结束后再发送流终态

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_05 / stream-terminal-after-request-cleanup |
| 修复日期 | 2026-12-04 |
| 关联缺陷 | BUG20261204431325 |
| 关联模块 | `agent_adapter/interface_deep.py` |
| 关联规约 | [S_01 · N13 / P6](../specs/S_01_agent-instance-lifecycle.md) |

## 现象与根因

同一会话连续回答权限卡和大纲卡时，Relay 需要等前一次续跑真正结束再发送下一次。
原 adapter 先转发 session 子流的 `is_complete=True`，随后才进入 `finally`，
执行 request-scoped MCP 清理。因而网关已经报告暂停或完成时，上一请求仍可能
保留 MCP 注册/请求资源，后续注册和清理可能交叠；仅在消费方等待终态不能消除这一竞争窗口。

公开流 wrapper 和父 adapter 的委托流也没有显式关闭所有权。消费者提前调用
`aclose()` 后，委托生成器可能尚未退出，其清理依赖后续生成器终结。
本修复只处理请求资源与终态的先后顺序；同一中断中答案的归属另见 harness
[B_18](../../../../agents/harness/docs/bugfix/B_18_deepresearch-resume-input-ownership.md)。

## 修复与接口契约

session-scoped `process_message_stream_impl` 暂存当前 `request_id` 的
`is_complete=True` 帧，等自身流及插话绑定收尾；父 adapter 再暂存同一终态，
等当前请求 MCP 清理完成后发送。普通进度、问答卡及其它请求的帧继续即时转发。
两层委托都使用 `aclosing`，提前关闭时按“子流关闭 → MCP 清理”同步收尾。
本请求执行/清理抛错或取消时继续向上抛出，不发送暂存成功帧。
空闲会话回收在终态之后执行，维护异常记录日志，不覆盖当前请求结果；
未修改锁、超时或 MCP 清理自身的容错策略。

生产者为 Jiuwen adapter，消费者为 Relay 的续跑队列，经既有 AgentResponseChunk / E2A
网关流传输；字段和协议版本不变。内部暂停仍以 `is_complete=True`、
`chat.invocation_paused` 和 `awaiting_user_input=True` 表示；网关会将它转成
非 final 的暂停事件，Relay 必须匹配当前请求并识别该事件，不能只等 wire final。
消费方排队修复与本资源边界配套；回滚任一侧需重新评估连续作答竞争窗口。

## 回归证据

`test_stream_mcp_completion_boundary.py` 通过公开生产入口，分别实例化 Deep 与
Flash adapter；仅替换 session 子执行与 MCP 外部资源，用事件屏障控制清理时机。
覆盖正常完成、再次暂停、执行报错、普通进度/问答卡/异请求终态不被阻塞、清理抛错、
清理阶段取消、子流在终态后抛错/取消，以及 `aclose()` 同步关闭子流。测试不调用模型或外部 MCP 服务。

修复前，新增测试 14 项全部失败：终态在清理屏障释放前已可见，清理异常或取消前
已发出成功帧，提前关闭未同步释放委托流。修复后，原 Flash 同步释放测试不再
需要 `xfail`，其原有断言完整保留。

独立审查另发现，最初在最外层缓存到整个私有流结束，会把无关空闲会话回收
也作为成功前置条件。新增 6 个回归先全部失败：慢回收阻塞终态，回收抛错丢失
成功结果。收窄后，本文件共 24 项，并与既有 Flash / 请求 MCP 测试共同通过
**139 项**。除上述 6 项外，另补了 4 项子流在终态后抛错/取消的覆盖。

在按 `uv.lock` 同步的 `.venv` 中，当前定向验证命令：

```bash
deepresearch_test_data=$(mktemp -d /tmp/deepresearch-boundary-verify-XXXXXX)
JIUWENSWARM_DATA_DIR="$deepresearch_test_data" .venv/bin/python -m pytest \
  tests/unit_tests/agentserver/test_stream_mcp_completion_boundary.py \
  tests/unit_tests/agentserver/test_flash_request_scope.py \
  tests/unit_tests/agentserver/test_request_scoped_office_claw_mcp.py \
  -q -o addopts='--asyncio-mode=auto'
```

联合验证在以上三个文件外，增加全部 `test_chat_interrupt_*`、
`test_chat_steering_core_integration.py`、`test_interface_deep_stream_outbound.py`、
`test_mcp_chat_runtime_params.py`，以及输入归属修复的
`test_deepresearch_execute_tool.py`、`test_deepresearch_main_agent_core.py`。
这些测试验证本地生产入口及真实 AgentCore 行为，不替代 Relay 与 Jiuwen 联合运行的
登录、连续作答和真实模型交付验收。
