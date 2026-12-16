# AG-UI integration guide

[中文](../zh/AG-UI.md)

## 1. Supported scope and protocol version

This endpoint implements the text conversation and application tool subset of AG-UI 1.0. Omit `protocolVersion` or set it to `"1.0"` in the request. Other versions receive `UNSUPPORTED_PROTOCOL`. The SSE `RUN_STARTED` event always reports `"1.0"`.

### Supported capabilities

- **Run and thread association.** Submit one run under a `threadId` through `POST /api/ag-ui/run`. Continue with the same `threadId` for the same identity and conversation, and use a new `runId` for each submission. The message history carries user and assistant text, assistant tool calls, and their corresponding tool results.
- **Text conversations.** Send a nonempty text user message and retain synchronized conversation history. Assistant text is returned over SSE as `TEXT_MESSAGE_START`, `TEXT_MESSAGE_CONTENT` and `TEXT_MESSAGE_END` events.
- **Application tool calls and recovery.** Declare application tools per run through `tools`. Each call produces `TOOL_CALL_START`, `TOOL_CALL_ARGS` carrying arguments as a serialized JSON object, and `TOOL_CALL_END`. After receiving `RUN_FINISHED` with pending call IDs, execute the tools in the application and continue with the same `threadId`, a new `runId`, the complete batch of `role=tool` results and the latest `state`. Gateway checks batch completeness, matching call IDs and duplicates.
- **Per-run context.** Requests can include JSON `state` and `context` entries with string fields `description` and `value`. Both apply only to the current run. Submitting tool results requires explicitly sending the latest `state`. `forwardedProps` becomes host metadata.
- **Run outcomes and usage.** `RUN_STARTED`, `RUN_FINISHED` and `RUN_ERROR` represent run start, success and in-stream failure. `RUN_FINISHED` may include `usage` when the host provides usage data.
- **Host execution.** The root session uses ordinary Work mode. Host configuration determines access to backend tools, MCP, skills and synchronous child agents. SSE tool-call events request execution by the application. Application tools are scoped to the root agent and must have names distinct from host tools.

### Capabilities not currently supported

- **State, history and activity synchronization.** The endpoint does not emit `STATE_SNAPSHOT`, `STATE_DELTA`, `MESSAGES_SNAPSHOT`, `ACTIVITY_SNAPSHOT` or `ACTIVITY_DELTA`. The application maintains its local state and message history. A change to `state` alone cannot start a run.
- **Other output events.** The endpoint does not emit the combined `TEXT_MESSAGE_CHUNK` or `TOOL_CALL_CHUNK` events, `TOOL_CALL_RESULT`, step events (`STEP_*`), reasoning events (`REASONING_*`), subagent events (`SUBAGENT_*`), or `RAW` or `CUSTOM`.
- **Multimodal content and structured responses.** Image, audio, video and file content are unsupported, as are responses constrained to a JSON Schema supplied in the request. New user messages, assistant conversation output and application tool results are text only. Application tool arguments support JSON objects.
- **Other input forms.** The endpoint does not accept new `system`, `developer`, `activity` or `reasoning` messages, or a new user message alongside tool results in the same run. `parentRunId` has no role in session association.
- **Human interrupts and resumption.** The endpoint does not emit `interrupt` or `cancelled` as `RUN_FINISHED.outcome.type`. Nonempty `resume` arrays are rejected. Questions for users use ordinary text. A tool that requires additional human authorization returns a rejection result.
- **Other transports and capability discovery.** AG-UI WebSocket, binary transport, push notifications, SSE stream resumption and a capabilities endpoint are unavailable.
- **Host operating modes.** Code, Team, Plan, Goal, background dispatch and host approval interfaces are unavailable.

## 2. Connection model

Applications send requests to Gateway's `POST /api/ag-ui/run` and receive text and tool calls over SSE. Gateway translates AG-UI into [E2A](E2A-protocol.md) for JiuwenSwarm; applications do not manage AgentServer sessions directly.

Deploy an agent-gateway version that enables the AG-UI route by default and a JiuwenSwarm version that supports client tools and `execution.status`. The endpoint is available after deployment without any AG-UI environment variables. The server applies WebChannel authentication rules to determine the caller's identity and permissions.

Set `AGENT_GATEWAY_ENABLE_ORIGIN_CHECK=1` to enable Origin validation. The [JiuwenSwarm .env template](../../jiuwenswarm/resources/.env.template) enables it by default through the alias `JIUWENSWARM_ENABLE_ORIGIN_CHECK=1`. Set `AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS` (alias `JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS`) to a comma-separated list of allowed app hostnames. The `none` entry allows requests without an `Origin` header.

With validation disabled, the endpoint returns `Access-Control-Allow-Origin: *`. With validation enabled, responses to allowed cross-origin requests echo the request's `Origin` in `Access-Control-Allow-Origin` and include `Vary: Origin`. Allowed requests without an `Origin` header receive only `Vary: Origin` among those headers. Requests that fail Origin validation receive HTTP 403 (`ORIGIN_NOT_ALLOWED`).

Gateway associates a host session with the authenticated identity and `threadId`. Keep the thread ID for subsequent requests and use a new `runId` for each run.

The host selects the model for new AG-UI sessions based on its configuration. Sessions use a fixed, general-purpose host prompt. Applications supply tasks and data through `messages`, `tools`, `state` and `context` on each run. AgentServer rejects `session.create` requests with nonempty `role_instructions` under the default execution profile.

```mermaid
sequenceDiagram
    participant A as App
    participant G as Gateway
    participant H as JiuwenSwarm
    A->>G: POST history + one user message
    G->>G: Check identity, history and run ID
    alt Invalid request
        G-->>A: HTTP error JSON
    else Request prepared
        G-->>A: SSE RUN_STARTED
        G->>H: E2A chat.send
        H-->>G: execution.status accepted, then output
        G-->>A: Text events and/or application tool calls
        alt Host confirms completion or tool wait
            G-->>A: RUN_FINISHED with pendingToolCallIds
            opt Pending calls
                A->>A: Execute the batch and update state
                A->>G: POST same thread, new run, history + all tool results + state
                G->>H: Resume execution with tool results
                Note over A,G: New SSE stream follows the same rules
            end
        else Execution fails while streaming
            G-->>A: RUN_ERROR
        end
    end
```

## 3. Start a conversation

Send `Content-Type: application/json` and `Accept: text/event-stream`. A first request can look like this:

```json
{
  "threadId": "counter-thread",
  "runId": "run-1",
  "messages": [{"id": "user-1", "role": "user", "content": "Set the counter to 3"}],
  "tools": [{
    "name": "set_counter",
    "description": "Set the counter",
    "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}
  }],
  "state": {"counter": 0},
  "context": []
}
```

Subsequent requests preserve the IDs, roles and order of synchronized messages, then append either one text user message or a complete batch of tool results. Do not mix both in one run. Retain assistant messages and tool calls received from the stream; sending only the latest user message is insufficient.

`state` and `context` supply temporary application data to the model during execution and tool recovery, without becoming persistent conversation messages. `forwardedProps` becomes host metadata; it is not automatically injected into the model and cannot change identity, channel or permissions. State-only runs are unsupported.

### Request properties

| JSON field | Type / requirement | What to check |
| --- | --- | --- |
| `threadId` | Required string | Nonblank. Reuse for follow-ups and tool results under the same identity. |
| `runId` | Required string | Nonblank. Use a fresh value for each submission in that identity and thread. |
| `messages` | Required message array | Include synchronized history and the new input. Every message has a nonblank string `id`, unique in the array. |
| `messages[].role`, `content` | String role, content depends on role | A new `user` message requires nonblank text. Keep assembled text and calls in the historical `assistant` message. A tool-only assistant message may omit text. |
| `messages[].toolCalls` | Call array in assistant history | Use the streamed `parentMessageId` as the message ID. Save each call's `id`, `type: "function"`, `function.name` and JSON **string** `function.arguments`. |
| `messages[].toolCallId`, `error` | Required call ID on tool messages, optional error string | Give the tool message a fresh `id`. Reference the original call with `toolCallId`. Required `content` accepts a string or text-only parts. Serialize structured results as text. |
| `tools` | Optional object array | Supply a unique nonblank `name`, string `description` and JSON Schema `parameters` with `"type":"object"`. |
| `state` | JSON value, optional initially, explicitly required with tool results | Send the updated state, e.g. `{"counter":3}`. |
| `context` | Optional object array | Each entry has string fields `description` and `value` for this run. |
| `forwardedProps` | Optional JSON value | Passed into host metadata for this run. |
| `protocolVersion` | Optional string | Use `"1.0"` or omit. |
| `parentRunId`, `resume` | May be omitted | The adapter ignores `parentRunId` for session routing and rejects a nonempty `resume` array. |

## 4. Execute application tools

`tools` declares the application's available tools for this run. Host tools remain available; application tools cannot shadow them and are not copied to child agents. Declare tools on every run: omitting the field or sending an empty array removes this integration's previous declarations.

1. Receive `TOOL_CALL_START / ARGS / END` and retain each call's ID, name and complete arguments.
2. Execute the batch in the application and update its state.
3. Start a new `runId`, append all `role=tool` results to the message history, match each `toolCallId` to its call, and include the latest `state`.
4. Gateway converts the results into native host interrupt recovery input so the model can continue.

Return the entire pending batch together. Missing, duplicate or unknown results are rejected; a new user message cannot replace pending results. Tool results currently support text only. An outstanding call can still be resolved after its tool is removed from the next declaration.

## 5. Completion, errors and recovery

The stream includes `RUN_STARTED`, text events, application tool events, and `RUN_FINISHED` or `RUN_ERROR`. Waiting for application tools also ends the current run; submit their results in a new run to continue the conversation.

Gateway uses host `execution.status` facts to establish completion or tool waiting. Text completion and connection closure alone do not establish success. Validation failures before streaming return HTTP errors; failures within the stream produce `RUN_ERROR`.

Disconnects and timeouts trigger targeted cancellation of the current host execution. Persisted tool waiting points support subsequent recovery, but SSE reconnection and automatic replay of in-flight execution are unsupported. Reopening a thread checks host history; mismatches must be resolved before continuing.

When cancelling a run that is waiting for tools, the host confirms cancellation after committing the checkpoint and recording the cancelled state. A write failure leaves cancellation unconfirmed.

### SSE events and response properties

These field requirements apply to this Gateway's AG-UI endpoint. The HTTP 200 response uses `text/event-stream`. Each event contains `data: <JSON>` followed by a blank line. The JSON must contain the string field `type`, which identifies the event.

| Event type | Required JSON fields besides `type` | What to check |
| --- | --- | --- |
| `RUN_STARTED` | `threadId`, `runId`, `protocolVersion` | First frame. `threadId` and `runId` match the request, and `protocolVersion` is `"1.0"`. |
| `TEXT_MESSAGE_START` | `messageId`, `role` | `messageId` is a string and `role` is `"assistant"`. |
| `TEXT_MESSAGE_CONTENT` | `messageId`, `delta` | Both are strings. The ID matches the start event. Append each `delta` in arrival order. |
| `TEXT_MESSAGE_END` | `messageId` | Matches the corresponding start and content events. Closes this text message. Tool calls may follow. |
| `TOOL_CALL_START` | `toolCallId`, `toolCallName`, `parentMessageId` | All are strings. The call ID is unique, the name was declared, and the parent identifies the assistant message, including in a tool-only run. |
| `TOOL_CALL_ARGS` | `toolCallId`, `delta` | Both are strings. Collect arguments for the started call and parse the combined string as a JSON object after the call ends. |
| `TOOL_CALL_END` | `toolCallId` | Matches a started call. Closes its arguments. Continue collecting the batch. |
| `RUN_FINISHED` | `threadId`, `runId`, `outcome` | Success terminal. IDs match the request, `outcome.type` is `"success"`, and `pendingToolCallIds` is a string array matching the collected call IDs in order. An empty list permits a new user turn. Otherwise execute and return the entire batch in the next run. |
| `RUN_ERROR` | `message`, `code` | Failure terminal. Both are strings. Record the code and the two IDs from the request for diagnosis. |

On `RUN_FINISHED`, `outcome` must be an object with both `type` and `pendingToolCallIds`. The list must be present even when empty. The optional `usage` field is omitted when the host provides no usage data. When present, check that it is an array of objects and that any `inputTokens`, `outputTokens`, `totalTokens` or `cachedInputTokens` fields in each item are integers.

### Event stream response rules

- **Successful streams.** A complete HTTP 200 SSE response starts with one `RUN_STARTED` and ends with one `RUN_FINISHED`. Text events, application tool events or both may appear between them. An event group is omitted when the run has no corresponding text message or tool call.
- **Text ordering.** A text message is sent as `TEXT_MESSAGE_START`, zero or more `TEXT_MESSAGE_CONTENT` events, then `TEXT_MESSAGE_END`. All events for that message use the same `messageId`. Append the main answer and any visible follow-up text from the same run in arrival order. The application can display the text immediately, including when the model returns its answer in one piece. On a successful text-only run, the message ends when the host confirms completion. When the run requests client tools, the message ends before the first tool-call event.
- **Tool ordering.** Each application tool call is sent as `TOOL_CALL_START`, `TOOL_CALL_ARGS`, then `TOOL_CALL_END`. Collect arguments by `toolCallId` and parse the result as an object. `TOOL_CALL_START.parentMessageId` is the assistant message ID for the run. It matches the text message's `messageId` when text is present and also identifies the assistant history entry in a tool-only run. `RUN_FINISHED.outcome.pendingToolCallIds` preserves the order of the tool-call batch.
- **Request ID echo.** The `threadId` and `runId` on `RUN_STARTED` and `RUN_FINISHED` match the request. `RUN_STARTED.protocolVersion` is always `"1.0"`, including when the request omitted the version field.
- **Terminal event and success.** `RUN_FINISHED.outcome.type` is `"success"`. Its pending ID list corresponds one-to-one, in order, with the tool calls emitted in that run. An empty list means no application tools are pending. Do not treat text completion or connection closure as success before receiving a terminal event.
- **Failure responses.** Request errors before streaming return a non-200 HTTP status and JSON string fields `error` and `code`, without SSE events. Failures after the SSE stream starts end with `RUN_ERROR`, which contains string fields `message` and `code` and does not echo `threadId` or `runId`. Correlate it with the active request. The stream does not send `RUN_FINISHED` after `RUN_ERROR`.

### SSE test scenarios

- **Text completion.** Check HTTP 200, `Content-Type` and SSE framing. Verify that `RUN_STARTED` comes first and that text events arrive in start, content and end order. Check the assembled text and verify that the final event is `RUN_FINISHED` with an empty pending list. Exercise both presence and absence of host usage data.
- **Tool wait and recovery.** Cover tool-only runs and runs with both text and tools. Check the start, arguments and end events for each call, and verify that `parentMessageId` identifies the saved assistant message. If the run includes text, the parent ID also matches its `messageId`. Check the call list on `RUN_FINISHED`, then submit the full batch of results with the original thread, a new `runId` and the updated `state`. Verify that execution resumes in the next run.
- **In-stream failure.** Simulate a host failure or the host stream ending before it sends a completion status. Verify that the last event is `RUN_ERROR`, with an error description in `message` and the expected `code`, and that the stream contains no `RUN_FINISHED`.
- **Failure before streaming.** Send an invalid request and check the HTTP error status and the string fields `error` and `code` in its JSON body.
