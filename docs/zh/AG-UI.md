# AG-UI 接入指南

[English](../en/AG-UI.md)

## 1. 接入方式

应用通过 Gateway 的 `POST /api/ag-ui/run` 发送消息，以 SSE 接收文本和工具调用。Gateway 将 AG-UI 请求转换成 [E2A](E2A-protocol.md)，交给 JiuwenSwarm 执行；应用无需直接管理 AgentServer 会话。

Gateway 按调用身份和 `threadId` 关联宿主会话，`runId` 标识一次运行。同一会话的后续请求继续使用原 `threadId`，每轮使用新的 `runId`。

```mermaid
sequenceDiagram
    participant A as 应用
    participant G as Gateway
    participant H as JiuwenSwarm
    A->>G: POST 历史消息和一条新用户消息
    G->>G: 校验 Origin、身份、历史和运行 ID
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

## 2. 启用入口

需要部署包含 AG-UI 路由的 agent-gateway，以及支持客户端工具和 `execution.status` 的 JiuwenSwarm。

浏览器接入需要在 Gateway 进程中设置以下两项，并重启 Gateway。下面以本地猜拳示例的页面地址为例。

```bash
export AG_UI_ENABLED=1
export AG_UI_ALLOWED_ORIGINS=http://127.0.0.1:19801
```

接口默认关闭。Gateway 校验浏览器请求的 Origin，按协议、主机和端口精确匹配。`AG_UI_ALLOWED_ORIGINS` 可用逗号分隔多个页面来源。

新建 AG-UI 会话的模型由宿主配置决定。会话使用宿主固定的通用提示词，应用每轮通过 `messages`、`tools`、`state` 和 `context` 提供任务与数据。AgentServer 会拒绝在默认执行配置下携带非空 `role_instructions` 的 `session.create` 请求。

入口复用 WebChannel 的认证。身份与权限由服务端确定，不能通过应用状态覆盖。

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

HTTP 200 响应类型为 `text/event-stream`。每帧形如 `data: <JSON>`，以空行分隔。按 JSON 中的字符串字段 `type` 识别事件。

| 事件类型 | 除 `type` 外的 JSON 字段 | 客户端断言 |
| --- | --- | --- |
| `RUN_STARTED` | `threadId`, `runId`, `protocolVersion` | 首帧，两个 ID 与请求一致，版本为 `1.0`。 |
| `TEXT_MESSAGE_START` | `messageId`, `role` | 开始一条文本消息，角色为 `assistant`。 |
| `TEXT_MESSAGE_CONTENT` | `messageId`, `delta` | 按消息 ID 顺序拼接文本增量。 |
| `TEXT_MESSAGE_END` | `messageId` | 该消息文本收齐，本轮仍可能有工具调用。 |
| `TOOL_CALL_START` | `toolCallId`, `toolCallName`, `parentMessageId` | 保存调用 ID、已声明的工具名及所属 assistant 消息 ID。纯工具轮也用此父 ID 构造历史。 |
| `TOOL_CALL_ARGS` | `toolCallId`, `delta` | 按调用 ID 拼接参数字符串，再解析为 JSON 对象。 |
| `TOOL_CALL_END` | `toolCallId` | 该调用参数收齐，继续收集本批其他调用。 |
| `RUN_FINISHED` | `threadId`, `runId`, `outcome`, `usage` | 成功终态。待调用列表为空时可续聊，非空时执行整批并在下一轮回传。 |
| `RUN_ERROR` | `message`, `code` | 失败终态，保留错误码及该请求的两个 ID 用于排查。 |

| 响应属性 | 线上类型 | 取值与含义 |
| --- | --- | --- |
| 各 ID、名称、`role`、`protocolVersion`、`delta` | 字符串 | ID 用于关联事件。`delta` 随事件类型携带文本或序列化的工具参数。 |
| `outcome.type`、`outcome.pendingToolCallIds` | 字符串、字符串数组 | Gateway 返回 `"success"` 和按发起顺序排列的待执行调用 ID；与已收集调用核对一致后执行。 |
| `usage` | 可选对象数组 | 宿主提供时可含整数字段 `inputTokens`、`outputTokens`、`totalTokens`、`cachedInputTokens`。 |
| `message`、`code` | `RUN_ERROR` 中的字符串 | 分别为错误说明和机器可读错误码。开流前 Gateway 返回 HTTP 错误，JSON 属性为 `error` 和 `code`，均为字符串。 |

## 6. 当前边界

当前实现支持 AG-UI 1.0 的文本对话与应用工具闭环，根会话使用普通 Work 模式。后端工具、MCP、技能及同步子 Agent 按宿主配置可用。

不开放 Code、Team、Plan、Goal、后台派发和宿主交互审批界面，也不支持 AG-UI `resume` 输入。需要询问用户时使用普通文本；工具执行若需要新的人工授权，会返回拒绝结果，已有权限规则仍生效。
