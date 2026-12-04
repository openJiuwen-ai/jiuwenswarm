# AG-UI integration guide

[中文](../zh/AG-UI.md)

## 1. Connection model

Applications send requests to Gateway's `POST /api/ag-ui/run` and receive text and tool calls over SSE. Gateway translates AG-UI into [E2A](E2A-protocol.md) for JiuwenSwarm; applications do not manage AgentServer sessions directly.

Gateway associates a host session with the authenticated identity and `threadId`. Keep the thread ID for subsequent requests and use a new `runId` for each run.

```mermaid
sequenceDiagram
    participant A as App
    participant G as Gateway
    participant H as JiuwenSwarm
    A->>G: POST history + one user message
    G->>G: Check Origin, identity, history and run ID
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

## 2. Enable the endpoint

Deploy an agent-gateway version containing the AG-UI route and a JiuwenSwarm version supporting client tools and `execution.status`.

For browser access, set both variables in the Gateway process and restart Gateway. This example uses the page address of the local rock-paper-scissors demo.

```bash
export AG_UI_ENABLED=1
export AG_UI_ALLOWED_ORIGINS=http://127.0.0.1:19801
```

The endpoint is disabled by default. Gateway validates the browser Origin by matching the scheme, host and port exactly. Use a comma-separated list in `AG_UI_ALLOWED_ORIGINS` for multiple page origins.

The host selects the model for new AG-UI sessions based on its configuration. Sessions use a fixed, general-purpose host prompt. Applications supply tasks and data through `messages`, `tools`, `state` and `context` on each run. AgentServer rejects `session.create` requests with nonempty `role_instructions` under the default execution profile.

The endpoint reuses WebChannel authentication. Application state cannot override server-controlled identity or permissions.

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

Read the HTTP 200 response as `text/event-stream`. Each frame contains `data: <JSON>` followed by a blank line. Dispatch on the JSON string field `type`.

| Event type | JSON fields besides `type` | Client assertion |
| --- | --- | --- |
| `RUN_STARTED` | `threadId`, `runId`, `protocolVersion` | First frame. IDs match the request and version is `1.0`. |
| `TEXT_MESSAGE_START` | `messageId`, `role` | Opens an assistant text message. |
| `TEXT_MESSAGE_CONTENT` | `messageId`, `delta` | Append each text delta in arrival order for this message. |
| `TEXT_MESSAGE_END` | `messageId` | Closes this text message. Tool calls may follow. |
| `TOOL_CALL_START` | `toolCallId`, `toolCallName`, `parentMessageId` | Save the call ID, declared name and parent assistant ID. The parent identifies the history entry even in a tool-only run. |
| `TOOL_CALL_ARGS` | `toolCallId`, `delta` | Collect the argument string for this call and parse it as a JSON object. |
| `TOOL_CALL_END` | `toolCallId` | Closes the arguments for one call. Continue collecting the batch. |
| `RUN_FINISHED` | `threadId`, `runId`, `outcome`, `usage` | Success terminal. An empty pending list permits a new user turn. Otherwise execute and return the entire batch in the next run. |
| `RUN_ERROR` | `message`, `code` | Failure terminal. Record the code and the two IDs from the request for diagnosis. |

| Response property | Wire type | Meaning |
| --- | --- | --- |
| IDs, names, `role`, `protocolVersion`, `delta` | String | IDs correlate frames. `delta` carries text or serialized arguments according to event type. |
| `outcome.type`, `outcome.pendingToolCallIds` | String, string array | Gateway sends `"success"` and the ordered list of outstanding call IDs. Compare it with the calls collected before executing them. |
| `usage` | Optional object array | Host-supplied counts may include integer `inputTokens`, `outputTokens`, `totalTokens` and `cachedInputTokens`. |
| `message`, `code` | Strings on `RUN_ERROR` | Human-readable reason and machine-readable code. Before streaming, Gateway returns an HTTP error with JSON strings `error` and `code`. |

## 6. Current scope

The implementation supports AG-UI 1.0 text conversations and application tool execution in ordinary Work root sessions. Host tools, MCP, skills and synchronous child agents remain available according to host configuration.

Code, Team, Plan, Goal, background dispatch, host approval interfaces and AG-UI `resume` input are not exposed. Questions use ordinary text. Tools requiring new human authorization return a rejection result; existing permission rules still apply.
