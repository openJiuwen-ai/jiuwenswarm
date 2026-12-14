---
id: S_24_request-method
title: 自定义方法命名空间与 request.method 分发规约
type: S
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
---

# 自定义方法命名空间规约

修订日期：2026-12-14。详细字段、调用链和案例见 [request.method / ops.request.method](../../../features/F_20261214_1520_request-method.md)。

## 1. 范围与接口

| 接口 | 输入 | 成功 | 失败 |
| --- | --- | --- | --- |
| Ops | `await ops.request.method(method, args=None)` | 独立的 JSON value，包括 None | RequestMethodError，具有 code/message |
| Event | `request.method`，RequestMethodInput(method, args) | `{"value": JSON}` | `{"error":{"code":str,"message":str}}` |
| 受信宿主接入 | `dispatch_request_method(bus, method, args=None, session_context=None)`；上下文为仅关键字参数 | 与 Ops 相同 | 与 Ops 相同 |

事件只有两个命名段，Ops 有三个命名段。method 是业务路由名称，不是 EventBus 事件名。业务实现由插件订阅 request.method 并使用 method matcher 提供；平台默认 CORE 不执行任意宿主方法。

本项不增加客户端 RPC、Gateway 路由、HTTP 接口或前端。不将 Claude 的通用插件接口等同为本地的同名方法。

## 2. 输入与输出

- RQM-01：method 区分大小写，长度不超过 256 字符，至少含两个点分隔的段；每段以 ASCII 字母开头，随后可含字母、数字、下划线和短横线。不接受空段、首尾空白、斜杠或私有段。例如 example.sum、orders.v2.lookup。
- RQM-02：args 可省略，默认 None。只接受 JSON 标量、字符串键对象和数组；拒绝非有限浮点、循环、任意 Python 对象与非字符串键。结构最大深度为 32（根为 0），最多 10000 个值节点。入参独立复制，事件中的对象和数组分别为只读 Mapping 与 tuple；USER 应构造新的 RequestMethodInput 或 replace 改写 args。
- RQM-03：value/error 必须且只能出现一个，不允许额外顶层字段。value 可为任意满足 RQM-02 数据规则的 JSON，包括 None。Ops 返回独立 dict/list，不与方法实现持有的数据共享可变引用。
- RQM-04：error 只包含 code 和 message。code 匹配 `[A-Z][A-Z0-9_]{0,63}`；message 去首尾空白后 1～512 字符。Ops 保留这两项到 RequestMethodError 属性；异常的字符串表示为 code，框架不自动添加原始参数或堆栈。

## 3. 分发与会话不变量

- RQM-05：启动时注册事件和唯一默认 CORE，并在 ops.build 的 BUILTIN 中登记 request 命名空间及 method 方法。沿用现有 Builder，不新增 Core 类型、EventBus 接口或依赖升级。
- RQM-06：每次调用建立任务私有分发帧，固定原 method 和受信 SessionContext。USER 可以改写合法 args、继续 next、直接返回成功值或业务错误；不得改写 method、会话或包身份。参数中同名 session_id 只是业务数据，不用于平台重绑。
- RQM-07：SessionContext 由外层平台业务提供并经 Ops 继承；分发器不收集目录、不查找会话、不从业务 JSON 推断身份。None 用于无会话方法；需要会话的方法由其实现明确检查。
- RQM-08：USER/BUILTIN/CORE 顺序、精确子集 matcher、活动 Handler 跳过和故障隔离沿用当前 Core。一个 USER 可短路成功，此时后续 BUILTIN/CORE 不执行。所有匹配实现都继续时，默认 CORE 返回 METHOD_NOT_FOUND；不会将名字转交既有 RPC、反射调用或系统命令。
- RQM-09：每个新调用都按当前活动包重新匹配，不缓存方法实现。安装、升级、重载和卸载遵循 Registry 生命周期。生产 Ops 调用前使用 Runtime.is_active_invocation 校验，结束后保存的 Ops 或子任务借用 Ops 被拒绝。
- RQM-10：同一继承分发链中，同一 bus+method 再入报 METHOD_REENTRANT，超过 16 层报 METHOD_DEPTH_EXCEEDED。不同任务独立起始的同名调用互不冲突。返回、异常和取消均使调用帧失活并恢复 ContextVar。

普通辅助函数可以接收当前 Handler 的 Ops 后调用方法；不是脱离 Handler 的全局客户端。受信平台新增入口通过宿主 helper 建立同样的私有帧；裸 trigger 不具备该调用状态，不能替代 helper。

## 4. 失败与副作用

平台错误包括 INVALID_METHOD、INVALID_METHOD_ARGS、INVALID_METHOD_CONTEXT、INVALID_METHOD_RESULT、UNBOUND_INVOCATION、METHOD_NOT_FOUND、METHOD_REENTRANT、METHOD_DEPTH_EXCEEDED。INVALID_METHOD_RESULT 是最终回执校验失败；某个 USER 返回非法结果或抛普通异常时，Core 可以隔离该 Handler 并继续后续链，最终结果可能由其他实现或默认 CORE 给出。业务错误应返回结构化 error，不依赖抛普通异常稳定透传。

取消继续向上传播；平台清理分发帧，但不承诺撤销插件已经执行的业务。方法的鉴权、输入业务约束、事务、重试和幂等由实现者负责。命名空间用于路由和避免名称混淆，不授予宿主权限，也不构成插件之间的安全沙箱。

## 5. 验证入口

- [契约与事件链测试](../../../../../tests/unit_tests/extensions_v2/test_request_method.py)。
- [真实安装包与生产装配测试](../../../../../tests/unit_tests/extensions_v2/test_request_method_packages.py)。
- [可安装示例](../../../../../examples/extensions_v2/request_method/README.md)。

执行结果、候选与限制由关联特性文档维护，不将示例声明或本地测试等同于远端 CI。
