---
id: S_22_session-state
title: session.state / ops.session.state 会话运行状态查询契约
type: S
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/extensions_v2
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/extensions_v2/event_types/session_state.py
  - jiuwenswarm/extensions_v2/event_handlers/session_state.py
  - jiuwenswarm/server/runtime/session/query_state.py
  - jiuwenswarm/server/runtime/session/history_context.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/extensions_v2/session_measure/context_usage.py
---

# session.state / ops.session.state

## 1. 能力与输入

`await ops.session.state()` 是当前 Handler 绑定会话的无参异步只读查询，触发 `Event("session.state", {})`。事件输入只能为空 Mapping，不接受 session_id、目标状态或代次；调用对象身份来自平台已绑定的 SessionContext。共享查询链、拒绝、独立副本、重入限制、包归属和 USER 故障隔离复用 [S_08](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md)。不自动通知状态变化，不改变实际 Runtime。

CORE 使用宿主装配注入的 SessionStateReader，读取已有 `AgentRuntime.get_session_snapshot()`，并通过当前租户原活动会话目录和生命周期状态确认可见身份。对 channel_id、user_id 分别校验：两侧都有值时必须相同，仅两侧都缺少该字段时兼容放行，单边缺失或不一致均报 STATE_ACCESS_DENIED；None/空字符串按缺失处理。身份字段由可信宿主业务入口提供，插件不得自行填写或从目标 metadata 猜测调用者身份。metadata 的 session_id 和 Runtime 的 session/channel/execution 代次不得冲突。不得因为查询而创建 Runtime、装载 Agent、调用模型、创建会话目录或补写 metadata。缺失上下文、服务不可用或读取错误不能伪装为 None/ready。

metadata 与生命周期可见性在既有 lifecycle.resource_lock("session", session_id) 内检查，JSON 读取复用 lifecycle.read_json 的有界 Windows sharing-violation 重试；等待发生在工作线程，不能阻塞 Runtime 事件循环。锁使用既有系统侧资源锁文件，不写回 metadata。不存在的会话在获取锁前返回 None。若宿主当前 _agent_manager 与已有 Runtime 的 agent_manager 不同，读取闭包必须报 STATE_UNAVAILABLE；不得为查询调用可能重建 Runtime 的 _execution_runtime()，也不得使用旧协调器的快照冒充当前状态。

原生入口从宿主已确认的 AgentRequest.channel_id/user_id 绑定请求作用域：普通 unary、Runtime 调度 unary、流式 Facade 以及 Deep Adapter 的直接执行入口均把请求交给 history_context_scope。命令入口继承该作用域创建自己的 SessionContext，插件无需收集身份。notify_context_usage 在调度前只复制同会话、仍有效作用域中的这两个字段，异步通知可以使用已经复制的值；不借用其他会话或已结束作用域。请求 params、目标 metadata 均不能补造调用者身份。嵌套的同请求作用域不能替换已绑定的身份。

## 2. 输出与字段不变量

事件返回 `{"value": view_or_none}` 或 `{"deny": nonempty_reason}`，只允许其中一个顶层键。Ops 解包 value 为普通独立数据。view 只允许以下字段，不能附带内部对象或私有资料：

| 字段 | 类型 | 准确含义 / 约束 |
| --- | --- | --- |
| session_id | str | 当前绑定会话 ID；最终 Ops 代理拒绝换成其他 ID |
| loaded | bool | 当前宿主持有运行快照；即使 closed 快照保留也为 true，不表示正在执行 |
| generation | int>=1 或 None | 当前 Runtime 会话代次；loaded=false 时必须 None；不承诺跨 Worker 永久唯一 |
| state | ready / active / quiescing / closed 或 None | 复用 RuntimeSessionState；loaded=false 时必须 None |
| executions | list | 当前快照保留的执行记录；未加载必须 []，非全量执行历史 |
| executions[].execution_id | 非空 str | 执行标识，在数组内唯一，不是会话 ID |
| executions[].state | 枚举 str | queued / running / waiting_for_control / waiting_for_input / succeeded / failed / cancelled |

已有但未加载：`{"session_id":"A","loaded":false,"generation":null,"state":null,"executions":[]}`。不存在、逻辑删除或归档会话返回 None。历史目录存在而无 metadata 不强制迁移；此时只有上下文也没有 channel_id/user_id 声明才可返回兼容视图，有单边身份声明则拒绝。服务不可用和读取失败必须报错，不等价于“未加载”。

`ready` 可带保留终态记录；`active` 包含排队、运行及等待控制/输入；`quiescing` 为当前代次收束；`closed` 为已关闭代次。具体执行状态应读 executions。读取是时点视图，不对 Runtime 内存与磁盘身份检查提供跨介质事务保证，也不查询其他 Worker。USER 改写合法返回值只影响本次视图，不修改真实状态。

## 3. 注册、层级与失败语义

启动时注册 Event 和唯一 CORE，BUILTIN 把代理加入共享 Builder。运行时调用 Ops 后触发同名查询，执行匹配 USER → 共享 BUILTIN → CORE，再逐层返回。USER 可以合法拒绝、在 next 前后记录/处理结果；同名 Handler 读取默认值须用 next，不能递归调用 state Ops。所有最终字段验证后解包，不暴露 Task/Agent/request/error 等 Runtime 私有数据。

| 错误 | 条件 |
| --- | --- |
| RuntimeError / SessionHistoryError | 缺少绑定上下文 / 非法会话 ID |
| TypeError | 额外 Ops 参数或非空事件输入 |
| STATE_UNAVAILABLE | reader/当前宿主 Runtime 不可用，或 Runtime 属于已被替换的管理器 |
| STATE_ACCESS_DENIED | 路径越界；channel_id/user_id 单边缺失或两侧值冲突 |
| STATE_BINDING_MISMATCH | metadata/Runtime/execution 的会话身份、channel 或代次冲突 |
| STATE_READ_FAILED | 磁盘读取/JSON/公开快照结构失败；错误不含内部路径/堆栈 |
| DENIED | 合法 deny；沿用 SessionQueryDenied，原因 1～512 字符 |
| INVALID_QUERY_RESULT | 最终输出不合法或 session_id 换目标 |
| QUERY_REENTRANT / QUERY_DEPTH_EXCEEDED | 活跃调用栈同会话同事件重入 / 深度超过 16 |

带 code 的查询错误为 SessionQueryError；取消继续传播并释放查询调用域。USER 普通抛错或不合法返回按已有 Core 规则隔离，不能代替 deny。

## 4. 实现与验证入口

实施、字段填写示例和完整调用链见 [F_20261207_1540_session-state](../../../features/F_20261207_1540_session-state.md)。示例包位于 `examples/extensions_v2/session_state/`，通过既有 `/session_state` 斜杠命令显式调用，无 UI 或模型依赖。验收使用 `tests/unit_tests/extensions_v2/test_session_state.py` 的真实包管理/Builder/EventBus/AgentRuntime/Coordinator 链，并回归既有七查询和命令装配。

新增能力不修改现有 Runtime 状态机、Core EventBus API、Gateway 或依赖 pin。S_21 编号已由在途配置扩展特性占用，本项使用 S_22，历史文档不重编号。
