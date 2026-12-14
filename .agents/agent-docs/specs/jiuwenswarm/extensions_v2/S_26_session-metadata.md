---
id: S_26_session-metadata
title: session.metadata / ops.session.metadata 会话公开元数据查询契约
type: S
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
  - session-management
files:
  - jiuwenswarm/extensions_v2/event_types/session_metadata.py
  - jiuwenswarm/extensions_v2/event_handlers/session_metadata.py
  - jiuwenswarm/extensions_v2/handler_ops/session_metadata.py
  - jiuwenswarm/server/runtime/session/query_metadata.py
  - jiuwenswarm/extensions_v2/query_dispatch.py
---

# session.metadata / ops.session.metadata

## 1. 能力与绑定

`await ops.session.metadata()` 根据当前 Handler 已绑定的会话 ID，复用已有元数据读取服务和 SessionInfo 公开投影，返回约定公开字段的独立副本。它是无参异步只读查询，触发 `Event("session.metadata", {})`；不接受 session_id、字段选择器、更新对象、bus 或事件名。插件无需收集 SessionContext。

Ops 代理使用宿主 Registry 的当前活动调用检查，拒绝跨任务借用或离开 Handler 后使用。Event 查询链复用 [S_08](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md)：匹配 USER → 共享 BUILTIN → 默认 CORE，逐层返回，完成最终结构和绑定 ID 校验再解包。平台直接触发 Event 时也必须提供已确认的 SessionContext。不是新的 Gateway RPC，不增加状态变化通知。

## 2. 事实来源与只读边界

默认平台函数 `query_metadata.read_session_metadata_view` 在线程中检查当前租户活动 sessions 路径与生命周期，持已有 `lifecycle.resource_lock("session", id)`，复用 `session_metadata._read_metadata_with_status(cache_bust=True, lifecycle_state=..., archived=False)`。此服务已能区分读取失败和合法缺失；不新增 JSON 解析器、存储或缓存。

选用已有带状态的读取方法而不是带补全的 `get_session_metadata()`：后者默认可能推断项目、修复旧字段并写回。本查询不执行项目扫描/推断、历史扫描或迁移；读取已提交文件，不合并尚未落盘的缓存覆盖值。将白名单字段验证后交给既有 `to_session_info` 使用展示默认值，再仅返回白名单。内部字段不会先被强转为公开字符串。

路径在当前可信租户作用域下解析，metadata.json 不能指向会话目录外。session_id 存在且非空时必须与绑定相同。channel_id/user_id 两侧相同才允许；单边缺失/冲突拒绝，仅两侧都缺失或为空时兼容旧数据。两字段只用于宿主校验，不放入返回值。不存在的会话先返回，不创建业务目录；对已有会话的锁只使用原有系统侧锁设施。无 Runtime/Agent 创建、模型请求、文件写回、标签修改或 UI 渲染。

## 3. 输入输出与公开字段

Event 只接受空 Mapping。输出只能是 `{"value": view_or_none}` 或 `{"deny": reason}`，不能同时出现。合法 deny 使用共享 SessionQueryDenied，reason 为1～512字符非空文本。Ops 直接返回 value；返回值是独立的普通 dict/list，“只读”表示不能用它修改平台事实，不要求 Python 本地对象不可赋值。

view 精确包含下列13个字段，不允许附加其他键：

| 字段 | 类型 | 来源 / 默认与含义 |
| --- | --- | --- |
| session_id | str | 当前绑定ID；存量未保存时补本次绑定值，不写回；最终不能换目标 |
| title | str | 已保存标题；缺省空字符串，不新生成标题 |
| type | chat / group_chat | 复用 session_type_from_metadata；群聊标记/成员字段决定，与执行mode分开 |
| mode | str | 保存的执行模式字符串；缺省 unknown；不做旧模式迁移，不代表当前Runtime状态 |
| work_mode | str | 已保存工作方式；缺失/None/空字符串使用既有DEFAULT_WEB_WORK_MODE（当前work）；其他类型无效 |
| project_id | str | 保存的项目标识；缺省空字符串；不按目录推断或创建项目 |
| created_at | number>=0 或 None | 保存的Unix秒；缺省0表示未提供时间，None原样保留，不填查询时刻 |
| last_message_at | number>=0 或 None | 保存的最近消息时间；缺省0，不通过读历史补算 |
| last_user_message_at | number>=0 或 None | 保存的最近用户消息时间；缺省None，合法0保留；不回退到目录mtime |
| message_count | int>=0 | 已保存消息计数；缺省0；不是用户轮数或JSONL物理行数 |
| pinned | bool | 保存的置顶标记；缺省false；不修改侧边栏 |
| pin_order | int>=0 | 保存的置顶排序值；缺省0；不在查询时重排 |
| tags | list[str] | 已保存标签的独立副本；缺省[]；最多32个、每个1～64字符，唯一、NFC规范化、无控制/格式/代理字符及边缘空白 |

数值必须有限，bool 不能冒充计数或时间。字段非法报 METADATA_READ_FAILED，不字符串化、不悄悄丢弃无效标签。标签格式与在途标签特性约定兼容，但本查询不导入或依赖该特性。未合入标签写入时可读取已有tags，没有则[]。

不存在、已逻辑删除、已逻辑归档、无metadata文件或合法空对象返回None。文件存在但为空文本/损坏JSON/非对象、I/O失败不等于缺失。读取结果是文件时点快照，可能在返回后被其他业务更新，不承诺与Runtime或历史跨介质事务一致。

## 4. Handler 权限与错误

USER 可审计、合法拒绝、用 next 取得默认视图并在公开字段内裁剪/脱敏本次展示；返回完整合法schema，不改变目标ID，不附带私有字段。BUILTIN 复用查询计时和独立副本，不记录元数据内容。CORE 根据平台绑定调用读服务，确认归属/生命周期并投影；不执行写操作。USER非法输入/输出或普通抛错沿用现有Core故障隔离；next之后不能以改写返回值改变实际元数据。

| 错误 / 类型 | 含义 |
| --- | --- |
| RuntimeError | 有效Handler未绑定SessionContext |
| TypeError / Core ValidationError | Ops额外参数、非空Event输入或非法forward输入 |
| METADATA_UNBOUND_INVOCATION | 无宿主活动调用守卫、逃逸Ops、跨任务借用或调用已失效 |
| METADATA_ACCESS_DENIED | 路径越界、调用身份缺失/冲突或类型非法 |
| METADATA_BINDING_MISMATCH | 文件中的非空session_id指向另一会话 |
| METADATA_READ_FAILED | I/O/解析/公开字段结构错误；不返回原始路径、凭据或底层异常内容 |
| DENIED | 合法USER拒绝，SessionQueryDenied携带reason |
| INVALID_QUERY_RESULT | 最终结果不合法或session_id换目标 |
| QUERY_REENTRANT / QUERY_DEPTH_EXCEEDED | 同会话同查询活跃重入 / 查询深度超过16 |

稳定code使用SessionQueryError。取消继续传播并释放查询调用域；线程只执行读取，取消不产生待回滚写操作。模型/目录/运行状态继续用已有专用查询，不把完整model_selection、project_dir、history_path、channel_metadata、delivery_context、授权绑定或checkpoint放入本白名单。

## 5. 实现与验证入口

字段JSON、完整调用链、插件使用、决策及测试记录见 [F_20261214_1744_session-metadata](../../../features/F_20261214_1744_session-metadata.md)。可安装示例 `examples/extensions_v2/session_metadata/` 提供 `/session_metadata`，测试 `tests/unit_tests/extensions_v2/test_session_metadata.py` 通过真实Registry/Ops/EventBus及隔离元数据文件验证。新增API不改Core接口或依赖pin，独立于在途measure/tags/request-method。S_23～S_25已由在途特性占用，本项使用S_26，不重排历史编号。
