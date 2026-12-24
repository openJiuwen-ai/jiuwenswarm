---
id: F_20261207_1540_session-state
title: session.state / ops.session.state 会话运行状态只读查询
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/extensions_v2
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/extensions_v2/event_types/session_state.py
  - jiuwenswarm/extensions_v2/event_handlers/session_state.py
  - jiuwenswarm/extensions_v2/handler_ops/session_ops.py
  - jiuwenswarm/extensions_v2/query_dispatch.py
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/server/runtime/session/query_state.py
  - examples/extensions_v2/session_state/extension.py
  - tests/unit_tests/extensions_v2/test_session_state.py
  - jiuwenswarm/server/runtime/session/history_context.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/extensions_v2/event_types/context_usage.py
designs: []
design_note: 用户已确认本地《会话状态查询方案.html》的 01、04、05、06、08 节并要求开发；没有独立 D 标识，不补造历史设计编号。
path_time: '15:40'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261207_1540_session-state.md 的原日期；固定
  Git 来源见 migration_revision / migration_blob。
path_topic: session-state
path_date: '2026-12-07'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261207_1540_session-state.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: e00ac3472f0b42f3ca0586d6ff0f0a0ade972d0d
  migration_sha256: fa1dca85e6729d945f2a3b823448b83eb28e71ca7c38c4eb31c5f555f2030921
- migration_source: .agents/agent-docs/features/F_20261207_1540_session-state.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: e00ac3472f0b42f3ca0586d6ff0f0a0ade972d0d
  migration_sha256: fa1dca85e6729d945f2a3b823448b83eb28e71ca7c38c4eb31c5f555f2030921
migration_source: .agents/agent-docs/features/F_20261207_1540_session-state.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: e00ac3472f0b42f3ca0586d6ff0f0a0ade972d0d
migration_sha256: fa1dca85e6729d945f2a3b823448b83eb28e71ca7c38c4eb31c5f555f2030921
---

# session.state / ops.session.state 特性说明

| 项 | 值 |
| --- | --- |
| 创建日期 | 2026-12-07 |
| 实施范围 | AgentServer 会话运行状态查询；不包含会话标签 |
| 主责规约 | [S_22_session-state](../specs/jiuwenswarm/extensions_v2/S_22_session-state.md) |
| 公共查询链 | [S_08](../../../jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md) |
| 对比基线 | 官方 develop `6ce732dfc5602b206b5dc237281e7acb7e8859ba` |

## 1. 范围、状态与依据

新增无参异步方法 `ops.session.state()` 及同名查询事件 `session.state`，读取当前 Handler 绑定会话在当前宿主中的运行快照。用户可以从已有业务事件的 Handler 调用，不必修改 Adapter 或自行收集 SessionContext。查询不会开始一次模型执行，也不会为查询装载 Agent、创建会话目录或补写 metadata。

方案来自用户确认的《会话状态查询方案.html》。沿用现有七项查询的 Ops → EventBus → USER → BUILTIN → CORE 机制；Core、Gateway、协议及依赖版本均不修改。`session.state` 是本项目新增契约，字段采用本仓已有 Runtime 枚举，不宣称是 Claude Mods 原封不动的同名 API。它是主动查询，不是状态变化通知。

## 2. 能力说明与状态口径

状态事实源是已有 `AgentRuntime.get_session_snapshot(session_id)` → `RuntimeSessionCoordinator.snapshot_session(session_id)`。平台服务把不可变快照投影为公开字典，不维护第二份状态机。当前宿主可以保留 `closed` 快照，因此 `loaded=true` 表示快照存在，不表示 Agent 一定正在工作。

| 查询情况 | Ops 返回 | 含义与消费方式 |
| --- | --- | --- |
| 会话存在、当前宿主有快照 | 完整状态对象 | 查看 state；要判断排队、执行或等待输入，继续查看 executions |
| 会话存在、当前宿主没有快照 | loaded=false 的对象 | generation/state 为 None，executions 为 []；不能据此判断其他 Worker 的运行状态 |
| 会话不存在，或已被生命周期标记为删除/归档 | None | 当前租户活动会话不可读；不要显示为 ready |
| Runtime 服务缺失或读取失败 | 异常 | 不用 loaded=false 或 None 掩盖基础设施错误 |

Session 的四种状态：`ready` 为当前没有活跃执行；`active` 为有排队、执行或等待中的工作；`quiescing` 为正在收束该代次、停止接受新工作；`closed` 为该代次已关闭。`ready` 也可能带保留的已完成 execution，并不要求 executions 为空。

Execution 状态沿用平台的 `queued`、`running`、`waiting_for_control`、`waiting_for_input`、`succeeded`、`failed`、`cancelled`。`waiting_for_control` 表示等待审批、问题回答等控制输入；`waiting_for_input` 表示保留的持久执行等待下一轮输入。后二者与整个 Session 是否 active 是不同层次。

## 3. 事件契约

### 3.1 触发点与完整调用链

```text
Worker 启动装配
  → assembly 注入 SessionStateReader；读取既有 server._runtime，绝不调用可能创建 Runtime 的入口
  → 注册 session.state 的输入/输出校验、匹配函数及 session_state_core
  → ops.build：CORE 创建 Builder，BUILTIN 登记 session.state 方法代理
  → 后续每个 Handler 的 Ops 由 Core Builder.build 绑定当前 SessionContext 和包身份

用户在会话 A 输入 /session_state（示例包已安装）
  → 原有斜杠命令业务入口确认 A，构造并传入可信 SessionContext(A)
  → dispatch_server_run_command → bus.trigger(server.run_command, context_A)
  → 示例包 on_command 收到本次 Ops，await ops.session.state()
  → Builder 登记的方法代理把当前 Ops 交给 session_query_method
  → dispatch_session_query：读取 ops.session_context，检查空参数、调用域与重入
  → await bus.trigger(Event("session.state", {}), context_A)
  → USER on_query：可以记录、拒绝或修改返回视图；默认 await next_handler(event)
  → 共享 BUILTIN：计时、继续 next，返回独立数据副本
  → CORE session_state_core：取得绑定上下文，await reader.read(context_A)
  → 已有 AgentRuntime.get_session_snapshot(A) → coordinator.snapshot_session(A)
  → 在线程中只读确认当前租户的会话目录、生命周期和 metadata 身份
  → 校验快照 session_id/代次/channel，投影公开字段，返回 {"value": 状态或 None}
  → 逐层返回 BUILTIN / USER
  → 查询代理校验最终结构和目标会话，解包 value，返回独立字典或 None
  → 外层 on_command 把 JSON 放入 ServerRunCommandResult.text，原命令链返回
```

只有显式调用 Ops 才开始查询链。外层可以是已提供有效会话上下文的事件，但宿主还须满足下节 channel_id/user_id 的双边一致规则；仅有 session_id、缺少目标记录已声明的身份时会明确拒绝。这里的示例不需要 UI 渲染。普通函数可以接收 Handler 传入的 Ops，再 await 查询；普通函数没有 Ops 时，EventBus 不会替它猜测目标会话。

### 3.2 输入字段：填写什么、谁提供

```python
state = await ops.session.state()             # 插件调用：没有参数
Event("session.state", {})                    # 代理生成：输入为空 Mapping
await bus.trigger(event, trusted_context)     # 平台已有业务入口提供上下文
```

| 字段 / 位置 | 类型 / 默认值 | 准确含义与作用 | 应该填写什么 / 示例 | 用户能否修改 |
| --- | --- | --- | --- | --- |
| Ops 方法参数 | 无 | 查询本次 Handler 已绑定的会话 | 直接 state()；不填写 session_id、channel、state 或 generation | 不接受额外参数 |
| event.event_input | 空 Mapping；必有 | 同名查询事件的公开输入 | {}；不能在这里传另一个会话或目标状态 | 只能保持空映射 |
| ops.session_context | Core 只读属性 | 当前 Handler 的会话身份入口；不是一个 await 方法，不负责收集上下文 | 平台提供，插件直接使用本次 Ops | 不可重新绑定 |
| context.session_id | str；必须有效 | 平台确认的当前会话 ID，CORE 用它查快照和活动目录 | 例如 session-a；由已有命令/业务入口传入 | 不作为插件参数 |
| context.metadata.channel_id / user_id | 平台身份资料；与目标记录逐项核对 | 两侧有值须相同；只允许两侧都缺少同一字段时兼容，单边缺失或不同即拒绝 | 例如 web / alice；来自宿主已确认的 AgentRequest，原生命令继承请求作用域；用量通知在调度前复制同会话身份，插件不用填写 | 不可改写可信绑定 |
| 当前 TenantContext | 平台请求作用域 | 决定已有路径解析器读取哪个租户的活动会话目录；随 to_thread 传递 | 宿主在业务边界绑定，插件不填写 | 不由查询参数选择 |

session_id 缺失或非法会失败，不会降级查询“默认会话”。有会话 ID 不代表请求已获访问授权；本入口依赖平台在业务边界确认并绑定真实目标，保留现有租户路径与归属校验。

### 3.3 输出字段：代表什么、如何消费

事件成功分支只含 `value`，拒绝分支只含 `deny`；二者不能并存。Ops 自动解包 value，调用者直接读取 `state["loaded"]`，不要再读取 `state["value"]`。

| 输出字段 | 类型 / 必填性 | 准确含义与作用 | 内容与消费示例 |
| --- | --- | --- | --- |
| value | Event 层；对象或 null | 查询事件统一封装，Ops 返回里面的对象或 None | {"value": {...}}；查询不到为 {"value": null} |
| value.session_id | str；对象内必有 | 实际查询的绑定会话 ID，最终代理校验不能改成另一个目标 | session-a；不是 execution_id |
| value.loaded | bool；必有 | 当前宿主是否持有该会话 Runtime 快照 | true 才有 generation/state；false 不表示其他 Worker 也未加载 |
| value.generation | int>=1 或 null；必有 | 当前 Runtime 中会话实例的代次 | 关闭再登记可能由 1 到 2；不是持久版本或跨 Worker 全局编号 |
| value.state | 四种 Session 枚举之一或 null；必有 | 该代次整体运行生命周期状态 | active；未加载时必须 null |
| value.executions | 数组；必有 | 当前快照仍保留的执行记录，只返回公开身份与状态 | [] 为无记录；既可有活跃任务，也可有保留的终态记录，不是全量历史 |
| value.executions[].execution_id | 非空 str；每项必有且不重复 | 一次执行的稳定标识，用于区分同会话的多个执行 | execution-1；不是 session_id，也不暴露 request_id |
| value.executions[].state | 七种 Execution 枚举之一；每项必有 | 这一条执行当前状态 | waiting_for_input；可用于展示“等待输入” |
| deny | Event 拒绝分支；非空 str，去空白后 1～512 字符 | USER 明确限制本次查询的原因，Ops 转为 SessionQueryDenied | STATE_DISABLED；不返回虚假的空闲对象 |

Ops 返回示例：

```json
{
  "session_id": "session-a",
  "loaded": true,
  "generation": 2,
  "state": "active",
  "executions": [
    {"execution_id": "execution-1", "state": "waiting_for_input"}
  ]
}
```

已有但未加载的完整对象：

```json
{"session_id":"session-a","loaded":false,"generation":null,"state":null,"executions":[]}
```

不存在的会话：Ops 返回 Python `None`，序列化为 JSON `null`。不返回 Agent、Task、工具、异常堆栈、请求正文、用户资料或完整 metadata。所有结果是调用时视图；读取 Runtime 后检查磁盘身份，不承诺跨内存和磁盘的事务快照，后续状态可以立即变化。

### 3.4 USER / BUILTIN / CORE 分工与订阅

| 层 | 默认职责 | 扩展可以做什么 |
| --- | --- | --- |
| USER | 平台不自动添加用户策略，安装包订阅后执行 | next 前记录查询、返回 deny；next 后检查或返回合法视图。修改只影响返回数据，不能控制实际会话 |
| BUILTIN | 复用共享查询观察器，计时并继续 next，返回独立副本 | 本特性不增加另一套策略或状态缓存 |
| CORE | 校验可信绑定、调用注入的 reader、包装 value | 使用现有 Runtime 查询事实；不启动 Agent、不持久化状态、不主动推送 |

```python
def register(self, registrar):
    registrar.register_event_handler("session.state", self.on_state, {}, "user")

async def on_state(self, event, ops, next_handler):
    # 在同名查询 Handler 内取默认值用 next，不能再次调用 ops.session.state()。
    result = await next_handler(event)
    return result
```

## 4. 方法契约

### 4.1 ops.session.state()

```python
async def read_current_state(ops):
    view = await ops.session.state()
    if view is None:
        return {"exists": False}
    return {"loaded": view["loaded"], "state": view["state"]}
```

`read_current_state` 是普通辅助函数，不是新 Ops。由已有业务 Handler 把本次 Ops 传进来即可。Builder 在启动时登记能力目录，Core 在实际调用每个 Handler 前用包身份和本次 SessionContext 创建 Ops；没有在 Ops 里缓存一份全局会话状态。

### 4.2 错误与可改写边界

| 错误 | 触发条件 | 调用者如何处理 |
| --- | --- | --- |
| RuntimeError | 当前 Handler 没有绑定 SessionContext | 改用平台支持且提供会话的入口，不自己猜 ID |
| TypeError | 给 state 传额外参数，或事件输入不是空映射 | 删除参数；查询目标来自绑定上下文 |
| SessionHistoryError | 绑定的会话 ID 非法 | 平台修复入口身份，不触碰目标目录 |
| STATE_UNAVAILABLE | 宿主没有注入 reader、现有 Runtime 不可用，或与当前管理器不匹配 | 视为服务不可用，不视为会话未加载；查询不重建 Runtime |
| STATE_ACCESS_DENIED | 路径越界，或 channel_id/user_id 单边缺失或不一致 | 保持现有访问边界；宿主修复身份绑定，插件不自行补造身份 |
| STATE_BINDING_MISMATCH | metadata/Runtime/execution 的会话或代次不一致 | 平台绑定或快照异常，不消费混合结果 |
| STATE_READ_FAILED | metadata 损坏/读取失败，或快照结构不合法 | 保留失败，错误不包含内部路径和堆栈 |
| DENIED | USER 返回合法 deny | 捕获 SessionQueryDenied，按 reason 处理 |
| INVALID_QUERY_RESULT | 最终返回结构不合法，或 USER 试图换 session_id | 丢弃结果；不让其他会话视图冒充当前目标 |
| QUERY_REENTRANT / QUERY_DEPTH_EXCEEDED | 活跃查询中重入同一会话同一查询，或超过共享深度 16 | 使用 next 取得默认值，避免 Ops 循环调用 |

带 code 的错误沿用 SessionQueryError。取消继续传播，不返回成功空值。USER 普通抛错/无效输出遵循既有 Core 隔离规则，可能回落默认 CORE；明确拒绝必须返回合法 deny，不能依靠抛错阻止查询。

## 5. 接入与兼容方案

实现入口：`handler_ops/session_ops.py` 登记代理；`event_types/session_state.py` 定义并注册契约；`event_handlers/session_state.py` 包装默认读取；业务读取位于 `server/runtime/session/query_state.py`，不把 Runtime 业务放入 event_types。

assembly 注入 reader，其闭包每次读取宿主已有 `_runtime.get_session_snapshot`，先核对 Runtime 与当前 `_agent_manager` 的归属；管理器已经替换而 Runtime 尚未更新时返回 STATE_UNAVAILABLE，不创建替代 Runtime，也不查询旧协调器。该只读接口和 Snapshot 类型在 develop 已存在；不引入未合入 Core 符号，不修改 EventBus 公共接口或依赖 pin。平台必须在拥有 Runtime 的同一事件循环调用；磁盘身份读取放入 `asyncio.to_thread`，避免阻塞 Runtime 循环并保留现有 TenantContext。

目录确认复用原 `resolve_session_dir(create=False)`，生命周期和 metadata 在既有 session 资源锁内读取；复用 lifecycle.read_json 的有界 Windows 共享冲突重试，不调用会触发历史推断/补写的迁移入口。历史目录没有 metadata 时仍不强制迁移，但只有上下文也未声明 channel_id/user_id 才兼容查询；单边身份声明拒绝。已有 metadata 声明身份时，宿主必须在可信上下文中传入相同资料，插件只使用宿主已绑定的 Ops；不从目标记录反推调用者身份。没有 cwd、model 或用量快照仍可查询。新增校验仅影响 state，原七项查询、跨会话发送、生命周期事件或会话列表接口保持原契约。

可安装示例源码位于 `examples/extensions_v2/session_state/`；四个文件放在 ZIP 根目录，通过现有 `extensions.v2.install` 安装。安装后向目标会话发送 `/session_state`，`server.run_command` 的 USER Handler 显式调用 Ops，返回 JSON。示例不自动安装，不修改 UI。

## 6. 验收与未决问题

2026-12-07：Windows / Python 3.11，使用当前 develop 声明的 Core `15aacd524a42f900a2836484e63cbec7f7fb6d72`、Gateway `1055ba2991c6aa5be523735e6c5a6f2630456bc6`、Protocol `15146004031aa4b8328b944491d6c3b8473bcfea`、Runtime foundation `70548ece15a0080da705237ae5900883678f1940` 源码。没有更新依赖声明。

实际验收使用真实 Registry、包安装/卸载、共享 Builder、EventBus、AgentRuntime 和 RuntimeSessionCoordinator；执行工作为可控异步函数，传输宿主为测试替身。验证范围包括 ready/active/等待控制/等待输入/完成/关闭/重新登记代次/收束、多执行与两会话隔离、已有未加载与缺失、身份和损坏数据错误、拒绝与递归限制、取消恢复、真实 ZIP 示例经过斜杠命令分发入口返回 JSON。独立校验 metadata 未改写、未知会话目录未创建、Runtime initializer 未执行。

定向验收与回归 **121 项通过，无失败或跳过**，覆盖新增 state 及现有查询、Ops、assembly、run_command 消费者。正常开发环境的等价命令：

```bash
python -m pytest tests/unit_tests/extensions_v2/test_session_state.py tests/unit_tests/extensions_v2/test_session_query_events.py tests/unit_tests/extensions_v2/test_session_ops.py tests/unit_tests/extensions_v2/test_assembly.py tests/unit_tests/extensions_v2/test_server_run_command.py -q -o addopts= --asyncio-mode=auto -o log_cli=false
```

本次实际由隔离启动脚本设置上述依赖源码路径后执行同一组 pytest 用例，结果为 `121 passed in 34.52s`。日志及 JUnit XML 位于本地 `artifacts/session-state-development-20261207/pytest.log`、`pytest.xml`；完整环境命令保存在该验收目录，未把机器私有路径或测试数据提交到仓库。

此证据不代表浏览器、跨进程完整 Worker/Front、真实模型、企业部署或远端 CI 验收；没有改动这些执行链。Windows 测试数据根使用隔离目录和非管理员 NTFS Junction，未改变生产路径迁移逻辑。代码、依赖或装配发生实质变化时须重验受影响路径；后续纯文档修订不作为新业务验收。

### 2026-12-07 CodeCheck 类型判断修订

按 G.TYP.08 将 loaded、generation 的类型判断统一改为 isinstance；generation 仍显式排除 bool，避免 Python 的 bool 继承 int 导致 True 被当成代次 1。既有无效输出用例覆盖 loaded=1 和 generation=True 的拒绝，原正常状态及未加载分支保持。

修订后同一组定向回归为 **121 passed in 51.88s**，日志和 JUnit XML 位于 `artifacts/session-state-development-20261207/codecheck-fix/`。未运行本地静态检查，远端 CodeCheck 结果须以新提交的重跑为准。

### 2026-12-08 四条评审意见修订

四条行内意见涉及三类问题，其中 207580189、207690403 同指 metadata 无锁读取；207580193 指身份单边缺失仍放行；207580202 指管理器替换后可能读取旧 Runtime。

- metadata 读取置于既有 lifecycle session 资源锁内，并复用 read_json 的有界 Windows 共享冲突重试；不迁移旧 metadata、不创建会话目录。并发验收由持有真实文件锁的写入线程执行 atomic_json，验证查询先等待、再读取新版本；另用一次受控 PermissionError 验证共享冲突重试。
- channel_id/user_id 逐字段收紧：两侧有值须一致，只有两侧都缺少同一字段才兼容，单边缺失拒绝。旧历史目录兼容也遵守该规则；宿主入口未提供所需可信身份时会得到 STATE_ACCESS_DENIED，插件不能从目标记录猜测调用者身份。此项替代原第 6 节历史验证时的宽松缺字段行为，不将旧通过记录当作新规则的证明。
- 快照闭包核对 Runtime 与当前管理器归属，过期时明确 STATE_UNAVAILABLE；验证旧 getter 和 _execution_runtime 均未被调用、已有 Runtime 未被查询重建，宿主换成匹配的 Runtime 后可正常读取。

新增 9 个参数化行为用例，包含两种字段的单边/双边缺失；原有两会话及旧目录用例同步到新契约。新 state 验收与既有七查询、Ops、assembly、run_command 回归共 **130 passed in 60.01s，无失败或跳过**。证据位于 `artifacts/session-state-review-20261208/candidate/pytest.log` 与 `pytest.xml`，沿用本节记录的依赖 pin、隔离数据根和进程内真实装配范围。远端意见仅在代码推送、PR HEAD 核验后标为已解决；状态同步不能代替远端 CI 通过。

### 2026-12-08 原生请求入口可用性验证与补齐

在 f198815d8 上将验证入口前移到真实 Facade 的 process_message / execute_message → Deep Adapter 原命令方法 → 已安装 ZIP 的 USER Handler，复现两项失败：原生 AgentRequest 已含 channel_id/user_id，但请求作用域未将身份放入 SessionContext，严格校验报 STATE_ACCESS_DENIED；USER 故障隔离后进入了原生命令回退。此前 130 项包含人工提供完整上下文的查询验证，不能证明这一原生入口可用，原验证记录保留其实际范围。

补齐请求作用域的身份传递：history_context_scope 的可选 request 仅取宿主 envelope 属性，不读 params 或目标记录；Facade 的普通/Runtime unary 和 stream、Deep Adapter 直接 unary/stream 共用同一作用域机制，已有工作区和模型资料继续保留。notify_context_usage 在异步调度前复制同会话有效作用域的身份，作用域结束或目标不同则不借用身份。严格查询校验保持原样。

新增普通 unary、Runtime 调度 unary、stream 三个原生入口的正常用户和错误用户用例，实际安装 ZIP 后解析 /session_state 的 JSON；请求 params 中伪造的身份不能覆盖 envelope，正常用户不走 native 回退，错误用户不能获得状态。另验证用量通知的有效/失效/其他会话三种作用域，以及嵌套/外来请求不能替换身份、请求结束后绑定释放。回归命令、查询、装配、用量通知和历史上下文共 **292 passed in 69.79s，无失败或跳过**，证据位于 `artifacts/session-state-usability-20261208/after/pytest.log`、pytest.xml 及 cases 下的 command-receipt.json。实际 Facade 与 Deep Adapter 命令处理器、Registry、Builder、EventBus、Runtime 均被执行；Facade 后续工作路由为只处理命令的受控子类，未启动模型、Gateway/Worker 跨进程或浏览器。该范围不冒充完整产品端到端验收。

额外执行真实 Facade 消费者与 AgentServer 用量回归 `test_adapter_execution_services.py`、`agentserver/test_context_usage.py`，**37 passed in 6.37s**；与上述 292 项没有重复用例，合计 **329 项通过**。额外日志位于同一验收目录的 facade-regression/，不以该结果宣称实际模型或浏览器验收。

## 7. 参考资料

- [当前规约 S_22](../specs/jiuwenswarm/extensions_v2/S_22_session-state.md)
- [公共查询规约 S_08](../../../jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md)
- [既有 session.append 文档格式](../../../jiuwenswarm/extensions_v2/docs/features/F_16_session-append.md)
- [示例插件 README](../../../examples/extensions_v2/session_state/README.md)
- [真实查询与包安装测试](../../../tests/unit_tests/extensions_v2/test_session_state.py)
- `jiuwenswarm/runtime/service.py` 的 get_session_snapshot 与 `runtime/session/coordinator.py` 的 snapshot_session：已存在的只读事实源。
