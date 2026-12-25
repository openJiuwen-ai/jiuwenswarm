---
id: F_20261214_1520_request-method
title: request.method / ops.request.method 自定义方法分发
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
files:
  - jiuwenswarm/extensions_v2/event_types/request_method.py
  - jiuwenswarm/extensions_v2/event_handlers/request_method.py
  - jiuwenswarm/extensions_v2/handler_ops/request.py
  - jiuwenswarm/extensions_v2/request_methods/dispatch.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/extensions_v2/assembly.py
  - tests/unit_tests/extensions_v2/test_request_method.py
  - tests/unit_tests/extensions_v2/test_request_method_packages.py
  - tests/unit_tests/extensions_v2/test_session_authorize.py
  - tests/unit_tests/extensions_v2/test_session_start.py
  - examples/extensions_v2/request_method/extension.py
  - examples/extensions_v2/request_method/manifest.json
designs: []
design_note: 用户明确要求在 develop 实现自定义方法命名空间；沿用既有 EventBus 与 Ops Builder，不另设独立架构设计或审批结论。
path_time: '15:20'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261214_1520_request-method.md 的原日期；固定
  Git 来源见 migration_revision / migration_blob。
path_topic: request-method
path_date: '2026-12-14'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261214_1520_request-method.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: b2627f0e56d8762b648bf79cb777084b9bb44302
  migration_sha256: d009f32ef840cba48ddb1be1812bad1cad1db42f70cafdb07a30a90dc5efa6e4
- migration_source: .agents/agent-docs/features/F_20261214_1520_request-method.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: b2627f0e56d8762b648bf79cb777084b9bb44302
  migration_sha256: d009f32ef840cba48ddb1be1812bad1cad1db42f70cafdb07a30a90dc5efa6e4
migration_source: .agents/agent-docs/features/F_20261214_1520_request-method.md
migration_revision: 19547a49f30c641c6a7b946b1df5d5bef4c59056
migration_blob: b2627f0e56d8762b648bf79cb777084b9bb44302
migration_sha256: d009f32ef840cba48ddb1be1812bad1cad1db42f70cafdb07a30a90dc5efa6e4
---

# request.method / ops.request.method 特性设计与实施

## 1. 范围、状态与依据

基于 develop ab99d682106becb9128e29edd0e31f1274ae939c 开发。主责规约为 [S_25_request-method](../specs/jiuwenswarm/extensions_v2/S_25_request-method.md)。专项测试已执行，最终回归与证据在第 8 节维护。

交付一个事件 request.method 和一个异步 Ops：ops.request.method(method, args=None)。它们为插件自定义方法提供同一条分发链；不是将任意字符串转交现有宿主 RPC、Python 函数或系统命令。保持 Core、Gateway、前端与依赖不变。

## 2. 实施方案与取舍

method 为有命名空间的名称，例如 example.sum；args 和成功 value 为 JSON 数据。事件输入使用冻结 RequestMethodInput，事件输出只接受互斥的 value 或 error 封装。Ops 成功直接返回 value，失败抛携带 code/message 的 RequestMethodError；value=None 是合法成功，与 METHOD_NOT_FOUND 区分。

用户订阅 request.method，并通过 method matcher 认领自己的实现；可以改写合法 method/args、继续 next，或直接返回业务结果。EventBus 在入口按 method 选定 Handler，链内改写不会重新匹配；需要转调其他方法时再次调用 Ops。会话绑定沿用 EventBus 传入的 SessionContext。默认 CORE 只返回 METHOD_NOT_FOUND，不自动调用其他平台方法。

平台启动时登记事件、CORE 和 ops.build 的 BUILTIN。普通业务 Handler 获得当前 Ops 后调用新方法，分发器另起 request.method 链，继承原 SessionContext；不会收集或伪造上下文。无会话的宿主业务也可提供 None。受信宿主直接接入时使用 dispatch_request_method，参数与上下文分开传入。

生产装配使用既有 Runtime 活跃调用校验，防止保存的 Ops 在 Handler 结束或包卸载后发起调用。分发器只负责数据校验、事件触发和结果解封，不另建调用帧、递归栈或嵌套深度限制；活动 Handler 排除、异常和取消沿用 Core。不为任意用户实现承诺事务、持久化或幂等，业务校验和副作用由方法实现负责。

对照既有特性采用的 Claude Code 2.1.277 固定类型文件 bf2323b3021c9d3db7a31e1e7d61068c3f704497，未发现同名 request.method 定义；本特性明确为项目自定义契约，不宣称与 Claude 一一兼容。

## 3. Event 契约：字段填什么、在哪里使用

导入位置：`jiuwenswarm.extensions_v2.event_types.request_method`。

```python
RequestMethodInput(method="example.sum", args={"values": [2, 3]})
```

| 输入字段 | 类型 / 默认值 | 表达什么、谁填写、填写什么 | 用途与修改权限 | 例子 |
| --- | --- | --- | --- | --- |
| method | str，必填；最多 256 字符，区分大小写 | 调用者填写要调用的自定义方法名；至少两个点分隔的段，每段以 ASCII 字母开头，随后允许字母、数字、下划线、短横线 | 入口精确 matcher 选择 Handler；USER 可改写合法值，链内不重新匹配，转调其他实现需再次调用 Ops；这不是事件名或函数路径 | example.sum、my-plugin.orders.lookup |
| args | JSON，默认 None | 调用者填写方法约定的业务数据；可以是对象、数组、字符串、有限数值、布尔或 null | 交给实现者检查业务含义。USER 可以构造新输入改写；不用于绑定会话或取得平台对象 | {"values":[2,3]}；省略时 null |

构造函数会检查、独立复制并深层冻结 args；对象是只读 Mapping，数组是 tuple。最大结构深度 32（根为 0）、10000 个值节点，拒绝循环、NaN/Infinity、bytes、文件句柄等任意 Python 对象；不能用 pickle 或对象引用传能力。

改写示例：

```python
from dataclasses import replace
from openjiuwen.core.events import Event

async def round_values(event, ops, next_handler):
    updated = replace(event.event_input, args={"values": [2, 4]})
    return await next_handler(Event(event.event_type, updated))
```

输入 JSON 的位置关系如下；实际 Python Event 使用上述 dataclass：

```json
{"method":"example.sum","args":{"values":[2,3]}}
```

### 3.1 Event 输出

| 输出字段 | 类型 / 出现条件 | 表达什么、由谁填写、填写什么 | 调用者怎么用 | 例子 |
| --- | --- | --- | --- | --- |
| value | JSON；成功必填，可为 null | 实现方法的 Handler 填写业务结果；由该方法自行约定内部结构，不固定为字典 | Ops 校验并拆包，直接返回该值。允许返回 0、false、空数组或 null，均不是未找到 | {"value":{"total":5}} |
| error | 对象；失败必填 | 方法实现者填写可预期业务错误；默认 CORE 在无人处理时也使用此分支 | 与 value 互斥，不能同时出现；Ops 抛 RequestMethodError | {"error":{"code":"ORDER_NOT_FOUND","message":"订单不存在"}} |
| error.code | str，必填；大写字母起始，随后为大写字母、数字、下划线，总长 1～64 | 程序可判断的稳定分类；插件定义自己的业务 code，平台保留规约列出的调用错误 | 捕获异常后读取 error.code，判断后续处理；不填 traceback | METHOD_NOT_FOUND、ORDER_NOT_FOUND |
| error.message | str，必填；trim 后 1～512 字符 | 实现者填写本次失败的人类可读原因；不放密钥、原始参数全集或内部堆栈 | 读取异常的 message 属性；是否展示由调用方决定；框架不自动渲染 | 订单不存在 |

输出 JSON：

```json
{"value":{"total":5}}
```

```json
{"value":null}
```

```json
{"error":{"code":"METHOD_NOT_FOUND","message":"No extension handled the custom method"}}
```

顶层只能有 value 或 error；error 内也只有 code/message。成功对象/数组都会再复制，调用者修改返回值不会改变实现者保存的数据。

## 4. Ops 与受信平台入口

```python
value = await ops.request.method("example.sum", {"values": [2, 3]})
# value == {"total": 5}，此处不再有外层 value。
```

| 位置 | 类型与默认值 | 谁填写、代表什么 | 注意事项 |
| --- | --- | --- | --- |
| Ops 的 method 参数 | str，必填 | 插件调用者选择业务方法 | 与 Event 输入的 method 同义，不是可动态执行的 Python 名称 |
| Ops 的 args 参数 | object，默认 None，运行时必须满足 JSON 规则 | 插件调用者提供业务参数；支持位置参数和 args= 关键字 | 非法数据在触发事件前拒绝 |
| Ops 返回 | JSON | 已解包且独立的业务结果 | false/0/None 都是合法返回，不能当成未实现 |
| RequestMethodError.code | str | 框架或实现者的失败分类 | 字符串化异常仅得到 code；需要原因时读 message |
| RequestMethodError.message | str；平台输入错误时可为空 | 已验证的业务错误原因，或默认未找到原因 | 不自动带 traceback，不自动发送到 UI |
| ops.session_context | Core 已有只读属性，SessionContext 或 None | 平台在外层业务触发事件时传入，EventBus 创建该 Handler 的 Ops 时绑定 | 不是一个新 Ops，也不由请求参数组装 |

受信平台接入函数导入自 `jiuwenswarm.extensions_v2.request_methods.dispatch`：

```python
value = await dispatch_request_method(
    worker_bus,
    "example.sum",
    {"values": [2, 3]},
    session_context=trusted_context,
)
```

bus 是当前宿主的 EventBus，trusted_context 是平台已经确认的会话资料。这里的 context 与业务 args 分开，不能直接使用外部用户 JSON 来构造身份。无会话方法可以传 None；需要会话的方法应检查并返回明确业务错误。宿主也可直接 `bus.trigger(Event("request.method", RequestMethodInput(...)), trusted_context)`，此时取得 value/error 封装；helper 额外负责输入构造和结果解封。

## 5. 完整调用链与每层的工作

### 5.1 平台启动：登记能力

```text
AgentServer install_extensions
  → bootstrap.register_event_types
      → register_request_method_event
      → 登记 request.method、matcher、输入/输出校验和唯一默认 CORE
  → bootstrap.register_handlers
      → register_request_ops，登记 ops.build 的 BUILTIN
  → Registry 初始化触发 ops.build
      → ops.build CORE 创建 EventHandlerOpsBuilder
      → BUILTIN 取得同一个 Builder
          → add_namespace("request")
          → add_method("request", "method", 方法代理)
  → Core 保存目录；插件注册自己的 USER Handler
```

Builder 是可供各 Handler 创建 Ops 的方法目录。这里登记的是一个公共代理，不是提前执行自定义方法，也不是为每个业务方法动态增加 Python 属性。业务方法名在运行时作为数据匹配，包卸载后不需要清理一份额外的方法实现缓存。

### 5.2 业务发生：外层 Handler 调用新链

```text
平台业务确认 SessionContext（例：已有的斜杠命令入口）
  → EventBus 创建外层 USER Handler 的 Ops，绑定上下文与真实包身份
  → 外层 USER：await ops.request.method("example.sum", {"values":[2,3]})
  → Builder 方法代理将当前 Ops 注入 request.method 平台函数
  → 已注入的 ExtensionManager.is_active_invocation 委托生产 Runtime 校验当前 Ops
  → dispatch_request_method
      → 校验名字与 JSON，独立复制/冻结参数
      → await bus.trigger(Event("request.method", RequestMethodInput(...)), 原上下文)
          → Core 为内层 USER 创建自己的 Ops，继承同一会话
          → 匹配 method 的 USER：策略加工参数后 next，或直接返回 value/error
          → 如果所有 USER 都 next，进入实际存在的 BUILTIN（没有则跳过）
          → 最后默认 request_method_core：返回 METHOD_NOT_FOUND
      ← 返回经过 EventBus 校验的最终封装
      → 成功复制并拆出 value；失败转为 RequestMethodError
  ← 外层 USER 得到结果，继续它原来的业务
```

成功实现可以在 USER 层直接返回；本特性不要求所有自定义方法都调用到默认 CORE。默认 CORE 只说明“本次没有实现认领”，不是执行插件函数的反射入口。request.method 不登记空 BUILTIN；真正新增的 BUILTIN 是上面 ops.build 的目录贡献者，两个事件不要混淆。

## 6. 可直接验证的案例

安装 [request_method 示例包](../../../examples/extensions_v2/request_method/README.md)，发送：

```text
/request_method_demo example.sum {"values":[2,3]}
```

已有命令入口确认会话并触发 server.run_command；示例的 on_command 作为外层 USER 调用 Ops。内层 request.method 命中 method=example.sum 的 on_method，检查 values 后返回 {value:{total:5}}，不需要进入默认 CORE。Ops 返回 {total:5}；外层命令将它包装为 JSON 文本，得到 {value:{total:5}}。命令显示最外层的 value 来自示例自身，不能据此把 Ops 返回误认为仍有 value。

发送 `/request_method_demo example.missing` 时，没有业务 Handler 匹配，才到默认 CORE。其 error 变成 RequestMethodError，示例捕获后显示 JSON 错误。发送 `/request_method_demo example.session {"session_id":"其他会话"}` 时，返回实际绑定的 session_id，并将原参数另放在 args 中，证明参数没有改变目标会话。

不同插件也可分工：插件 A 在自己的外层 Handler 调用 example.sum；插件 B 只订阅 request.method 提供这个方法。A 无需知道 B 的 Python 模块路径，B 卸载后调用得到 METHOD_NOT_FOUND，重装/升级后由 EventBus 的当前注册重新匹配。

## 7. 并发、错误与生命周期取舍

- JSON 参数在第一次 await 前复制和深层冻结；USER 使用新 dataclass 改写，失败的原地修改不会污染继续链。返回值再独立复制。
- 不另设递归或嵌套深度策略。嵌套触发继续使用 Core 的活动 Handler 排除规则；不同任务各自发起同名调用可并行，取消继续传播。
- 普通辅助函数可以接收本次 Ops 再 await；生产装配拒绝 Handler 结束后保存的 Ops 和子任务借用。无会话不代表没有活跃插件调用。
- 注册顺序、next、活动 Handler 跳过与 USER 故障隔离复用 Core。需要嵌套调用另一个自定义方法时，建议逐个 method 精确注册，获得独立 HandlerId；一个活动的全匹配 Handler 不会在内层调用中再次执行自己。
- 业务失败用 error 封装。普通异常、非法输入改写和非法输出可能被 Core 隔离，继续其他实现；没有其他实现时结果为 METHOD_NOT_FOUND，不承诺把任意异常转成业务错误。
- 没有自定义方法白名单注册表、宿主 RPC 回退或新增传输通道；method 只是这一个事件内的业务路由键。所有插件在现有可信宿主内运行，命名空间不是权限或安全沙箱。
- 平台不承诺业务事务、自动重试、幂等或取消回滚。方法有写入等副作用时，实现者须自行设计校验和提交边界。

## 8. 实际执行与证据

<!-- REQUEST_METHOD_VALIDATION -->
2026-12-14 相关回归 **464 项通过，无失败、错误或跳过**，覆盖 17 个测试文件，其中本特性新增专项 58 项。测试使用当前 develop 固定的 Core 906bf9ec59c256c1fc39befbf68c5a66b18d3341、Gateway 2fe2096d0fc1311450c34900b33f050e8ca211a3、协议 908fe95eef6d43fcc702bb6ecada1845abfef01f 的 e2a-python-sdk、Runtime foundation 70548ece15a0080da705237ae5900883678f1940；Windows / Python 3.11。没有修改依赖选择或 EventBus 接口。

| 场景 | 实际入口和独立结果 |
| --- | --- |
| 参数和返回契约 | 非法名字、非法 JSON、非有限数值、循环/深度/节点边界、value/error 互斥、业务错误和 null 成功分别验证 |
| 实际事件链 | 精确 method 匹配、USER 参数加工、USER→BUILTIN→CORE 与回传、固定 method、Core 故障隔离、输入/输出独立复制均通过 |
| 并发与清理 | A/B 并行同名调用保留绑定；嵌套不同方法可用；循环与第 17 层拒绝；取消后失活帧且后续调用可重试 |
| 安装闭环 | 四文件示例 ZIP 实际安装到 Registry；现有命令 helper→外层 USER→Ops→自定义方法 USER→JSON 文本回传；宿主原生命令 fallback 未执行 |
| 跨插件与上下文 | 独立 caller 包调用示例 provider；A/B/A 三次回执分别为实际会话，args.session_id 不影响绑定；无会话保持 None，不补造身份 |
| 生命周期 | provider 卸载后未找到，重装恢复，升级到 1.1.0 后返回新实现；结束后保存的 Ops 和子任务借用生产 Ops 被拒绝 |
| 既有能力回归 | 装配、七查询、历史与用量、authorize/start/compact、斜杠命令、Registry 门面/发布/停机/串行管理继续通过 |

最初专项测试发现 dataclass 的冻结不代表嵌套数据只读；在 RequestMethodInput 构造边界增加参数深层冻结，并验证失败的原地修改不会污染下游。没有依赖 Core 自动冻结此类输入的假设。

可复现入口：

```text
python -m pytest tests/unit_tests/extensions_v2/test_request_method.py tests/unit_tests/extensions_v2/test_request_method_packages.py -q -o addopts= --asyncio-mode=auto
```

本地证据位于原工作区 `artifacts/request-method-development-20261214/verified/pytest.xml`、`pytest.log`、真实 ZIP 及会话回执；汇总为 `verification.json`。Windows 本次为测试专用目录准备 junction 兼容布局，并使用独立虚拟环境与固定源码依赖；未调整用户数据、全局 Python 或系统权限。

验收层级为真实安装、Registry/Builder/EventBus 与宿主命令 helper 的进程内调用。没有进行浏览器、真实模型、Gateway/Worker 完整跨进程或新增外部 RPC 验证；远端 CI 单独确认。S_24 编号在 develop 既有 S_21 之后，避开在研会话状态 S_22 和标签 S_23；合入前继续核对占用，不重排旧规约。

文档采用仓库工具对本次 F/S 执行限定范围同步，预检通过。初版同步曾带入总索引布局重写，按用户要求现已撤回。当前仅从源 frontmatter 生成本特性新增索引条目，完整保留 develop 原有内容；具体差异见第 8.1 节。完整 `--check` 被 develop 既有的 `F_20261209_1122_mcp-api-v2.md` 阻断：该文件的空 designs 缺少 design_note，内容与基线相同。单独核对本候选与基线引用，均为 29 条既有诊断，无新增断链；不将限定范围同步写成全仓文档检查通过。

## 8.1 收敛索引范围并同步 develop（2026-12-14）

按用户要求保留目标 develop `b202a324ecdcf777564289c0520d11923bde302e` 的全部原有索引内容，只登记本 PR 的 F_20261214_1520_request-method 和 request.method 规约（本轮编号迁移见第 8.2 节）。根总索引新增 12 行，F/S 分类索引各新增 9 行，三份文件均无删除行、无既有行替换。新增条目使用仓库渲染函数从源 frontmatter 生成；保留原导航、模块分组、文档映射、条目顺序及署名，不把旧索引清理夹带到本特性。

同步 develop 后，相关回归 **511 项通过，无失败、错误或跳过**，覆盖 18 个测试文件；包括初版 17 个文件以及已合入的 session.state 专项。依赖版本与第 8 节相同，方法/参数/结果公共契约不变。初版 464 项保留对应旧候选的含义，不代替本轮验证。

索引逐行比较确认目标分支原内容完整保留；仓库引用检查与目标基线同为 29 条既有诊断，本次新增 0 条。完整 --check 仍被目标分支既有 design_note 缺失阻断；本次按用户要求保留布局，不执行整仓重生成。证据位于原工作区 `artifacts/index-scope-correction-20261214/request/` 的 index-proof.json、verified/pytest.xml、pytest.log 及 verification.json。

## 8.2 适配最新 develop 与 CodeCheck（2026-12-15）

同步 develop `7f2156e684041bc4179abb321d34f0853485bc8c`，合并启动装配与测试夹具中的参数冲突：同时保留 `request_invocation_guard` 与 `tag_service`，延续已合入的 chat.params 和会话标签装配。示例 ZIP 的安装测试夹具同样传递这两个参数。

`normalize_request_output()` 将错误码校验和错误消息校验拆开，消除 G.CTL.03 单个 if 包含过多布尔条件的问题。仍要求错误码匹配原正则、消息为去除首尾空白后 1～512 字的字符串，保留额外字段拒绝和 `INVALID_METHOD_RESULT` 语义。新增 7 项错误码类型/长度、消息类型/长度及合法边界回归。

develop 已使用 `S_24_chat-params`，因此本 PR 规约改为 `S_25_request-method`，文件名、frontmatter id、特性引用与索引条目一并更新。保留目标分支三份索引的所有原有行；根索引仅新增 12 行，features/specs 分类索引各新增 1 行，并复用现有 extension-runtime 分组，避免 union 合并后的重复锚点。

Windows / Python 3.11 本轮回归 **784 项通过，无失败、错误或跳过**，覆盖 23 个测试文件；其中 request.method 与真实安装包专项为 65 项。范围包括装配、session.state/tag/authorize/start/compact、chat.params、七查询、历史/用量、斜杠命令和包管理。依赖源码按当前 develop 固定版本加载：Core `6b29a03ff3c294ea74aaf45187e7eb941ca40f7f`、Gateway `6c9e2921df5b5dbd01f09bcc8eb02781906d12e9`、协议 `908fe95eef6d43fcc702bb6ecada1845abfef01f`、Runtime foundation `70548ece15a0080da705237ae5900883678f1940`。使用隔离数据目录及 Windows 测试布局适配；相关 Web 依赖来自私有目录，未修改用户全局环境。

三份索引逐行比较确认只有插入；本候选与 develop 的引用诊断同为 31 条，新增 0 条。完整文档 `--check` 仍由 develop 原有 MCP 文档缺少 design_note 阻断；该文件与目标分支相同，本 PR 不修改它。证据保存在本地 `D:\work_space\.codex-temp\request-method-20261214\conflict-codecheck-20261215\` 的 `verified/pytest.xml`、`verified/pytest.log`、`index-proof.json` 和 `references-proof.json`。本轮属于进程内真实插件安装、装配与 EventBus 验证，远端 CodeCheck/CI 结果以推送后的实际运行报告为准。

## 8.3 适配扩展启动重试重构（2026-12-15）

同步 develop `da15d3b2ae68cb7a1c6cfaca0f7f13da6e072d6a`。目标分支已将宿主注册回调提取到 `_host_registrations()`，并为安装目录竞争增加有界重试。保留目标分支的启动重试、每次重建 candidate、资源清理和状态绑定实现，将本特性的 `request_invocation_guard` 接入新的 Handler 注册函数。每次回调继续绑定该次 assembly，校验对应 Registry 就绪状态与活跃调用身份。

三份索引相对新目标分支仍仅有本特性插入：根索引 +12/-0，features/specs 各 +1/-0；规约继续使用未冲突的 `S_25_request-method`。本轮只解决合并冲突并同步 PR，未重新执行 UT；第 8.2 节的 784 项结果对应当时的候选与基线，不代替本轮验证。独立排查中的团队测试超时调整未带入本次提交。

## 8.4 按最小实现简化分发（2026-12-16）

按用户要求删除私有调用帧、method 锁定、任务归属复核及额外递归/16 层限制。EventType 的输入校验只依赖请求数据，默认 CORE 直接返回未找到；受信宿主可以直接 trigger，Ops helper 只校验、触发和解封。会话绑定、活跃 Ops、活动 Handler 排除与取消沿用已有 EventBus/Runtime。

USER 改写 method 遵循 Core 的链内不重新匹配语义；本层不增加禁止改名策略。转调另一方法实现时，应再次调用 Ops 以建立新的匹配链。本轮不增加新的公共调用状态抽象、强制 guard 注册机制或 JSON 体积策略。第 8～8.3 节保留旧候选的历史验证，其固定 method、递归错误码和帧清理描述不再作为当前契约；当前行为以 S_25 为准。

Windows / Python 3.11，本轮相关回归 790 项通过，覆盖 23 个测试文件；其中 request.method 契约与真实 ZIP 安装包 66 项。直接 trigger、method 改写且不重新匹配、嵌套调用、Core 活动 Handler 排除、取消、并发和插件安装/卸载/升级均通过。依赖沿用分支锁定的 Core 6b29a03ff3c294ea74aaf45187e7eb941ca40f7f，未修改 Core/EventBus。证据位于本地 `D:\work_space\.codex-temp\request-method-20261214\acceptance-20261216\minimal-method-20261216\` 的 pytest.xml、pytest.log 和 runtime-cleanup.json。三份索引无本轮改动；全仓文档检查仍被未改动的既有 MCP 文档缺少 design_note 阻断。未重跑整仓 UT 或 Gateway/Front/Worker 全服务；远端 CI 以推送后的新报告为准。

## 8.5 必填调用校验与门面封装（2026-12-16）

按用户要求对剩余两项建议做最小调整：register_request_ops 的 invocation_guard 和 bootstrap 的 request_invocation_guard 改为必填，方法入口直接调用校验函数，删除 None 时跳过的分支。省略参数使用 Python 自带的必填参数错误；不增加状态、异常包装或兜底逻辑。纯 EventBus 契约测试显式传入测试校验函数，生产仍使用已有 Runtime。

在现有 ExtensionManager 增加 is_active_invocation(ops)：仅合并 Registry 就绪条件并委托 Runtime。Assembly 的 request、tag、compact 装配直接传该方法，authorize 的调用检查复用同一门面。授权服务已有的版本能力检测与代次读取保持原样；不为消除所有属性访问再增加其他接口。公开门面契约见 [S_01](../../../jiuwenswarm/extensions_v2/docs/specs/S_01_extension-management-facade.md#511-当前-handler-调用校验)。

本轮调整不恢复私有帧、方法锁定、回执缓存或额外重入限制。Windows / Python 3.11 回归 878 项通过，覆盖 26 个文件，其中 request.method 与真实安装包 66 项、标签专项 141 项。包含 Manager 未初始化返回 False、真实 Handler 内校验、调用结束/子任务/停机后拒绝，以及团队 bootstrap 调用方。依赖沿用分支锁定的 Core 6b29a03ff3c294ea74aaf45187e7eb941ca40f7f。证据位于本地 `D:\work_space\.codex-temp\request-method-20261214\acceptance-20261216\guard-facade-20261216\` 的 pytest.xml、pytest.log 和 runtime-cleanup.json。全仓文档检查仍被既有 MCP 文档缺少 design_note 阻断；未重跑整仓 UT 或全服务，远端门禁以新提交实际结果为准。

### 8.6 最小功能测试（2026-12-16）

按用户要求收敛专项测试：request.method 保留 7 项，验证未找到错误、业务错误、USER 改写参数与会话绑定、USER/BUILTIN/CORE 返回顺序、真实 ZIP 中的求和和回显，以及独立插件之间的方法调用。移除大批非法字段枚举、JSON 极限、循环/深度、并发、取消、嵌套排除及升级矩阵，不重复验证 Core/Runtime 的通用机制。安装包夹具直接使用生产 Assembly，不再为抓取 Ops 注入额外命名空间。

标签保留 9 项基本功能和集成测试；另保留原文件中与本次精简无关的 6 项用量身份测试。五个专项文件共 22 项通过，Windows / Python 3.11.15，耗时 10.39 秒，使用分支固定的 Core `6b29a03ff3c294ea74aaf45187e7eb941ca40f7f`。证据位于本地 `D:\work_space\.codex-temp\request-method-20261214\acceptance-20261216\minimal-functional-tests-20261216\` 的 pytest.xml、pytest.log 和 runtime-cleanup.json。

本轮只修改测试和覆盖范围说明，产品实现、公开契约、依赖与索引不变；前面各节的较大测试集数量保留历史含义，不代表当前保留的用例数。未重新执行整仓 UT、跨进程服务或远端 CI。

### 8.7 同步 develop 并解决测试冲突（2026-12-16）

同步 develop `131e208008592f11b49c15a9d0651a81fe9b3a76`。唯一冲突位于 test_session_tags.py：保留第 8.6 节的最小功能测试集合，并接入 develop 将 get_agent_sessions_dir 从 common.utils 迁至 common.paths 的夹具调整；不恢复已删除的边界、并发和取消矩阵。

按新基线固定的 Core `eabf255300b85bea892d28bf706010a1dfbea90c`、agent-security `e6a70fbf7fd56bd9b72d400271ce34d97201389d` 重新验证，Windows / Python 3.11.15，五个专项文件仍为 22 项，全部通过，耗时 38.73 秒。证据位于本地 `D:\work_space\.codex-temp\request-method-conflicts-20261216\minimal-functional\` 的 pytest.xml、pytest.log 和 runtime-cleanup.json；生产源码和依赖版本均使用合并后的实际版本。

三份索引相对新 develop 仍只有本特性插入：根索引 +12/-0，features/specs 各 +1/-0。完整文档检查仍被基线未改动的 MCP 文档缺少 design_note 阻断。本轮未执行整仓 UT、真实模型或完整跨进程服务验收；远端门禁以推送后对应提交的报告为准。

### 8.8 再次同步 develop（2026-12-17）

同步 develop `62a6cf7a46bafa089a2e388a5dc8b55c2ef72d6f`。唯一冲突是管理门面规约的修订日期，采用 2026-12-17；双方关于内置包管理和当前 Handler 调用校验的正文均保留。Manager 自动合并后继续提供 is_active_invocation，不改变本期 method/tag 的契约或最小测试集合。

Windows / Python 3.11.15，按最新基线固定的 Core `c08d6f8a53d4af7d78d21c5a6de54075be25c8e8`、Gateway `c90c20b705a70fc7b97855fd2d3c6efa0d051bb8`、Runtime foundation `a359e1eacacd7de75f229040c43ddc59d006e266` 和 agent-security `e6a70fbf7fd56bd9b72d400271ce34d97201389d` 验证，原五个专项文件共 22 项全部通过，耗时 36.94 秒。证据位于本地 `D:\work_space\.codex-temp\request-method-conflicts-20261217\minimal-functional\` 的 pytest.xml、pytest.log 和 runtime-cleanup.json。

索引相对新 develop 仍只有插入：根索引 +15/-0，features/specs 各 +1/-0；没有重生成或删除既有条目。PR 相对目标分支的差异空白检查通过；整仓文档检查仍由基线 MCP 文档缺少 design_note 阻断。未执行整仓 UT、真实模型或跨进程服务验收，远端结果以本次提交实际报告为准。

## 9. 交付范围与限制

本期增加 Event、Ops、受信宿主分发 helper、输入输出校验、示例与测试。不改 Core / EventBus 接口、不升级依赖、不新增 UI、RPC 或网络服务。真实请求方法如何由未来 Web/CLI 客户端以独立 RPC 传输属于后续入口适配，不把当前内部调用链描述为外部通用 RPC 已开放。
