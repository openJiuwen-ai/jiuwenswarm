# 会话历史 Ops 与追加事件规约

| 项 | 值 |
| --- | --- |
| 编号 | S_06 / session-history-ops |
| 最近修订日期 | 2026-12-10 |
| 关联特性与字段填写手册 | [F_16 追加](../features/F_16_session-append.md) / [F_18 查询](../features/F_18_session-messages.md) |

本规约维护稳定边界和不变量。[F_16 第 3 节](../features/F_16_session-append.md#3-事件契约)逐字段说明事件输入、message/origin 嵌套字段和输出；[第 4 节](../features/F_16_session-append.md#4-方法契约)说明 append 参数、默认值、填写示例和迁移。[F_18 第 4 节](../features/F_18_session-messages.md#4-方法契约)独立说明 messages 的无参数调用、消息数组字段和错误；两份 feature 共用本规约，不复制另一套不变量。追加类型实现于 event_types/session_history.py，查询协议实现于 event_types/session_queries.py，不另维护一份完整 Schema。

## 1. 公开接口

事件 `session.append` 输入为 `SessionAppendInput(message, door, origin, uuid)`，message 为 `SessionAppendMessage(type, content, role=None, name=None, is_meta=False, tool_call_id=None, tool_calls=None)`，origin 为 `SessionAppendOrigin(kind, name, entry)`。固定字段不得改写，只有原位置 text 块的 text 可改；同样数量/顺序的媒体和未知块保持。具体类型、枚举、填写责任与例子见 F_16 第 3.2 节。

默认事件输出为 `SessionAppendResult(status, session_id, message_id, message=None, reason=None, uuid=None, history_record=None)`；方法返回其独立字典。message 是实际公开消息视图，history_record 是实际产品记录，二者不混用。合法拒绝是 `SessionAppendRejection(reason)`，仅自己的 note、next 前允许；拒绝回执 message/uuid/history_record 均为 None。

`ops.session.append(note)` 接受新格式 `{id, message}` 或兼容旧格式 `{id, role, content}`；同一原请求必须连参数格式一起保持重试。新 message 只允许 user/assistant/system 文本消息，不能制造工具调用/结果或媒体。平台固定会话和包身份、来源和行 uuid；追加 transcript_only，不启动 Agent。旧事件字段 content/source/role/message_id 已被结构化输入替代，旧回执 message 的产品记录应改读 history_record。

`transcript_only` 留档不形成等待完成的原生请求，不要求伪造 `chat.request_completed`。完成历史投影不将其计入已完成用户请求，也不得让它阻断后续真实请求的连续完成前缀；原始历史中的留档消息保留。

`ops.session.messages()` 现在触发 `session.messages` 查询链，返回最近最多 4096 项、按旧到新排列的 role/text/toolUses/toolResults 数组；没有 limit/cursor 参数或 page 包装。未知历史为空数组，读取故障不冒充空数组。逐字段解释见 F_18，公共封装和拒绝协议见 [S_08](S_08_session-query-events.md)。

底层产品历史分页服务自 2026-12-09 起以 `ops.session.history(limit=50, cursor=None)` 公开，返回从新到旧的原始历史行、游标和历史替换版本号；它是直接读取方法，没有同名查询事件。契约见[第 6 节](#6-sessionhistory-分页读取)。

## 2. 平台覆盖

主会话异步 run_history_io(append_history_record, **kwargs)、history.append_record RPC 和 append Ops 在过滤、构建、生命周期预检后，实际提交前进入 Worker 事件链。平台异步入口支持 content 为 BaseMessage，并保留原生快照；已有产品流记录照常适配。同步后台、Team/子 Agent 保持原路径；不宣称所有 Core 消息写入已经覆盖。

event_types 只定义/校验/注册，history_events 触发，history_message 适配并合并，session_append_core 实际提交。用户扩展安装模块/Handler 即可，不应修改平台 Adapter 收集身份或绕过可信入口直接构造写入事件。

## 3. 不变量

- SH-01：messages/append 由已有 ops.build BUILTIN 登记，Builder 绑定每次 Handler 的可信上下文；messages/append 分别另起 session.messages/session.append 事件，agent-core 无变化。
- SH-02：目标会话、包归属、代次、原记录及原输入来自平台调用封装，不从可改写字段决定。上下文入口 ops.session_context 是 Core 已有只读属性。
- SH-03：Hook 前生命周期预检，提交锁内复验同一 generation；不持文件/队列锁运行 USER，实际 I/O 在后台线程。
- SH-04：先排空既有写入，再在文件/生命周期锁内查重提交。成功回执在文件关闭之后产生，不把队列受理当作持久化成功。
- SH-05：追加链追加链追加链同调用重复 next 复用真实回执；按包/会话/稳定 id 持久去重。同请求的多条普通历史记录不合并，原产品 id 分组语义保留，新增 uuid 提供行身份。
- SH-06：写入开始后取消先排空再传播 CancelledError；I/O 回滚失败报 APPEND_OUTCOME_UNKNOWN，同原 id/原参数重试确认，不声称无副作用。
- SH-07：查询和追加只要求有效会话身份；不要求 cwd/root/model 或用量事件。不会发送新输入或自动渲染 UI。
- SH-08：平台事件收集可用的会话目录和模型快照，原生实际绑定与保存信息区别沿用既有 Ops 契约；未知不兜底其他会话或进程目录，作用域退出后失效。
- SH-09：message 的类型、角色、名称、meta 标记、工具关联、内容块数量/顺序和非 text 字段固定；uuid/door/origin 固定。只改现有文本；非法 USER 输入/输出依 Core 故障隔离继续原有效链。
- SH-10：扩展 note 可在 next 前显式拒绝，平台/RPC 历史不可被 USER 拒绝。真实 CORE 回执最终有效，后置伪造/修改不能撤销或替换已存事实。
- SH-11：公开工具正文改写同步 rendered_result；原始 result 和宿主元数据保留。BaseMessage 改写只合并待存快照，不原地修改调用者对象，不保证当前活跃模型输入同步变化。
- SH-12：history 由同一 ops.build BUILTIN 登记为直接方法，不另起事件，Handler 不能拦截或替换其结果；它只读取绑定会话，不追加或改写历史行、不触发模型。唯一的写入是首页把只有旧 history.json 的会话转为 history.jsonl，转换失败时原文件不变，也不留下空的 history.jsonl。
- SH-13：history 的 revision 在读取页面前取得，首页的 revision 不会新于该次读取的行。每个 next_cursor 携带首页的 revision，后续页在读取前或读取后发现 revision 不同即报 SNAPSHOT_CHANGED；同一次读取的后续页只读首页快照，快照失效同样报 SNAPSHOT_CHANGED，不混入替换后文件的行。
- SH-14：宿主团队配置 hide_dm 为真时，history 不返回非广播的 Team 消息行。该值在装配时读取一次，与 ops.team 查询共用，调用方不能用参数改变。

## 4. 失败与兼容

没有 SessionContext 抛 RuntimeError；SessionHistoryError.code 区分 INVALID_SESSION、SESSION_NOT_FOUND、INVALID_MESSAGE、INVALID_MESSAGE_LIMIT、INVALID_CURSOR、SNAPSHOT_CHANGED、APPEND_ID_CONFLICT、APPEND_REENTRANT、HISTORY_IO_FAILED、APPEND_OUTCOME_UNKNOWN、APPEND_BUS_UNAVAILABLE、APPEND_CONTEXT_REQUIRED、APPEND_RESULT_INVALID 等。生命周期错误保留原 code，错误不包含原始记录/文件内容。

新公开事件/回执在未合入 PR 内迁移，旧 append 方法字符串参数保留；旧历史格式不强制迁移。旧 JSON 写入模式保留既有写行为；history 与底层分页 helper 在该模式下报 HISTORY_FORMAT_UNSUPPORTED，公开 messages 数组不接收游标。历史查询空结果不等于错误，保存文件成功不保证所有派生元数据原子提交或 fsync 断电耐久。

追加事件/方法的字段、运行链、迁移见 F_16；只读 messages 的数组字段、查询事件和独立用户包见 F_18；分页读取 history 的参数、返回值和错误见第 6 节。联合示例仍见 session_history_audit README，历史验证分清两份文档各自覆盖范围。本次不引入 agentId/Team 范围，不恢复 server.request.handle，新增同名消息查询事件，机制见 S_08。


## 5. session.messages 当前公开字段

### session.messages：输入

| 字段 | 类型 / 默认 | 谁填写 | 含义与边界 | 怎样填 / 例子 |
| --- | --- | --- | --- | --- |
| 方法参数 | 无 | 调用者不填写 | 查询已绑定会话，不接受 session_id、路径、模型名或包 ID | 直接调用 await ops.session.<方法>() |
| Event.event_input | 空映射 {} | Ops 代理自动构造 | 查询 Handler 收到空参数对象；不是 SessionContext，也不携带可改写目标身份 | 注册时使用 match_pattern={} |

### session.messages：返回值字段

| 字段 | 类型 / 出现条件 | 谁提供 | 准确含义 | 消费方式 / 例子 |
| --- | --- | --- | --- | --- |
| 方法返回 / value | list[dict]，最多 4096 项 | 平台 CORE 或查询 Handler | 最近保留消息，从旧到新；缺少历史时 []。没有 page 包装、cursor、snapshot_id 或 has_more | 最近五条用 messages[-5:]；最后一条用 messages[-1]（先判断非空） |
| value[i].role | user / assistant | 已提交消息类型 | 谁写了该条；独立工具结果行投影成 user，并通过 toolResults 表达结果 | user |
| value[i].text | str，必有 | 消息文本块拼接 | 只拼接文本块，没有文本为 ''；不把图片或工具结构序列化成普通正文 | hello；不是旧 content 键 |
| value[i].toolUses | list[dict]，必有 | 助手结构化工具调用 | 本条 assistant 发起的调用；没有为 []。结果存在时回填 text/result/isError | []；不使用记录 id 来代替 tool_use_id |
| toolUses[j].tool_use_id | 非空 str | 原工具调用 ID | 关联工具结果的调用标识；不是会话 ID、消息行 uuid 或工具名 | call-1 |
| toolUses[j].tool | 非空 str | 原工具名 | 实际调用的工具名称 | Read / Bash / mcp__server__tool |
| toolUses[j].input | dict | 结构化原工具参数 | 工具调用输入对象；旧记录缺失 ID/名称/参数时不补造一个调用 | {'path': 'README.md'} |
| toolUses[j].text | str，可缺省 | 配对结果文本 | 有结果后按模型可读文本填入；调用未完成可缺失 | file contents |
| toolUses[j].result | JSON 值，可缺省 | 已存工具结果 | 保留原可公开结果对象或标量；没有已存结果时省略，不伪造 None 作为已完成 | {'ok': True} |
| toolUses[j].isError | True，可缺省 | 已存工具失败事实 | 只有确知工具报错时出现 True；成功通常省略 | True |
| value[i].toolResults | list[dict]，仅 user，可缺省 | 用户侧工具结果块或独立工具结果行 | 为模型呈现的结果，与 assistant 的 toolUses 通过 tool_use_id 对应 | 没有时省略，不强制补空数组 |
| toolResults[j].tool_use_id | 非空 str，必有 | 原调用 ID | 关联它回答的那个工具调用 | call-1 |
| toolResults[j].text | str，必有 | 工具结果文本块拼接 | 模型读到的工具返回文本 | file contents |
| toolResults[j].isError | bool，必有 | 工具结果状态 | 工具明确报错为 True，否则 False；不要与 assistant 可省略的字段混淆 | False |
| toolResults[j].result | JSON 值，可缺省 | 存档中的公开工具结果 | 存档确有该结果时提供；不把 UI 进度或内部元数据当成结果 | {'ok': True} |
| 不返回的字段 | handle/id/uuid/request_id/产品 extra | 无须填写 | Claude messages() 不带 compact 专用 handle；产品原始字段不混入此消息视图 | 追加后要核对行身份，使用 append 的真实提交回执 |

## 6. session.history 分页读取

2026-12-09 起公开。此前本规约第 1 节和 [S_08 第 5.1 节](S_08_session-query-events.md#51-既有调用迁移)规定分页服务只在平台内部使用。扩展需要按 `request_id`、`mode`、`role` 读取原始历史行，例如在模式切换后整理前序对话，而数组视图 `session.messages` 不提供这些字段，因此改为公开分页读取。`session.messages` 的契约不变。

调用为 `page = await ops.session.history(limit=50, cursor=None)`。它由 `session` 命名空间的 ops.build BUILTIN 登记为直接方法，不触发查询事件，Handler 不能拦截或替换结果。读取对象固定为 `ops.session_context` 绑定的会话，不接受 session_id 或路径。实现入口为 `handler_ops/session_ops.py` 的 `session_history`，读取函数为 `server/runtime/session/session_history_ops.py` 的 `read_session_history`。

### session.history：参数

| 参数 | 类型 / 默认 | 含义与边界 | 错误 |
| --- | --- | --- | --- |
| limit | int，默认 50 | 本页最多返回的行数，1～100；不接受 bool | INVALID_MESSAGE_LIMIT |
| cursor | str 或 None，默认 None | None 读取最新一页；继续翻页时传上一页的 `next_cursor`。游标对调用方不透明，绑定会话、文件快照和首页的 revision，不能跨会话使用；不接受 Web 历史视图的 `history-artifact:v1:` 游标 | INVALID_CURSOR；revision 不同报 SNAPSHOT_CHANGED |

### session.history：返回值字段

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| messages | list[dict] | 本页历史行，从新到旧。每行是已存储记录的独立深复制，只去掉内部提交标记 `_session_append`；字段按记录原样保留，如 `id`、`request_id`、`role`、`event_type`、`content`、`mode`、`channel_id`、`timestamp`。唯一的改动与 Web 历史视图相同：用户行正文中内联的 `<file-content>` 文件内容折叠为 `@路径` 引用，存储的行不变。不做 Web 历史视图按大小的裁剪、折叠或分片 |
| next_cursor | str 或 None | 还有更早的行时为下一页游标，否则为 None |
| has_more | bool | 是否还有更早的匹配行；为精确值 |
| snapshot_id | str 或 None | 本次读取的快照标识，同一次读取的各页相同；没有历史文件时为 None |
| revision | int | 历史替换版本号。回退、部分压缩等整体替换历史文件时增加，追加不改变；在读取本页之前取得 |

### session.history：行筛选

页面保留公开主历史行（`is_restorable_history_record`，包括 Team Leader 的 `chat.final` 行），另外保留既无文字也无媒体的用户提示，使读取方能把每条提示计为一轮。判定函数为 `is_history_page_record`。以下行不出现：`session.mode_changed`、`chat.request_completed` 等记账行；Team 模式下来自 `web`、`tui` 以外渠道的用户行，与公开主历史一致。页面只读主历史，不含子 Agent 记录。

宿主团队配置的 `hide_dm`（`config_loader.resolve_team_hide_dm`）为真时，非广播的 Team 消息行也不出现：`event_type` 为 `team.message`，且 `event.type`（缺省时取行的 `type`）不是 `team.message.broadcast`，判定函数为 `is_direct_team_message`。该值在 AgentServer 装配时读取一次，与 `ops.team` 查询共用，修改配置需重启；调用方不能用参数改变它，也不受单次运行的 `/hide_dm` 指令影响。隐藏的行不计入 `limit`，`has_more` 仍为精确值。

### session.history：读取语义

- 首页（`cursor=None`）先等待进程内所有已排队的历史写入完成，再固定快照末尾；之后的页只读取该快照内的字节，看不到之后追加的行。重复使用同一游标得到相同结果。
- 固定快照后即放开写入排队锁：扫描期间其他调用方可以继续排队写入，不再等这次扫描；扫描仍持有全局文件锁，排队的写入在扫描结束后落盘，不进入本次快照。
- 会话只有旧 `history.json`、没有 `history.jsonl` 时，首页先按写入方的严格转换生成 `history.jsonl`：依次取写入排队锁、会话锁和全局文件锁（与排队写入的顺序相同；Web 历史视图的宽松转换在排队锁和全局文件锁之内取会话锁，两者先在排队锁上排队，不会交叉等待），经写保护检查后原子替换，原文件保留。无法解析时抛转换错误码（如 HISTORY_RESTORE_FAILED），不留下空的 `history.jsonl`；文件未变时再次读取仍报同一错误。Web 历史视图的游标读取对这种会话仍是宽松转换，无法解析时读成空页并写出空的 `history.jsonl`，history 不沿用这一行为。
- 文件被替换或截短后，旧游标报 SNAPSHOT_CHANGED，读取方应从首页重新读取。
- 没有历史文件时返回空页，`snapshot_id` 为 None，不创建文件或目录。
- `revision` 在读取页面之前取得。整体替换先增加 revision 再写入新文件，所以首页的 revision 不会新于该次读取的行；判断历史是否被替换时取首页的值。
- 每个 `next_cursor` 携带首页的 revision。后续页在读取前发现 revision 不同即报 SNAPSHOT_CHANGED，不读文件；读取后再核对一次，读取期间发生替换同样报 SNAPSHOT_CHANGED。宿主整体替换主历史（`write_history_records`、回退截断）都会提高 revision，所以即使新文件恰好沿用旧文件的 inode、快照校验察觉不到，同一次读取的各页也不会混入两个文件的行。
- 读取在后台线程执行；首页等待写入队列和全局文件锁的时间计入调用方耗时。

### session.history：错误

没有 SessionContext 时抛 RuntimeError。其他失败抛 SessionHistoryError，`code` 为 INVALID_SESSION、INVALID_MESSAGE_LIMIT、INVALID_CURSOR、HISTORY_FORMAT_UNSUPPORTED（旧 JSON 写入模式）、SNAPSHOT_CHANGED、HISTORY_IO_FAILED、生命周期错误码，或旧 history.json 转换失败的错误码（如 HISTORY_RESTORE_FAILED）。错误不包含文件内容或路径。

验证入口为 `tests/unit_tests/extensions_v2/test_session_history_ops.py`：真实用户包经 `ops.session.history` 读取页面，覆盖游标、行筛选、revision 和错误；另有直接读取的用例覆盖旧 history.json 的转换、转换失败与取锁顺序、扫描期间写入排队且仍持有全局文件锁、revision 与游标的绑定、游标字段为 JSON Infinity 以及 hide_dm 筛选。装配时把 hide_dm 传给 history、调用方不能改变它，见 `tests/unit_tests/extensions_v2/test_team_extension_wiring.py`。
