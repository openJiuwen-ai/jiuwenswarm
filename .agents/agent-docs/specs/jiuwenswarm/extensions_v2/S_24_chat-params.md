---
id: S_24_chat-params
title: chat.params 聊天自定义参数契约
type: S
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
  - agent-runtime
files:
  - jiuwenswarm/common/schema/chat_params.py
  - jiuwenswarm/common/schema/chat_send.py
  - jiuwenswarm/extensions_v2/event_types/chat_params.py
  - jiuwenswarm/extensions_v2/handler_ops/request.py
  - jiuwenswarm/extensions_v2/session_measure/service.py
  - jiuwenswarm/runtime/context.py
  - jiuwenswarm/server/runtime/chat_params/dispatch.py
  - jiuwenswarm/runtime/hooks.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/server/runtime/agent_adapter/prompt_context.py
---

# chat.params / ops.request.params()

## 1. 范围与入口

`chat.send.params.extension_params` 是本次请求的插件自定义参数，默认 `{}`。
受支持的原生外部文本输入在交给 Agent 前由平台触发 `chat.params`，USER 可以补默认值、
校验、改写或拒绝。平台在整条链结束后确认最终结果，再继续原聊天。
后续插件通过 `await ops.request.params()` 读取确认结果。原有聊天发送方法和固定参数保持不变。

Gateway 的 `ChatSendBody(extra="allow")` 和原请求转发保留该字段。
原始数据经过宿主适配、Event 和最终校验，才成为可由后续业务消费的请求快照。
仅能透传额外字段的旧 Server 不等于支持本契约。

不处理 `chat.resume`、中断作答、attach_only、显式 is_supplement、内部 source /
跨会话投递、cron / heartbeat / goal、skip_a2ui、结构化输入、auto_harness 或 app_role。
活跃会话的外部文本输入若进入 `deliver_session_input`，使用同一准备能力；不改变其投递策略。
没有传参数也会进入事件，允许已安装插件提供默认值。

## 2. 参数结构及归属

```json
{
  "session_id": "session-a",
  "query": "Generate this week's report",
  "extension_params": {
    "example.report": {"style": "brief", "max_items": 3}
  }
}
```

上述为 HTTP `/api/v1/chat/completions` 请求体；E2A 请求把这些字段放在原有 params 内。
调用方仍需原有登录、通道及会话访问前置条件。插件参数不提供权限或会话身份。

| 字段 | 类型 / 默认值 | 填写内容、含义及作用 | 修改范围 |
| --- | --- | --- | --- |
| extension_params | JSON object；省略为 `{}` | 本次请求自定义参数全集；显式 null 不等于省略 | 调用方提供初值，USER 可替换内容 |
| extension_params[namespace] | JSON object | 插件命名空间，如 example.report；建议与包 ID 一致，用于避免命名冲突 | USER 按约定处理，保留其他插件仍需消费的部分 |
| namespace 内字段 | JSON 值 | 由插件定义，如 style 表示周报风格、max_items 表示条数；平台不解释这些业务字段 | USER 可新增、删除或改写 |
| session_id / query / mode / model_name 等 | 沿用原契约 | 固定业务参数不进入本事件的可改写输入 | 本事件不能覆盖 |

所有对象键必须为字符串，命名空间为非空字符串。允许 null、布尔、整数、有限浮点、字符串、
数组及对象；不允许非有限浮点和任意 Python 对象。整个自定义参数对象按 UTF-8 JSON
编码不得超过 16 KiB；根集合深度为 0，最大深度为 8。只读事件数组可表现为 tuple，输出
仍按 JSON 数组处理。深度、遍历预算和序列化大小均校验，不能靠循环引用绕过。

命名空间不是新的插件安全沙箱。未知命名空间合法时保留，无消费者就不会自动影响模型。

## 3. Event 输入、输出与 Handler

公开导入位置：`jiuwenswarm.extensions_v2.event_types.chat_params`。

```python
@dataclass(frozen=True, slots=True)
class ChatParamsInput:
    params: ChatParams

@dataclass(frozen=True, slots=True)
class ChatParamsResult:
    params: ChatParams

@dataclass(frozen=True, slots=True)
class ChatParamsDenied:
    deny: str
```

Input / Result 构造时校验、独立复制并深度冻结 params。修改时构造新对象，不原地改动。

| 位置 / 字段 | 类型 / 必填 | 含义、填写内容及效果 |
| --- | --- | --- |
| event.event_input.params | namespace map，必填 | 已复制的自定义参数全集，不是完整 request.params；调用 next 时用新 Input 替换 |
| ChatParamsResult.params | namespace map，成功时必填 | 候选最终参数；USER 可在 next 返回后再加工；只有整条链结束后才被宿主确认 |
| ChatParamsDenied.deny | 去空白后 1–512 字符 | 明确拒绝本次输入的原因；与成功结果互斥，不返回 params；宿主沿既有错误通道返回 |

默认 CORE 返回新的 `ChatParamsResult(params=event.event_input.params)`；不调用模型、
不创建真实 Agent，不改会话元数据或历史。BUILTIN 仅在实际订阅时存在，本特性没有空 BUILTIN。
USER 可以调用 next 继续、直接返回合法结果短路，或返回合法 Denied。
USER 的异常 / 非法编辑沿用 Core EventBus 的 Handler 隔离规则；普通 raise 不等于可靠业务拒绝。

事件匹配复用 `match_pattern_subset`。通常订阅 `{}` 并在 Handler 中判断命名空间；
namespace 里的点不作自动转义，不提供按包 ID 自动路由的 matcher。

## 4. 会话上下文及请求生命周期

平台构造 SessionContext，现有 EventBus 通过 Builder 为每个匹配 Handler 创建并绑定 Ops。
插件读取 `ops.session_context` 属性，不调用它组装上下文。

| 系统字段 | 内容及来源 |
| --- | --- |
| session_id | 已路由的本次目标会话 ID；不是自定义参数提供的身份 |
| cwd | 本边界尚未完成 Adapter 目录解析，固定为 None |
| metadata.request_id | 本次请求 ID |
| metadata.channel_id / user_id | 宿主请求 envelope 中的通道及调用者身份 |
| metadata.req_method | chat.send |

最终参数在 Swarm 所有的 `AgentRequest.trusted_chat_params` 中保存为宿主创建的
`ChatParamsSnapshot`。它以 request_id / session_id / channel_id 绑定，读取返回独立副本；
dataclasses.replace 的请求副本共享撤销状态，结束、错误或关流后全部失效。
params.metadata、params.trusted_chat_params、客户端 processed 标记都不能生成有效快照。
不保存到 session metadata、历史记录或复用 Agent 的全局 last_params。

Adapter 每次覆盖 `run.context.extra.__jiuwenswarm_chat_params__`，包括空值，
不能从客户端嵌套 run extra 或上一轮继承旧值。已有 `prompt.context` 的 SessionContext.metadata
包含 `chat_params`（本次最终值）和 `language`（本次提示语言）。其他事件无需复制这两个字段。
消费插件须把参数变成提示规则或受支持的业务输入；参数不是模型服务的任意关键字参数。

### 4.1 请求级读取 Ops

`await ops.request.params()` 是 `request` 命名空间的无参异步读取方法。它直接使用本次
请求的有效快照，无配套查询事件，不会重跑 `chat.params`。方法对当前请求范围内的插件
Handler 统一可用，包括嵌套事件和仍在有效期内的异步通知。它不依赖事件名、`prompt.context`
或某个特定的 `SessionContext.metadata` 字段。

| 场景 | 返回值或异常 |
| --- | --- |
| 已确认的请求 | 返回 `dict`，顶层为全部插件命名空间，值为对应 JSON 对象。省略 `value` 和 `extension_params` 包装 |
| 已确认且无扩展值 | 返回 `{}` |
| 修改已返回的嵌套对象或数组 | 仅改变该副本，之后的读取与模型输入均保留确认值 |
| 当前 Handler 在准备期、无有效请求或请求已结束 | `RuntimeError("REQUEST_CONTEXT_REQUIRED")`。准备期可在 `chat.params` 使用 `event.event_input.params` |
| Handler 绑定了其他会话，或提供了与请求冲突的 request_id / channel_id | `RuntimeError("REQUEST_CONTEXT_REQUIRED")`。只凭会话 ID 不能找到快照 |
| 调用对象不属于当前活跃插件 Handler | `RuntimeError("UNBOUND_INVOCATION")` |

每次读取只返回扩展参数。不同插件能看到同一份内容，请勿在参数中携带密钥。
宿主仅在推进请求和关闭流时绑定对应执行上下文，向调用者让出流式结果时恢复原上下文。
异步任务沿用同一快照的撤销状态。排队通知若合并成新请求的数据，需同时更新请求绑定。
请求结束后，即使任务仍在运行也无法再取值。

## 5. 接入、兼容及错误

注册：`bootstrap.register_event_types → register_chat_params_events`。
触发：Runtime 的 unary / stream / 活跃输入准备通过独立 RequestHooks 端口调用 Server 适配。
该端口不受旧 `trigger_hook=False` 开关影响，旧 BEFORE_CHAT_REQUEST 行为保留。
同一活跃准备请求不重复触发；之后的新请求重新处理。

默认扩展宿主未装配时：没有非空自定义参数的旧请求继续；显式提供非空参数则返回
CHAT_PARAMS_UNAVAILABLE，不伪装成已执行插件策略。装配了事件但无订阅时直接走 CORE。
注入自定义 RequestHooks 的宿主负责实现新的独立端口；仅实现旧 before_chat 的端口保持兼容。

| 错误码 | 原因及副作用 |
| --- | --- |
| CHAT_PARAMS_INVALID | 请求自定义参数格式、类型、深度或大小非法；不进入事件或 Agent |
| CHAT_PARAMS_DENIED | USER 明确返回合法 Denied；不进入本次 Agent 输入 / 模型执行 |
| CHAT_PARAMS_TIMEOUT | 事件链总处理超过 2 秒；取消等待，不提交快照 |
| CHAT_PARAMS_UNAVAILABLE | 需要处理非空参数，但宿主扩展服务不可用 |
| CHAT_PARAMS_INVALID_RESULT | 事件分发失败或最终结果无效；不提交 |

失败由 Runtime 返回 `chat.error`，含 code、error、detail_key、detail_params；
Web 的 detail_key 有中英文文案；CHAT_PARAMS_DENIED 的 detail_params.reason 是插件拒绝原因，
错误展示须将该对象传给翻译函数进行插值。请求取消传播 CancelledError，不转成成功或普通超时。
错误不承诺撤销入口此前的鉴权、会话路由、设备恢复或旧 Hook 副作用。

后续 prompt.context 保留原有失败后继续原提示的行为；必须执行的拒绝策略放在 chat.params，
不能仅依赖提示词消费者。没有新的界面渲染或自动参数回推。

## 6. 使用与验证入口

- [特性说明与完整调用链](../../../feature-impl/F_20261215_1040_chat-params.md)。
- [可安装示例](../../../../../examples/extensions_v2/chat_params/README.md)。
- 参数与事件：[test_chat_params.py](../../../../../tests/unit_tests/extensions_v2/test_chat_params.py)。
- 安装 ZIP → 公共 Runtime → 真实 Adapter 输入：
  [test_chat_params_integration.py](../../../../../tests/unit_tests/runtime/test_chat_params_integration.py)。

验收区分模型输入构造与真实模型运行；示例输入进入确定的提示 block 不代表 LLM 必然遵守。
