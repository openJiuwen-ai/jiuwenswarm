---
id: F_20261214_1744_session-metadata
title: session.metadata / ops.session.metadata 会话公开元数据查询
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
  - session-management
files:
  - jiuwenswarm/extensions_v2/event_types/session_metadata.py
  - jiuwenswarm/extensions_v2/event_handlers/session_metadata.py
  - jiuwenswarm/extensions_v2/handler_ops/session_metadata.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/event_types/session_queries.py
  - jiuwenswarm/extensions_v2/event_handlers/session_queries.py
  - jiuwenswarm/extensions_v2/query_dispatch.py
  - jiuwenswarm/server/runtime/session/query_metadata.py
  - examples/extensions_v2/session_metadata/
  - tests/unit_tests/extensions_v2/test_session_metadata.py
designs: []
design_note: 用户明确要求开发当前绑定会话的公开元数据Ops和Event，并确认基础字段白名单；沿用已有会话查询框架，无独立D编号。
---

# session.metadata / ops.session.metadata 特性说明

| 项 | 值 |
| --- | --- |
| 日期 | 2026-12-14 |
| 基线 | 官方develop 889a8c086057a8d123e46b5a8a178b6310e3b8f6 |
| 主责规约 | [S_26_session-metadata](../specs/jiuwenswarm/extensions_v2/S_26_session-metadata.md) |
| 公共查询契约 | [S_08](../../../jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md) |
| 文档写法依据 | [session.append](../../../jiuwenswarm/extensions_v2/docs/features/F_16_session-append.md) |
| 进度与验收唯一维护处 | 本文第8节，不另建重复开发计划 |

## 1. 范围、状态与依据

根据当前绑定的会话ID，复用已有读取服务，返回约定公开字段的只读副本。新增无参异步方法 `ops.session.metadata()` 和同名空输入查询事件 `session.metadata`。不增加元数据更新API、列表筛选或变化通知，不要求插件自己收集SessionContext。

用户已确认公开基础字段：会话ID、标题、类型、mode/work_mode、项目ID、创建及最近消息时间、消息计数、置顶和tags，共13字段。模型、目录和运行状态继续用专用Ops；凭据、路由地址和checkpoint不返回。这是本项目约定的公开资料查询，不宣称是Claude原生同名API。

本次新增公开视图、平台读取桥、Event CORE和Ops登记。复用既有元数据服务、SessionInfo投影、生命周期锁、Core Builder/EventBus/Registry，以及现有查询BUILTIN和代理。保持持久化格式，不修改已有元数据写入、Core API或依赖pin，与在途标签、measure、自定义方法无依赖。

## 2. 能力说明与只读口径

`session.metadata` 返回会话已保存的描述资料，`session.state` 返回当前宿主Runtime的运行快照；两者不能互相替代。metadata里的mode是保存的模式字符串，不是ready/active；message_count是保存的消息计数，不是turns。

“只读副本”意味着不会写回平台事实：结果是普通独立字典/列表，插件可修改自己的本地结果；后续查询与metadata.json不受影响。USER也可加工本次展示视图，但必须保持白名单schema与当前session_id。要改标签仍调用标签写入能力，要改标题沿用原业务入口。

选择 `session_metadata._read_metadata_with_status(cache_bust=True)`：复用现有文件/缓存服务的读取失败判定，只取已提交文件。没有另写JSON读取算法。没有直接调用默认的 `get_session_metadata()`，因为它带项目推断、旧数据补全/迁移写回；本项不为查询执行这些操作。字段验证后复用 `to_session_info` 的展示默认值，避免内部对象被强转成公开字符串。

## 3. 事件契约

### 3.1 从业务方法到CORE的完整调用链

```text
Worker启动装配
  → bootstrap.register_event_types：注册session.metadata与唯一CORE、校验器
  → register_session_query_handlers：为metadata加入共享查询BUILTIN
  → register_metadata_ops：登记ops.build的BUILTIN，捕获真实bus/活动调用守卫
  → Registry初始化的一次ops.build：CORE创建Builder，BUILTIN加入session.metadata方法
  → 插件register：订阅server.run_command或其他平台事件；可订阅session.metadata

示例：用户在会话A输入 /session_metadata
  → 原有命令业务确认A的身份，创建SessionContext(A)
  → bus.trigger(Event("server.run_command", input), context_A)
  → Core EventBus使用共享Builder创建该命令USER的Ops，绑定A
  → 插件on_command调用 await ops.session.metadata()
  → 方法代理检查Ops仍属于当前有效包调用
  → dispatch_session_query(bus, ops, "session.metadata", {})
       读取ops.session_context，记录真实调用包，做重入/深度校验
  → bus.trigger(Event("session.metadata", {}), context_A)
  → Core为本次查询Handler分别创建Ops，沿用同一A的绑定
  → 匹配USER：审计 / 合法deny / next后加工公开视图
  → 其余USER → 查询BUILTIN（计时、独立副本，不记录内容）
  → CORE session_metadata_core
       require_query_context(ops)
       await read_session_metadata_view(context_A)
  → 工作线程：安全解析当前租户活动sessions/A
       检查存在性；用已有生命周期锁检查删除/归档
       复用 _read_metadata_with_status(cache_bust=True, ...) 读已提交元数据
       核对文件session_id、channel_id、user_id
       白名单验证 → 复用to_session_info → 精确13字段副本
  ← CORE返回 {"value": view_or_none}
  ← BUILTIN、USER逐层返回；最终校验schema和目标ID
  ← Ops解包value，返回独立普通字典/列表
  → 外层on_command输出JSON；其他外层事件按自身业务需要next
```

Event不是自动触发的元数据变化通知，只在Ops或可信宿主显式查询时进入。插件用来承接业务的外层Event不受限制，只要平台已提供有效绑定上下文。`ops.session_context` 是Core注入的属性，不是另一个需要开发/订阅的Event，也不是组装资料的方法。

### 3.2 输入：填什么、由谁填、用在哪里

```python
value = await ops.session.metadata()    # 用户无参数
# 代理内部：Event("session.metadata", {})，context来自当前Ops
```

| 位置 / 字段 | 类型 / 默认 | 含义与作用 | 填什么、谁填写 | 用户权限 |
| --- | --- | --- | --- | --- |
| Ops参数 | 无 | 查询当前绑定会话，不能选择另一个目标 | 写 `await ops.session.metadata()` | 不传session_id、fields或update |
| Event输入 | 空Mapping `{}` | 进入查询链；没有可编辑业务参数 | 代理固定生成{} | 只读；添加字段被拒绝 |
| ops.session_context.session_id | str，平台注入 | 真正查询的会话ID；用于安全解析已有目录 | 命令/attach/其他平台业务确认后传入；如session-a | 不能从用户参数伪造 |
| SessionContext.metadata.channel_id / user_id | 可缺省str，平台注入 | 与已保存归属核对；单边缺失拒绝 | 来自可信业务请求作用域 | 不写入公开返回对象 |
| 包身份和活动调用 | 宿主注入 | 限制Ops只在当前有效Handler任务中使用 | Registry管理，插件无需填写 | 不缓存后用或跨任务借用 |

### 3.3 输出：每个字段含义、默认与填写来源

Event封装：`{"value": view}`；无可读资料时 `{"value": None}`；合法拒绝为 `{"deny":"原因"}`。Ops直接得到view或None，拒绝时抛SessionQueryDenied。下面JSON展示13字段，不包含Event外层value：

```json
{
  "session_id": "session-a",
  "title": "Order review",
  "type": "chat",
  "mode": "agent.work.normal",
  "work_mode": "work",
  "project_id": "project-a",
  "created_at": 1797200000,
  "last_message_at": 1797200120,
  "last_user_message_at": 1797200100,
  "message_count": 8,
  "pinned": true,
  "pin_order": 2,
  "tags": ["review", "urgent"]
}
```

这些字段都由平台填写，插件不需要为查询补值。默认值用于展示，不是自动创建的持久事实：

| 输出字段 | 类型 / 是否总有 | 代表什么、有什么作用 | 填什么 / 来源 / 例子 | 默认、约束与能否修改 |
| --- | --- | --- | --- | --- |
| value | 仅Event：对象或None | 查询成功的统一封装 | CORE填公开视图，Ops自动解包 | 与deny不能同时出现 |
| session_id | str，view内必有 | 这份资料属于哪个会话 | 平台绑定ID，如session-a；旧文件没存时仅在结果补入 | 不能被USER换成另一个ID，不写回 |
| title | str，必有 | 已保存的会话标题，用于名称展示 | metadata.title，如Order review | 缺省""；不生成新标题；改本地副本不改名 |
| type | chat/group_chat，必有 | 普通会话还是群聊，独立于Agent运行模式 | 复用session_type_from_metadata；群标记/成员字段映射group_chat | 默认chat；不是ready/active |
| mode | str，必有 | 保存的执行模式标识 | metadata.mode，如agent.work.normal | 缺省unknown；保留原值，不执行旧模式迁移 |
| work_mode | str，必有 | 保存的工作方式 | metadata.work_mode，如work/code/design | 缺失/None/空串复用平台默认work；不据此装载Agent |
| project_id | str，必有 | 保存的项目标识，可用于插件自己的关联展示 | metadata.project_id，如project-a | 缺省""；不反查目录或创建项目 |
| created_at | 有限非负number或None，必有 | 保存的创建时刻，Unix秒 | metadata.created_at，如1797200000 | 缺省0表示未提供时间；None保留；不填查询时刻 |
| last_message_at | 有限非负number或None，必有 | 保存的最近消息时刻，Unix秒 | metadata.last_message_at | 缺省0；不扫描历史求最新 |
| last_user_message_at | 有限非负number或None，必有 | 保存的最近用户消息时刻，区别系统/模型消息 | metadata.last_user_message_at | 缺省None；合法0保留，不回退目录mtime |
| message_count | int>=0，必有 | 平台已保存的消息计数，供资料展示 | metadata.message_count，如8 | 缺省0；不是用户轮数或JSONL物理行数；bool不合法 |
| pinned | bool，必有 | 保存的置顶标记 | metadata.pinned，如true | 缺省false；读查询不改变侧边栏置顶 |
| pin_order | int>=0，必有 | 保存的置顶顺序值 | metadata.pin_order，如2 | 缺省0；查询不重排；可结合pinned解释 |
| tags | list[str]，必有 | 当前保存的标签列表，保持顺序 | metadata.tags，如[review,urgent] | 缺省[]；独立副本；最多32个、每个1～64字符，规范化/唯一；这里不增删改 |
| deny | 仅拒绝分支：非空str | 插件明确拒绝本次查询的原因 | USER填1～512字符原因，如“插件策略不允许展示” | Ops抛DENIED，不能与value同存 |

文件中出现未知键不公开；返回中出现未知键不符合契约。tags包含非法值、公开数字为NaN/负数、字典冒充title等会报错，不直接强转泄露内容。只读副本可在Python本地修改，持久化文件及以后查询均不改变。

### 3.4 空、失败与特殊情况

| 条件 | 结果 | 应如何理解 |
| --- | --- | --- |
| 活动会话有合法元数据 | 13字段对象 | 文件时点的公开视图，不承诺与Runtime同步 |
| 未加载Runtime，但文件存在 | 同样返回公开视图 | 查询不需要装载Agent；运行态请查state |
| 不存在 / 已删除 / 已归档 / 无文件 / 合法空对象 | None | 没有本契约可读的活动元数据，不新建目录 |
| 文件为空文本、损坏JSON、非对象或I/O失败 | METADATA_READ_FAILED | 不能解释成无数据或返回空对象 |
| 归属单边缺失或冲突 | METADATA_ACCESS_DENIED | 有ID不等于能读别的用户会话 |
| 文件ID和绑定ID冲突 | METADATA_BINDING_MISMATCH | 不允许返回另一个会话的记录 |

## 4. USER / BUILTIN / CORE分别做什么

| 层 | 当前实现 | 用户能做什么、应如何写 |
| --- | --- | --- |
| USER | 安装且匹配的插件Handler；没有订阅时直接跳过 | 日志审计、合法deny，或`result=await next_handler(event)`后对公开标题/标签做本次展示脱敏；不要递归调用metadata Ops |
| BUILTIN | 复用session_query_builtin | 计时、保留调用包来源、返回独立副本；不记录元数据内容，不执行写入 |
| CORE | session_metadata_core → read_session_metadata_view | 校验绑定、路径、归属和生命周期，调用原读服务，投影13字段；不由USER实现真实文件读取 |
| Ops构建BUILTIN | register_metadata_ops中ops.build回调 | 启动时为共享Builder登记方法；区别于运行查询时的业务BUILTIN |

USER修改合法返回值只影响本次读视图，不能更新metadata.json。最终session_id固定；返回附带api_key等额外字段会被校验和已有Core故障隔离处理。合法deny是主动拒绝，普通抛错不等于deny。

## 5. 具体函数与复用位置

```python
# handler_ops/session_metadata.py，方法代理捕获真实bus，注入当前ops。
async def metadata(ops):
    if invocation_guard is None or not invocation_guard(ops):
        raise SessionQueryError("METADATA_UNBOUND_INVOCATION")
    value = await dispatch_session_query(bus, ops, "session.metadata", {})
    if not invocation_guard(ops):
        raise SessionQueryError("METADATA_UNBOUND_INVOCATION")
    return value

# event_handlers/session_metadata.py，默认CORE
async def session_metadata_core(event, ops, next_handler):
    return {"value": await read_session_metadata_view(require_query_context(ops))}
```

实际校验/投影实现见 `server/runtime/session/query_metadata.py`。现有持久化文件、带状态读取、展示投影均复用，不重新定义存储格式：

| 位置 | 复用 / 新增 | 做什么 |
| --- | --- | --- |
| resolve_session_dir(create=False) | 已有 | 当前租户目录内安全解析，不创建会话 |
| lifecycle.resource_lock/state | 已有 | 与写入者共享锁，检查删除/归档状态 |
| _read_metadata_with_status | 已有 | 直接读取已提交文件，返回(metadata, read_failed)；避免把损坏当空 |
| to_session_info / session_type_from_metadata | 已有 | 使用原有会话资料展示口径和类型判断 |
| _public_view | 新增桥 | 先验证白名单字段，再复用展示投影，剔除全部未公开字段 |
| session.metadata / Ops代理 | 新增接口 | 为用户打开查询链，不改变底层存储或原业务读取签名 |

## 6. 错误、取消与隔离

稳定错误见 [S_26 第4节](../specs/jiuwenswarm/extensions_v2/S_26_session-metadata.md#4-handler-权限与错误)。无上下文沿用RuntimeError，额外Ops参数为TypeError；归属/读错误不能伪装为None。最终目标改写报INVALID_QUERY_RESULT，合法拒绝报DENIED，同名查询重入报QUERY_REENTRANT。

文件和锁等待在工作线程，不阻塞Runtime事件循环。取消会结束当前查询调用域；只读线程没有待回滚写入。Ops不得缓存到后续时间使用或借给新任务；宿主在调用前后确认有效活动包调用。租户由平台ContextVar作用域继承，不从Event参数接受租户根目录。

## 7. 插件案例与简单验证

示例：[examples/extensions_v2/session_metadata](../../../examples/extensions_v2/session_metadata/)。ZIP根放manifest.json、extension.py、中英文README，用已有安装入口安装。激活后在已有会话执行 `/session_metadata`；示例只订阅平台命令与查询事件，不需要前端代码：

```python
def register(self, registrar):
    registrar.register_event_handler("server.run_command", self.on_command,
                                     {"command": "session_metadata"}, "user")
    registrar.register_event_handler("session.metadata", self.on_query, {}, "user")

async def on_command(self, event, ops, next_handler):
    value = await ops.session.metadata()
    return ServerRunCommandResult(text=json.dumps({
        "session_id": ops.session_context.session_id, "metadata": value,
    }, ensure_ascii=False))

async def on_query(self, event, ops, next_handler):
    return await next_handler(event)
```

验证A会话：metadata文件已有review/urgent标签，命令返回外层session_id和metadata.session_id都是A，tags相同；B会话执行读B的数据。修改返回字典或tags列表后重复查询，文件和结果仍保持原值。文件无tags默认[]，不是因为本项安装而给元数据补写标签。返回JSON用于验证，不介入ui.render。

## 8. 实际验证与已知边界

2026-12-14 在Windows / Python 3.11、官方develop锁定依赖源码环境执行12个测试文件，共480项通过：扩展/损坏元数据回归269项（含本特性42项），既有元数据服务与写入选项回归211项。Core为906bf9ec59c256c1fc39befbf68c5a66b18d3341，Gateway为2fe2096d0fc1311450c34900b33f050e8ca211a3，Protocol为908fe95eef6d43fcc702bb6ecada1845abfef01f，Runtime为70548ece15a0080da705237ae5900883678f1940；依赖未修改。

| 验证范围 | 入口 / 实际结果 | 证据边界 |
| --- | --- | --- |
| 完整插件链 | 真实ZIP安装→server.run_command USER→metadata Ops→session.metadata USER/BUILTIN/CORE→命令JSON；两个session_id均为session-a，tags为review/urgent | 使用隔离元数据文件，不宣称真实模型或浏览器验证 |
| 公开字段与只读 | 精确13字段、排除凭据/路由/checkpoint；修改本地title/tags后文件字节与后续查询不变 | 对已保存文件的副本，不是新的持久化接口 |
| 事实来源 | 断言调用既有带状态读取且cache_bust=True；不调用推断/写回；已保存更新可见，未提交缓存覆盖不冒充文件事实 | 不为等待元数据写入新增flush事务 |
| 空和错误 | 不存在/缺文件/合法空/逻辑删除归档返回None；损坏/空文本/非对象/非法字段与读异常返回稳定错误 | 不把读取失败当空数据 |
| 绑定与查询策略 | A/B与租户隔离，双边身份校验，文件/最终目标ID冲突拒绝；合法deny、展示脱敏、未知输出隔离、重入/逃逸/子任务调用均验证 | 沿用已有查询机制，不建立新权限系统 |
| 取消与执行 | 文件锁等待放在线程中，取消释放调用域，后续查询正常；没有Runtime/Agent启动或ui.render | 不新增后台写入/需要回滚的副作用 |
| 既有回归 | assembly、session_query_events、session_state、session_ops、session_usage_ops、context_usage、session_start、session_authorize；metadata_corrupted、server/session_metadata、metadata_write_options | 12个相关文件，不当作全仓测试 |

复现：在使用锁定依赖的环境运行 `python -m pytest -o addopts= --asyncio-mode=auto`，分别选上述实际同名 `tests/unit_tests/extensions_v2/test_*.py`、`tests/unit_tests/agentserver/test_session_metadata_corrupted.py` 与 `tests/unit_tests/server/test_session_metadata*.py`。Windows验收使用仓外私有测试home和目录junction，未修改用户真实数据。JSON命令回执、测试ZIP和JUnit留在本地验收产物。

文档索引仅新增根22行、features18行、specs18行，删除0行，覆盖extension-runtime和session-management两模块。引用核对基线/候选均为29项旧问题，无新增。全仓 `sync_documents.py --check` 仍被未修改的基线 `F_20261209_1122_mcp-api-v2.md` 缺少空designs对应design_note阻断；不宣称全仓文档检查通过。

本功能读取已保存的资料，文件提交后下一次查询才可见，不自动通知或读取未落盘缓存。标签写入在另一特性；本项不依赖未合入代码。全仓文档检查若存在基线问题单独记录，不能为此批量重写INDEX；本F/S只追加必要导航，保留已有署名和条目。
