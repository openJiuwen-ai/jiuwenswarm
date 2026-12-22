# AG-UI 接入指南

[English](../en/AG-UI.md)

## 1. 支持范围与协议版本

本接口实现 AG-UI 1.0 协议的文本对话与应用工具子集。请求可省略 `protocolVersion` 或指定 `"1.0"`。其他版本会收到 `UNSUPPORTED_PROTOCOL`。SSE 响应中的 `RUN_STARTED` 固定报告 `"1.0"`。

### 支持的能力

- **运行与会话关联**。通过 `POST /api/ag-ui/run` 提交一个 `threadId` 下的一轮运行。相同身份和会话继续使用原 `threadId`，每次提交使用新的 `runId`。消息历史携带 user、assistant 文本和 assistant 工具调用，以及对应的 tool 结果。
- **文本对话**。接收非空文本 user 消息，保留同步的对话历史。响应以 SSE 发出 assistant 文本的 `TEXT_MESSAGE_START`、`TEXT_MESSAGE_CONTENT` 和 `TEXT_MESSAGE_END` 事件。
- **应用工具调用与恢复**。每轮可通过 `tools` 声明应用工具。每个调用通过 `TOOL_CALL_START`、携带序列化 JSON 对象参数的 `TOOL_CALL_ARGS` 和 `TOOL_CALL_END` 返回。应用收到带待执行调用 ID 的 `RUN_FINISHED` 后，在应用侧执行工具，再用同一 `threadId`、新 `runId`、整批 `role=tool` 结果及最新 `state` 继续。Gateway 校验批次完整性、调用 ID 是否匹配及有无重复。
- **单轮上下文**。请求可携带 JSON `state` 和 `context`，其中每条 `context` 的 `description` 和 `value` 均为字符串。两者仅供当前轮使用，回传工具结果时必须显式提供最新 `state`。`forwardedProps` 映射为宿主 metadata。
- **运行结果与用量**。通过 `RUN_STARTED`、`RUN_FINISHED` 和 `RUN_ERROR` 表达开始、成功和流内失败。宿主提供用量时，`RUN_FINISHED` 可包含 `usage`。
- **宿主执行能力**。根会话使用普通 Work 模式。宿主配置允许时，模型可使用后端工具、MCP、技能及同步子 Agent。SSE 工具调用事件仅用于请求应用执行工具。应用工具仅供主 Agent 使用，名称须与宿主工具区分。

### 暂不支持的能力

- **状态、历史与活动同步**。暂不发送 `STATE_SNAPSHOT`、`STATE_DELTA`、`MESSAGES_SNAPSHOT`、`ACTIVITY_SNAPSHOT` 或 `ACTIVITY_DELTA`。应用负责维护本地状态和消息历史。仅修改 `state` 无法启动运行。
- **其他输出事件**。暂不发送合并的 `TEXT_MESSAGE_CHUNK` 或 `TOOL_CALL_CHUNK`、工具结果事件 `TOOL_CALL_RESULT`、步骤事件 `STEP_*`、推理事件 `REASONING_*`、子 Agent 事件 `SUBAGENT_*`，以及 `RAW` 或 `CUSTOM`。
- **多模态与结构化输出**。暂不支持图片、音频、视频或文件等消息内容，也不提供按请求指定的 JSON Schema 返回结构化回答的能力。新增 user 消息、assistant 对话输出与应用工具结果限于文本。应用工具参数支持 JSON 对象。
- **其他输入形式**。暂不接受新增的 `system`、`developer`、`activity` 或 `reasoning` 消息，也不接受同一轮同时回传工具结果和提交新 user 消息。`parentRunId` 不参与会话关联。
- **人工中断与恢复**。暂不支持 `RUN_FINISHED.outcome.type` 的 `interrupt` 或 `cancelled` 取值。非空 `resume` 会被拒绝。向用户提问时使用普通文本。工具需要额外人工授权时返回拒绝结果。
- **其他传输与能力发现**。暂不提供 AG-UI WebSocket、二进制传输、推送通知、SSE 断线续传或能力查询接口。
- **宿主运行模式**。暂不开放 Code、Team、Plan、Goal、后台派发或宿主审批界面。

## 2. 接入方式

应用通过 Gateway 的 `POST /api/ag-ui/run` 发送消息，以 SSE 接收文本和工具调用。Gateway 将 AG-UI 请求转换成 [E2A](E2A-protocol.md)，交给 JiuwenSwarm 执行；应用无需直接管理 AgentServer 会话。

部署默认启用 AG-UI 路由的 agent-gateway，以及支持客户端工具和 `execution.status` 的 JiuwenSwarm。部署后即可调用接口，无需设置 AG-UI 专用环境变量。服务端按 WebChannel 认证规则确定调用身份和权限。

Gateway 通过 `AGENT_GATEWAY_ENABLE_ORIGIN_CHECK=1` 启用 Origin 校验。[JiuwenSwarm 的 .env 模板](../../jiuwenswarm/resources/.env.template)默认通过其别名 `JIUWENSWARM_ENABLE_ORIGIN_CHECK=1` 开启校验。在 Gateway 配置 `AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS`（别名 `JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS`）时，用逗号分隔应用页面的主机名，`none` 放行不带 `Origin` 的请求。

关闭校验时，接口返回 `Access-Control-Allow-Origin: *`。开启时，允许的跨域请求会在 `Access-Control-Allow-Origin` 中收到回显的请求 `Origin`，响应也带有 `Vary: Origin`。允许的不带 `Origin` 的请求只带 `Vary: Origin`，省略 `Access-Control-Allow-Origin`。来源校验失败时返回 HTTP 403（`ORIGIN_NOT_ALLOWED`）。

Gateway 按调用身份和 `threadId` 关联宿主会话，`runId` 标识一次运行。同一会话的后续请求继续使用原 `threadId`，每轮使用新的 `runId`。

新建 AG-UI 会话的模型由宿主配置决定。会话使用宿主固定的通用提示词，应用每轮通过 `messages`、`tools`、`state` 和 `context` 提供任务与数据。AgentServer 会拒绝在默认执行配置下携带非空 `role_instructions` 的 `session.create` 请求。

```mermaid
sequenceDiagram
    participant A as 应用
    participant G as Gateway
    participant H as JiuwenSwarm
    A->>G: POST 历史消息和一条新用户消息
    G->>G: 校验身份、历史和运行 ID
    alt 请求校验失败
        G-->>A: HTTP 错误和 JSON 错误体
    else 请求准备完成
        G-->>A: SSE RUN_STARTED
        G->>H: E2A chat.send
        H-->>G: execution.status 确认接收，再输出内容
        G-->>A: 文本事件或应用工具调用，可同时出现
        alt 宿主确认完成或进入工具等待
            G-->>A: RUN_FINISHED 带 pendingToolCallIds
            opt 存在待执行工具
                A->>A: 执行整批工具并更新状态
                A->>G: POST 同一线程、新 runId、历史及整批工具结果和 state
                G->>H: 用工具结果恢复执行
                Note over A,G: 新一轮 SSE 按相同规则返回
            end
        else 流内执行失败
            G-->>A: RUN_ERROR
        end
    end
```

## 3. 发起对话

请求使用 `Content-Type: application/json` 和 `Accept: text/event-stream`。下面是首轮请求体：

```json
{
  "threadId": "counter-thread",
  "runId": "run-1",
  "messages": [{"id": "user-1", "role": "user", "content": "将计数器设为 3"}],
  "tools": [{
    "name": "set_counter",
    "description": "设置计数器",
    "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}
  }],
  "state": {"counter": 0},
  "context": []
}
```

后续请求保留已同步消息的 ID、角色和顺序，再追加一条文本用户消息，或一整批工具结果；这两类新增输入不能混在同一轮。应用需保存流中生成的 assistant 消息和工具调用，不能只发送最新一句话。

`state` 和 `context` 是本轮临时应用数据，在执行及工具恢复时提供给模型，不写入持久对话。`forwardedProps` 映射为宿主 metadata，不自动注入模型，也不能改变身份、渠道或权限。仅更新状态不能启动一轮运行。

### 请求属性

| JSON 字段 | 类型 / 必填条件 | 测试时检查什么 |
| --- | --- | --- |
| `threadId` | 字符串，必填 | 非空白。同一身份续聊、回传工具结果均沿用原值。 |
| `runId` | 字符串，必填 | 非空白。同一身份、同一线程内每次提交使用新值。 |
| `messages` | 消息数组，必填 | 提交完整历史和本轮新增输入。每条消息的 `id` 为非空白字符串，在数组内唯一。 |
| `messages[].role`、`content` | 角色字符串，内容按角色填写 | 新增 `user` 只接受非空白文本。历史中的 `assistant` 保存拼接文本和工具调用，纯工具调用可省略文本。 |
| `messages[].toolCalls` | assistant 历史中的调用数组 | 消息 `id` 取流中的 `parentMessageId`。每项记录调用 `id`、`type: "function"`、`function.name` 和 JSON **字符串** `function.arguments`。 |
| `messages[].toolCallId`、`error` | tool 消息必填调用 ID，出错时可加错误字符串 | tool 消息有自己的新 `id`。`toolCallId` 引用原调用，`content` 必填，可为字符串或纯文本分段数组；结构化结果可序列化成文本。 |
| `tools` | 对象数组，可选 | 每项提供唯一非空白 `name`、字符串 `description`、对象类型的 JSON Schema `parameters`（含 `"type":"object"`）。 |
| `state` | JSON 值，首轮可选，回传工具结果时必须显式携带 | 提供工具执行后的最新状态，例如 `{"counter":3}`。 |
| `context` | 对象数组，可选 | 每项的 `description` 和 `value` 均为字符串，仅本轮有效。 |
| `forwardedProps` | JSON 值，可选 | 传入本轮宿主 metadata。 |
| `protocolVersion` | 字符串，可选 | 使用 `"1.0"` 或省略。 |
| `parentRunId`、`resume` | 可省略 | 适配器不使用 `parentRunId` 关联会话；非空 `resume` 数组会被拒绝。 |

## 4. 应用工具闭环

`tools` 声明本轮可用的应用工具。宿主保留已有后端工具；应用工具不能与其重名，也不会复制到子 Agent。每轮重新声明工具，省略或传空数组会移除本接入此前注册的工具。

工具执行按以下步骤完成：

1. 接收 `TOOL_CALL_START / ARGS / END`，保存工具调用 ID、名称和完整参数。
2. 在应用侧执行该批工具，更新应用状态。
3. 使用新的 `runId`，在消息历史后追加全部 `role=tool` 结果，以 `toolCallId` 对应调用 ID，并携带最新 `state`。
4. Gateway 将结果转换为宿主原生中断恢复输入，模型继续回答。

必须一次返回整个等待批次。缺失、重复或未知结果会被拒绝；不能在等待工具时直接追加用户消息。工具结果目前只支持文本。即使下一轮不再声明某工具，已发出的调用仍可返回结果。

## 5. 结束、错误与恢复

流包含 `RUN_STARTED`、文本消息事件、应用工具事件，以及 `RUN_FINISHED` 或 `RUN_ERROR`。等待应用工具也会结束当前运行，应用完成工具后需发起下一轮；它不等于整个对话已经完成。

Gateway 根据宿主 `execution.status` 判断执行成功或进入工具等待，不能仅凭文本结束或连接关闭判断成功。请求校验错误在开始流之前以 HTTP 错误返回，流内失败通过 `RUN_ERROR` 表达。

断线或超时会触发 Gateway 对当前宿主执行的定向取消。已经持久化的工具等待点可用于后续恢复，但不支持断线续传 SSE 或自动重放在途执行。重开线程时 Gateway 会核对宿主历史，历史不匹配需处理后再继续。

取消工具等待时，宿主提交检查点并写入取消状态后才确认成功。写入失败时，宿主返回取消未确认。

### SSE 事件类型与响应属性

以下字段约定适用于本 Gateway 的 AG-UI 接口。HTTP 200 响应类型为 `text/event-stream`。每个事件以 `data: <JSON>` 发送并以空行结束。JSON 必须包含字符串字段 `type`，用于识别事件。

| 事件类型 | 必填 JSON 字段（均不含 `type`） | 测试时检查 |
| --- | --- | --- |
| `RUN_STARTED` | `threadId`, `runId`, `protocolVersion` | 首帧；`threadId`、`runId` 与请求一致，`protocolVersion` 为 `"1.0"`。 |
| `TEXT_MESSAGE_START` | `messageId`, `role` | `messageId` 为字符串，`role` 为 `"assistant"`。 |
| `TEXT_MESSAGE_CONTENT` | `messageId`, `delta` | 两者均为字符串。内容事件的 ID 与开始事件一致，按到达顺序拼接 `delta`。 |
| `TEXT_MESSAGE_END` | `messageId` | ID 与对应的开始、内容事件一致；该消息文本收齐，本轮仍可能有工具调用。 |
| `TOOL_CALL_START` | `toolCallId`, `toolCallName`, `parentMessageId` | 均为字符串；调用 ID 唯一，工具名已声明，父 ID 标识 assistant 消息。纯工具轮也用此父 ID 构造历史。 |
| `TOOL_CALL_ARGS` | `toolCallId`, `delta` | 两者均为字符串。按已开始的调用 ID 拼接参数，在该调用结束后解析为 JSON 对象。 |
| `TOOL_CALL_END` | `toolCallId` | 对应已开始的调用；参数收齐后继续收集本批其他调用。 |
| `RUN_FINISHED` | `threadId`, `runId`, `outcome` | 成功终态；两个 ID 与请求一致，`outcome.type` 为 `"success"`，`pendingToolCallIds` 为字符串数组，并与收到的调用 ID 及顺序一致。数组为空时可续聊，非空时执行整批并在下一轮回传。 |
| `RUN_ERROR` | `message`, `code` | 失败终态；两者均为字符串。保留错误码及该请求的两个 ID 用于排查。 |

在 `RUN_FINISHED` 中，`outcome` 必须是对象，且必须包含 `type` 和 `pendingToolCallIds`，即使没有待执行工具也要返回空数组。`usage` 为可选属性。宿主未提供用量时，Gateway 省略该字段。出现时，检查它是对象数组，并校验每项中实际提供的 `inputTokens`、`outputTokens`、`totalTokens`、`cachedInputTokens` 为整数。

### 事件流返回规则

- **成功流**。完整的 HTTP 200 SSE 响应以一个 `RUN_STARTED` 开始，以一个 `RUN_FINISHED` 结束。中间可以有文本事件、应用工具事件或两者都有；文本消息和工具调用不存在时，相应事件组省略。
- **文本顺序**。文本消息按 `TEXT_MESSAGE_START`、零个或多个 `TEXT_MESSAGE_CONTENT`、`TEXT_MESSAGE_END` 的顺序发送。该消息所有事件使用相同的 `messageId`。同一运行内，主任务的正文和后续任务的可见补充按到达顺序拼接。即使模型一次性返回完整回答，应用也可以立即展示正文。纯文本运行成功时，文本消息在宿主确认完成后结束；有客户端工具调用时，文本消息在首个工具调用事件之前结束。
- **工具顺序**。每个应用工具调用按 `TOOL_CALL_START`、`TOOL_CALL_ARGS`、`TOOL_CALL_END` 的顺序发送。参数按 `toolCallId` 收集并解析为对象。`TOOL_CALL_START.parentMessageId` 是该轮 assistant 消息的 ID；有文本时与其 `messageId` 相同，纯工具调用时也用它作为 assistant 历史消息 ID。批次中的调用顺序由 `RUN_FINISHED.outcome.pendingToolCallIds` 保持。
- **请求 ID 回显**。`RUN_STARTED` 和 `RUN_FINISHED` 的 `threadId`、`runId` 必须与本次请求一致。`RUN_STARTED.protocolVersion` 固定为 `"1.0"`，即使请求省略了版本字段。
- **终态与成功判断**。`RUN_FINISHED` 的 `outcome.type` 为 `"success"`，其待执行 ID 列表与本轮已发出的工具调用 ID 一一对应且顺序相同。空列表表示当前没有待执行的应用工具。客户端收到终态前不得把文本结束或连接关闭当作运行成功。
- **失败返回**。开流前的请求错误通过非 200 HTTP 状态和 JSON 字符串字段 `error`、`code` 返回，不产生 SSE 事件。SSE 已开始后的失败以 `RUN_ERROR` 结束，事件包含字符串 `message` 和 `code`，不回显 `threadId`、`runId`；客户端用当前请求上下文关联错误。该流不再发送 `RUN_FINISHED`。

### SSE 测试场景

- **纯文本完成**。检查 HTTP 200、`Content-Type` 和 SSE 分帧。确认 `RUN_STARTED` 在首帧，文本事件按开始、内容、结束的顺序到达。拼接的文本与预期一致，末帧是 `RUN_FINISHED`，其待执行列表为空。分别覆盖宿主提供和省略用量的情况。
- **工具等待与恢复**。覆盖纯工具和文本加工具的场景。检查每个调用的开始、参数和结束事件，确认 `parentMessageId` 对应历史中保存的 assistant 消息。有文本时，它也应匹配 `messageId`。核对 `RUN_FINISHED` 中的调用列表，再用原线程、新 `runId` 和最新 `state` 回传整批结果，检查下一轮正常恢复。
- **流内失败**。模拟宿主失败或在发出完成状态前结束输出，确认末帧为 `RUN_ERROR`，`message` 为错误说明，`code` 与场景匹配，且全流没有 `RUN_FINISHED`。
- **开流前失败**。提交无效请求，检查 HTTP 错误状态及 JSON 响应中的字符串 `error` 和 `code`。
