# E2A (Everything-to-Agent) Protocol

> **Implementation**: `e2a/` (`models.py`, `adapters.py`, `constants.py`, `__init__.py`). **Version**: `E2A_PROTOCOL_VERSION` (default `1.0`). **On conflict**: treat the dataclass fields in `models.py` as the source of truth and update this document accordingly. Requests: `E2AEnvelope`; responses: `E2AResponse`.  
> **中文版**：[../zh/E2A-protocol.md](../zh/E2A-protocol.md)

---

## 0. Document layout and single source of truth

| Location | Role |
|----------|------|
| **docs/zh/E2A-protocol.md** | Same specification in Chinese |
| **docs/en/E2A-protocol.md** (this file) | Normative description, pitfalls, examples (English) |
| `e2a/models.py` | Request `E2AEnvelope`, response `E2AResponse`, nested types; `from_dict` / `to_dict` |
| `e2a/constants.py` | **`E2A_SOURCE_PROTOCOL_*`**, **`E2A_RESPONSE_KINDS`**, **`E2A_RESPONSE_STATUS_*`**, ACP method names and SessionUpdate strings (runtime: use tuples in code) |
| `e2a/adapters.py` | ACP / A2A → E2A; E2A → ACP JSON-RPC; **`E2AResponse` → ACP / A2A projections** (§8) |
| `e2a/__init__.py` | Public exports |

---

## 1. Scope and boundaries

- Payloads sent to AgentServer **after Gateway normalization** are expressed as E2A. Raw channel fields are **mapped at the Gateway edge** into normalized fields (`user_id`, `message_id`, `params`, etc.); the full channel JSON is **not** required to be the E2A primary path.
- **`channel_context`**: optional; transitional or residual keys that do not fit normalized fields; `from_dict` may migrate legacy `metadata` for compatibility.
- E2A **does not** specify the transport (WebSocket, HTTP, etc.).

`config.moa_status` always runs on the target AgentServer through E2A, including
single-user WebSocket deployments and AgentOS routing. The Gateway forwards
`params.model_selection` and the authenticated user identity without reading local
MoA configuration. A successful response contains `configured` and, when ready,
`aggregator_model_name` and `aggregator_alias`; it contains no credentials. If the
AgentServer client is absent or not ready, the Gateway returns
`SERVICE_UNAVAILABLE` instead of evaluating configuration in its own directory.

AgentServer preserves the Gateway-injected top-level `traceparent` in request metadata across Worker IPC. A truthy top-level value takes precedence over a channel-context value; when the top-level value is absent, the channel-context value is preserved (compatibility with channel-context-only writers). The Worker binds a valid W3C parent context only in the request execution task and restores the previous context on completion, failure, or cancellation. Missing or invalid input keeps the existing SDK context behavior; tracing enablement and exporter settings retain their existing precedence.

### Session model selection policy

`session.create` and `session.selection.set` accept optional `params.model_mode`:
`auto` or `manual`. An explicit policy requires a concrete `model_selection` with `type: model`.
The policy records the client's selection behavior; AgentServer does not randomly
choose a model based on it.

Creation publishes the policy and selection together. Selection updates persist
both in one atomic write. `session.get_metadata` and `session.list` expose the
saved policy; `session.selection.set` also returns the policy when supplied.
Legacy requests omitting the policy and ordinary `chat.send` selection updates
preserve an existing policy. Legacy model-group selection remains supported
when the request omits the policy. A Web or AG-UI create retry that reuses an
existing session via `create_token` leaves its saved mode and selection intact.
Use `session.selection.set` to change them. Historical sessions without a policy
allow clients to fall back to their local session policy cache. Invalid policies
return `BAD_REQUEST`.

---

## 2. Pitfall: two meanings of `method` (required reading)

The same field **`method`** means different things by origin. It is **not** two different fields; do not confuse it with `request_id` / `message_id`.

| Origin | Typical `method` values | Notes |
|--------|-------------------------|-------|
| **Gateway → AgentServer** | `chat.send`, `history.get`, `chat.interrupt`, … | In-project RPC names; **not** enumerated in `constants.ACP_CLIENT_TO_AGENT_METHODS` |
| **ACP via `envelope_from_acp_jsonrpc`** | `session/prompt`, `initialize`, … | Same as JSON-RPC `method`; full list: **`constants.ACP_CLIENT_TO_AGENT_METHODS`** |
| **Internal special** | `null` | e.g. heartbeat with no RPC-style operation name |

**Export to ACP**: `envelope_to_acp_jsonrpc_call` only uses `merge_params_to_acp_prompt` to fill `prompt` from **`params`** when `method == "session/prompt"`. If `method` is `chat.send`, you must **map explicitly** in an adapter to ACP’s `session/prompt` and `params`; otherwise the JSON-RPC is invalid for a pure ACP peer.

---

## 3. Relationship to ACP and A2A (summary)

| Aspect | ACP | A2A | E2A (internal) |
|--------|-----|-----|----------------|
| Role | JSON-RPC session | Task / Message / Card | Unified envelope; externals **adapt in** |
| `method` | JSON-RPC method | Abstract op (binding maps) | See **§2** |
| Extension | `_meta` | `metadata` | Gateway uses normalized fields; `a2a_metadata` / `acp_meta` for interop only |

---

## 4. `E2AEnvelope` field reference

### 4.1 Core and correlation

| Field | Type | Description |
|-------|------|-------------|
| `protocol_version` | string | Default `1.0` |
| `request_id` | string / null | Primary Gateway↔AgentServer id (stream chunks align on this) |
| `jsonrpc_id` | string / number / null | JSON-RPC `id` when ingested from ACP |
| `correlation_id` | string / null | Tracing; distinct from `request_id` |
| `task_id` / `context_id` | string / null | A2A alignment |
| `session_id` | string / null | Session |
| `message_id` | string / null | Platform or A2A message id; do not conflate with `request_id` |
| `is_stream` | boolean | Streamed response or not |
| `traceparent` | string / null | Gateway-injected W3C parent context; AgentServer normalizes it into request metadata. A truthy top-level value overrides a `channel_context` value; when absent, the channel value is preserved |

### 4.2 `provenance` (`E2AProvenance`)

| Field | Description |
|-------|-------------|
| `source_protocol` | `e2a` / `acp` / `a2a` (see `E2A_SOURCE_PROTOCOL_*`) |
| `converter` / `converted_at` / `details` | Converter id, time, hints (e.g. `jsonrpc_method`) |

Hand-built defaults use `source_protocol` = `e2a`. Legacy `binding` migrates to `provenance.details.migrated_from_binding`.

### 4.3 Time, identity, ingress

| Field | Description |
|-------|-------------|
| `timestamp` | **Normative**: RFC 3339 UTC string; `from_dict` may accept float/int epoch seconds |
| `identity_origin` | `system` / `user` / `agent` / `service` |
| `channel` | Ingress name; **use `channel` only**. `from_dict` may read `channel_id` |
| `user_id` / `source_agent_id` | User or upstream agent |

`timestamp` (business time) ≠ `provenance.converted_at` (E2A conversion time).

### 4.4 `method`, `params`, bridging

| Field | Description |
|-------|-------------|
| `method` | See **§2**; `from_dict` may read `req_method` |
| **`params`** | **Single business-parameter dict** (aligned with JSON-RPC `params`): options, user text, multimodal blocks, attachments **all** go here; **do not** use a top-level `payload` (see table below) |
| `ext_method` | Real name when `method == "ext"` |
| `session_update_kind` | For ACP `session/update` bridge; values match `constants.ACP_SESSION_UPDATE_KINDS` |
| `expected_output_modes` | A2A `acceptedOutputModes` |

At the Gateway-facing WebSocket ingress, AgentServer converts an explicitly supplied method to its own `ReqMethod`. Unknown or non-string methods receive a final error response with `payload.code` set to `METHOD_NOT_FOUND`. Internal requests without a method retain their existing path.

`ReqMethod` is defined locally in `jiuwenswarm.common.schema.message` and re-exported by `common.schema.agent`; JiuwenSwarm no longer re-exports or extends the E2A request enum at runtime. Existing names and string values are unchanged. New AgentServer methods are maintained here without updating the protocol dependency solely for enum members. `Message` and `AgentRequest` retain the shared model fields with the local method type. Outbound requests use `jiuwenswarm.common.e2a.request_wire` to convert enum members to strings; inbound E2A and Worker IPC decode them into the local enum. Cross-repository communication does not depend on Python enum identity.

**Common `params` keys** (extend as needed; names below cooperate with ACP bridging):

| Key | Purpose |
|-----|---------|
| `prompt` | Use as-is when already an ACP ContentBlock array (`merge_params_to_acp_prompt` does not overwrite) |
| `content_blocks` | JSON array isomorphic to ACP `Vec<ContentBlock>`; when `method==session/prompt` and no `prompt`, can map to `prompt` |
| `text` / `content` / `query` | Plain user text; if no `prompt`/`content_blocks`, first non-empty string becomes a single `text` block |
| `files` / `attachments` | Attachment lists; elements follow **`E2AFileRef`** (`uri` required) |
| `mode` | Runtime mode; values and semantics are documented in [Modes](Modes.md) |
| `work_mode` | Optional. Web composition field (`work` / `code`); together with `mode`, selects the work/code profile and whether hard Plan mode is enabled. See **Work mode (`work_mode`)** in [Modes](Modes.md) |
| Others | e.g. `page_idx`, heartbeat text—extend per Gateway RPC |

### 4.5 `auth` and extension slots

| Field | Description |
|-------|-------------|
| `auth` | `E2AAuth`: credential references, etc. |
| `channel_context` | Optional overflow / legacy `metadata`; see **§1** |
| `a2a_metadata` | **A2A interop only** (adapter arg `metadata` maps here—not Gateway `metadata`) |
| `acp_meta` | Merged into `params._meta` by `merge_params_to_acp_prompt` (§7) |

---

## 5. Nested types (summary)

- **`E2AFileRef`**: recommended attachment element (`uri` required; `name`, `mime_type`, `size`, `_meta` optional); usually in **`params.files`** or **`params.attachments`**.
- **`E2AAuth`**: `method_id`, `bearer_token`, `api_key_ref`, `credential_ref`, `extra_headers`, `_meta`

---

## 6. ACP strings in `constants.py` (bridge reference)

For ACP bridging and doc cross-check only; **at runtime** use tuples in `e2a.constants`:

- **`ACP_CLIENT_TO_AGENT_METHODS`**: client → Agent JSON-RPC method names
- **`ACP_AGENT_TO_CLIENT_METHODS`**, **`ACP_NOTIFICATION_NAMES`**: downstream / notifications
- **`ACP_SESSION_UPDATE_KINDS`**: values for `session_update_kind`
- **`E2A_RESPONSE_KINDS`**, **`E2A_RESPONSE_STATUS_*`**, **`E2A_A2A_STREAM_BRANCHES`**: response `response_kind` / `status` / `a2a.stream_event.branch` (see **§12**)

**Gateway RPC** names (`chat.send`, etc.) are project-defined and **not** in those tuples.

- When another request owns the session output at ordinary chat dispatch, AgentServer returns `SESSION_BUSY`. Streaming requests receive the error as `chat.error`.
- The Gateway voice handler serves `tts.synthesize`. AgentServer returns `METHOD_NOT_FOUND` for this method.

---

## 7. `merge_params_to_acp_prompt`

Python: `e2a.merge_params_to_acp_prompt(envelope)`.

If and only if **`method == "session/prompt"`**:

1. If `params` already has `prompt`, do not overwrite.
2. Else if `params.content_blocks` is a non-empty array, use as `prompt`.
3. Else if any of `params.text`, `params.content`, `params.query` is a non-empty string, build `{ "type": "text", "text": "..." }` as `prompt`.
4. If the envelope has `session_id` and `params` lacks `session_id`, set it.
5. Merge `envelope.acp_meta` into `params._meta`.

For any other `method`, return a shallow copy of `params`.

---

## 8. Adapters (`adapters.py`)

| Function | Role |
|----------|------|
| `envelope_from_acp_jsonrpc` | ACP JSON-RPC → E2A; `provenance.source_protocol=acp`; `method` is ACP method |
| `envelope_from_a2a_send_message` | A2A SendMessage semantics → E2A; adapter **`metadata`** → **`a2a_metadata`** (A2A-only, not Gateway `metadata`) |
| `envelope_to_acp_jsonrpc_call` | E2A → JSON-RPC call shape; does not change `provenance` |
| `e2a_response_to_acp_jsonrpc_response` | **`E2AResponse`** → one JSON-RPC **response** object (`result` or `error`); returns `None` if not applicable |
| `e2a_response_to_a2a_stream_payload` | **`E2AResponse`** (`a2a.stream_event`) → A2A **`StreamResponse`**-shaped JSON (exactly one branch); returns `None` if not applicable |

---

## 9. Serialization and compatibility keys

- `E2AEnvelope.to_dict()` / `from_dict(data)`
- **Read compatibility**: `channel_id`→`channel`, `req_method`→`method`, `metadata`→`channel_context` (only if `channel_context` empty), `binding`→`provenance` (above)
- **Optional**: if top-level legacy **`payload`** (object) exists, keys are **merged into `params`** without overwriting existing `params` keys; **new protocol must not** send top-level `payload`.

---

## 10. Mapping from `AgentRequest`

| AgentRequest | E2AEnvelope |
|--------------|-------------|
| `request_id` | `request_id` |
| `channel_id` | `channel` |
| `session_id` | `session_id` |
| `req_method` | `method` |
| `params` | `params` |
| `is_stream` | `is_stream` |
| `timestamp` (float) | `timestamp` (string, auto-normalized) |
| `metadata` | Target: map to normalized fields; compat: `from_dict`→`channel_context` |

---

## 11. Examples (JSON shapes)

### 11.1 After Gateway normalization → AgentServer (chat, streaming)

```json
{
  "protocol_version": "1.0",
  "request_id": "req_abc_01",
  "session_id": "sess_xyz",
  "channel": "web",
  "method": "chat.send",
  "is_stream": true,
  "timestamp": "2026-03-28T12:00:00+00:00",
  "identity_origin": "user",
  "user_id": "u_001",
  "params": {
    "content": "Hello",
    "query": "Hello",
    "mode": "agent",
    "work_mode": "work"
  },
  "provenance": {
    "source_protocol": "e2a"
  }
}
```

When using the E2A protocol, send both `mode` and `work_mode`.

`channel_context` may be omitted (or `{}` when serialized empty).

### 11.2 Legacy `AgentRequest` shape (readable by `from_dict`)

```json
{
  "request_id": "req_legacy_1",
  "channel_id": "feishu",
  "session_id": "sess_feishu_1",
  "req_method": "chat.send",
  "is_stream": true,
  "timestamp": 1774524781.15,
  "params": {
    "content": "List desktop files",
    "query": "List desktop files",
    "mode": "agent",
    "work_mode": "work"
  },
  "metadata": {
    "feishu_open_id": "ou_xxx",
    "message_id": "om_xxx"
  }
}
```

After parse: `channel`=`feishu`, `method`=`chat.send`, `timestamp` normalized to RFC 3339; if not mapped elsewhere, `metadata` lands in `channel_context` (migration). **Target state**: Gateway should map `feishu_open_id` into `user_id` / `message_id`, etc., and minimize `channel_context`.

### 11.3 ACP ingress (illustrative; built by `envelope_from_acp_jsonrpc`)

- `method` = `"session/prompt"`
- `jsonrpc_id` = `42`
- `params` = `{ "session_id": "s1", "prompt": [...] }`
- `provenance.source_protocol` = `"acp"`, `details` includes `jsonrpc_method`, etc.

### 11.4 Exported ACP JSON-RPC (`envelope_to_acp_jsonrpc_call` shape)

```json
{
  "jsonrpc": "2.0",
  "id": 42,
  "method": "session/prompt",
  "params": {
    "session_id": "s1",
    "prompt": [{"type": "text", "text": "hi"}]
  }
}
```

`merge_params_to_acp_prompt` only fills `prompt` from `content_blocks` or `text`/`content`/`query` when envelope `method == "session/prompt"` and `params` has no `prompt` yet.

### 11.5 `session/prompt` + multimodal (all in `params`)

```json
{
  "method": "session/prompt",
  "session_id": "s1",
  "jsonrpc_id": 1,
  "params": {
    "content_blocks": [
      {"type": "text", "text": "Describe this image"},
      {"type": "image", "mime_type": "image/png", "data": "<base64 omitted>"}
    ]
  }
}
```

After `merge_params_to_acp_prompt`, `params` gains a `prompt` equivalent to `content_blocks` if there was no `prompt` before.

### 11.6 `session/prompt` + per-request `workspace_dir`

External clients (IDE plugins, headless evaluators, MCP drivers) can
scope one prompt's filesystem root to a per-invocation directory by
passing `workspace_dir` in `params`. The AgentServer resolves the path,
creates it on demand (`mkdir -p`), and threads the absolute path through
to `init_cwd(cwd=workspace_dir, workspace=workspace_dir)` so openjiuwen's
per-task `CwdState` ContextVar is reseeded for the duration of the
prompt. Both layers get the override:

- **`get_cwd()`** returns the scratch dir, so tools resolving relative
  paths land there.
- **`get_workspace()`** also returns the scratch dir, so
  `fs_operation`'s sandbox enforcement (which gates absolute-path writes
  by workspace membership) accepts writes anywhere under it.

Memory files, `.workspace`, and other artifact-root consumers therefore
land under the scratch dir for that request — useful for hermetic
evaluators that want one fresh slate per task. Long-lived agents whose
memory must persist should *not* pass `workspace_dir`; they fall back to
the agent's instance-level workspace as before.

Precedence and behavior:

- **Precedence:** when `workspace_dir` is set and `mkdir` succeeds, it
  wins over `params.cwd`. When `workspace_dir` is set but `mkdir` fails
  (e.g. permission denied), the request degrades to `params.cwd` (if
  any), then to the agent's global default; a warning is logged.
- **Path form:** absolute paths are recommended. Relative paths are
  resolved against the AgentServer process cwd, not the client's.

For the server evaluation mode `normal`, its first business request uses the
same normalized project/workspace inputs for runtime binding, permission
and tool assembly, and request validation. A client that omitted the
project directory during `session.create` may supply `workspace_dir` in
its first `chat.send`; an empty default-project identity must not bind
that turn to an unrelated scratch directory. Bare `cwd` does not establish
a project root. Once the session runs, its root stays fixed; changing it
requires a new session.

```json
{
  "method": "session/prompt",
  "session_id": "s1",
  "jsonrpc_id": 1,
  "params": {
    "content": "Create the project under datautils-project/",
    "workspace_dir": "/tmp/eval-task-42"
  }
}
```

`jiuwenswarm-tui` (the ACP stdio bridge) exposes this as
`--workspace-dir <path>`.

---

## 12. E2A response protocol (`E2AResponse`)

Every outbound record from Agent → Gateway → client (including each streaming frame) is expressed as **`E2AResponse`**, symmetric with **`E2AEnvelope`** (`snake_case`, RFC 3339 `timestamp`, reuse **`E2AProvenance`**).

### 12.1 Three layers

| Layer | Name | Role |
|-------|------|------|
| **L1** | Response envelope | Correlation ids, ordering, stream end, status, provenance |
| **L2** | Discriminated payload | **`response_kind`** + **`body`** (shape constrained by kind) |
| **L3** | `projections` (optional) | Under `acp` / `a2a`, pre-built wire JSON for interop—**auxiliary only**; consumers **must not** treat L3 as the sole source of truth |

### 12.2 `is_final` and `status`

- **`is_final`**: `true` means **no further** `E2AResponse` records for the same **`request_id`**. This is **not** “success”; a failed final frame may still have `is_final: true`.
- **`status`**: one of **`constants.E2A_RESPONSE_STATUS_*`** (`succeeded` / `failed` / `in_progress`). When **`status == failed`**, **`response_kind`** should be **`e2a.error`** (see **§12.6** if `acp.jsonrpc_error` is also used).

### 12.3 Invariants

- For one **`request_id`**, **`sequence`** starts at **0** and strictly increases (0, 1, 2, …).
- Normal completion: **exactly one** record has **`is_final: true`**.
- Abnormal cases (disconnect, crash): an `is_final` frame may be missing; use timeouts and connection state—this spec does not require a synthetic final frame.

### 12.4 L1: envelope fields

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `protocol_version` | string | yes | Same as request; default `1.0` |
| `response_id` | string | yes | Unique id for this record (UUID recommended) |
| `request_id` | string | yes | Echo request; stream chunk alignment |
| `sequence` | integer | yes | Per-`request_id`, starting at 0 |
| `is_final` | boolean | yes | `true` on the last frame |
| `status` | string | yes | `succeeded` / `failed` / `in_progress` |
| `response_kind` | string | yes | See **§12.5**; runtime: **`constants.E2A_RESPONSE_KINDS`** |
| `timestamp` | string | yes | RFC 3339 UTC; when this record was produced |
| `provenance` | object | yes | **`E2AProvenance`** (same shape as requests) |
| `body` | object | yes | L2 payload |
| `jsonrpc_id` | string / number / null | no | Echo ACP JSON-RPC `id` |
| `correlation_id` | string | no | Tracing |
| `task_id` / `context_id` / `session_id` / `message_id` | string | no | Same meaning as on the request envelope |
| `is_stream` | boolean | no | Whether the originating request was streaming |
| `identity_origin` | string | no | Often **`agent`** for agent-originated responses |
| `channel` / `user_id` / `source_agent_id` | same as request | no | Echo |
| `method` | string / null | no | Echo request `method` (including heartbeat `null`) |
| `metadata` | object | no | **Channel/business** key-value map; aligns with legacy **`AgentResponse.metadata`**; on **protocol conversion failure**, may hold fallback data. **AgentServer→Gateway WebSocket** uses **`constants.E2A_WIRE_LEGACY_AGENT_RESPONSE_KEY`** / **`E2A_WIRE_LEGACY_AGENT_CHUNK_KEY`** for full legacy JSON blobs; use channel-prefixed keys for app metadata |
| `projections` | object | no | L3: optional `acp`, `a2a` keys |
| `channel_context` / `a2a_metadata` / `acp_meta` | object | no | Same spillover slots as request; **distinct from `metadata`**—`a2a_metadata` / `acp_meta` are ACP/A2A interop only; `metadata` is general business and fallback |

### 12.5 L2: `response_kind` and `body`

Runtime list: **`constants.E2A_RESPONSE_KINDS`**; **`body`** is a **dict**. Normative summary:

| `response_kind` | `body` highlights |
|-----------------|-------------------|
| `e2a.complete` | **`result`**: business outcome (mirror the “single `params` dict” philosophy for requests) |
| `e2a.chunk` | **`delta_kind`**: `text` / `reasoning` / `tool` / `custom`; **`delta`**: string or structured object; optional **`mime_type`** |
| `e2a.error` | **`code`**, **`message`**, **`details`**; optional **`external`**: `{ "protocol": "acp"|"a2a", "type": string, "payload": object }` |
| `acp.session_update` | ACP `session/update` notification payload; **`sessionUpdate`** aligns with **`ACP_SESSION_UPDATE_KINDS`** |
| `acp.prompt_result` | JSON-RPC **`result`** for `session/prompt` (e.g. `stop_reason`, optional `usage`, `_meta`) |
| `acp.jsonrpc_error` | JSON-RPC **`error`** semantics: `code`, `message`, optional `data` (prefer **`e2a.error`** as the canonical failure kind; use this for ACP-edge projection if needed) |
| `a2a.task` | A2A **`Task`** JSON (**snake_case** keys aligned with `spec/a2a.proto`) |
| `a2a.message` | A2A **`Message`** JSON (same) |
| `a2a.stream_event` | **`branch`**: `task` / `message` / `status_update` / `artifact_update` (**`E2A_A2A_STREAM_BRANCHES`**); **`payload`**: branch object |
| `ext` | **`ext_method`** + **`params`** (symmetric to request `ext`) |

**Recommendation**: internally prefer **`e2a.complete`** / **`e2a.chunk`** / **`e2a.error`**; build **`acp.*`** / **`a2a.*`** or **`projections`** at the edge.

### 12.6 Mapping to ACP / A2A (summary)

- **ACP**: JSON-RPC response from **`jsonrpc_id`** + **`acp.prompt_result`** (`result`) or **`e2a.error`** / **`acp.jsonrpc_error`** (`error`); **`acp.session_update`** maps to **`session/update`** **`params`**. See **`e2a_response_to_acp_jsonrpc_response`** (§8).
- **A2A**: **`a2a.stream_event`** matches **`StreamResponse`** branches; **`e2a_response_to_a2a_stream_payload`** emits one event. **`a2a.task`** / **`a2a.message`** match SendMessage outcomes.

### 12.7 Logging (e.g. `E:\logs`)

- One line per **`E2AResponse`** JSON; sort/replay by **`sequence`**.
- Minimum keys: **`request_id`**, **`response_id`**, **`sequence`**, **`is_final`**, **`response_kind`**, **`timestamp`**.
- Do not log secrets (`bearer_token`, sensitive model output). Large **`body`** may later use **`body_ref`** (not defined in this version).

### 12.8 Example: two chunks + final

```json
{"protocol_version":"1.0","response_id":"r1","request_id":"req_1","sequence":0,"is_final":false,"status":"in_progress","response_kind":"e2a.chunk","timestamp":"2026-03-29T12:00:00+00:00","provenance":{"source_protocol":"e2a"},"body":{"delta_kind":"text","delta":"Hello"}}
```

```json
{"protocol_version":"1.0","response_id":"r2","request_id":"req_1","sequence":1,"is_final":false,"status":"in_progress","response_kind":"e2a.chunk","timestamp":"2026-03-29T12:00:01+00:00","provenance":{"source_protocol":"e2a"},"body":{"delta_kind":"text","delta":" world"}}
```

```json
{"protocol_version":"1.0","response_id":"r3","request_id":"req_1","sequence":2,"is_final":true,"status":"succeeded","response_kind":"e2a.complete","timestamp":"2026-03-29T12:00:02+00:00","provenance":{"source_protocol":"e2a"},"body":{"result":{"content":"Hello world"}}}
```

Cross-reference: request log normalization in **`E2A-AgentRequest-log-migration.md`**; response logging can adopt the same single-line JSON convention later.

### 12.9 Streaming `chat.error` carries `error_type`

When the inner agent loop raises, the streaming aggregator emits a
`chat.error` event whose payload carries the originating exception class.
Consumers can group failures structurally instead of regexing the message
string.

```json
{"event_type":"chat.error","error":"rate limited (429)","error_type":"RateLimitError"}
```

The same `error_type` field appears at the top level of the persisted
`history.json` record. Cancellation (`asyncio.CancelledError`) propagates
as cancellation rather than being classified as a `chat.error`.

---

### Team pause rejected by the round check

When the active Team round is outside the pause snapshot, AgentServer returns `e2a.error` with `status` set to `failed`. The `body.details` field retains the `chat.interrupt_result` fields, including `outcome: round_fence_refused`, `success: false`, and `work_stopped: false`. Runtime and Gateway keep the existing output streams open.

## 13. Security notes

- Prefer `credential_ref` / `api_key_ref` and ticket exchange at the Gateway; do not log full `bearer_token`.
- Use TLS and least privilege across trust boundaries.

---

*Maintained in sync with `e2a/models.py` (`E2AEnvelope`, `E2AResponse`).*

## Changelog

- v0.2.4b3: Merged `agent.fast` and `agent.plan` into unified `agent` mode; added `work_mode`. In Web mode, `agent.plan` + `work_mode` enables hard Plan mode.

## Management Hub equipment catalog

This catalog contains only Hub `agent_template` and `agent_group` packages for
administrator allowlist configuration. It excludes plugin, MCP and local installed
packages, and does not apply user allowlist filtering. The existing package catalog/lifecycle
family (including `agent_groups.*`, `agent_templates.*` and plugin package queries) retains
its user-facing discovery, local-state and permission semantics. The boundary is management
authorization candidates versus user-facing discovery/lifecycle, not mutually exclusive asset types.

The enterprise management endpoint `GET /api/v1/package-allowlists/catalog` sends the
sessionless E2A method `hub.expert_packages.catalog` to Server. Its Server HTTP endpoint is
`GET /api/v1/hub/expert-packages/catalog`. Parameters are empty; neither a user nor a session
is required. The request bypasses Runtime session allocation and Agent execution
initialization. Server retains Hub lookup, pagination, caching and deduplication.
Gateway retains management authentication and fixed hidden-package filtering and
no longer imports the Server catalog implementation.

The enterprise runtime client targets `GATEWAY_RUNTIME_DEFAULT_HTTP_BASE`, falling
back to the existing `AGENT_SERVER_HOST` (default `127.0.0.1`) and `AGENT_HTTP_PORT`
(default `8766`) settings. Separate-host deployments must configure a reachable
Server HTTP address. Server's `TEAM_SKILLS_HUB_BASE_URL` selects the Hub. WebSocket
clients use their existing connection.

The management response remains `{code: 200, message: "success", data: {items: [...],
error: ""}}`. An unavailable Server, transport failure or Hub lookup failure produces
empty `items` and an error message, without a local Gateway fallback. Existing Server
cold-cache and background-refresh semantics remain in place. The pinned
`openjiuwen-protocol` package defines `hub.expert_packages.catalog`; no application-side
enum registration is required.

## History payload references and chunk retrieval

Large tool results retain a short preview and may include `payload_refs`. Each reference contains `sha256`, `bytes`, `media_type`, and a host path. Clients retrieve content by session and digest. Previously stored prompt references remain readable through the same interface.

When `tool_call` dispatches a target that reports an explicit failure in its result object, the tool result event carries `success: false`, `status: "error"`, and `is_error: true`. Clients display the call as failed even if dispatch succeeded.

Calls rejected by the progressive tool rail are failures, not completed executions. For compatibility with
older core versions and memory adapters, a result object containing only a nonempty string `error` also
indicates failure. Explicit outcomes take precedence; an ordinary `error` field beside business data does
not determine the outcome. Web applies the same fallback to old structured results without an outcome,
both during live updates and history replay.

`text/plain` identifies an original string; `application/json` identifies the complete structured value. `raw_output_truncated=true` means the inline preview was reduced; a corresponding `payload_refs` entry provides the complete artifact. If artifact storage fails, tool events still carry bounded previews without unavailable references, and the failure is logged. Existing small results and inline history keep their semantics.

Use a unary `history.get` request with these `params`:

```json
{"session_id":"web_example","artifact_sha256":"<64 lowercase SHA-256 hex characters>","offset":0,"max_bytes":65536}
```

The response payload contains `content`, `offset`, `next_offset`, `eof`, `bytes`, and `sha256`. The session is taken from `params.session_id`, falling back to the request envelope's `session_id`. Offsets are UTF-8 byte positions and must align with character boundaries; each read is limited to 64 KiB. Continue from the returned `next_offset` until `eof=true`. Digests are resolved within the selected session; arbitrary file paths are not accepted. Invalid digests, ranges, encoding boundaries, or missing artifacts produce `HISTORY_ARTIFACT_FAILED`.

Omitting `artifact_sha256` preserves existing history paging/streaming behavior. The E2A envelope and protocol version are unchanged.

Legacy `page_idx` paging scans history in blocks and retains only the requested page, preserving newest-first order and exact `total_pages`. Old JSON arrays are also streamed. Each scan is limited to 8 GiB / 120 seconds, and the retained page to 16 MiB; giant diagnostic fields are not loaded in full. Budget or allocation failures return an explicit `HISTORY_RESTORE_LIMIT`; replacement or truncation returns `HISTORY_RESTORE_CHANGED`, rather than a successful empty history.

Legacy context recovery retains its scan budget. Time spent waiting for model compression between recovery batches does not consume scanning time; actual disk reads and parsing remain time-limited.

Legacy page reads preserve `event_payload`, `usage`, and `session_usage` for tool replay and usage summaries. These fields remain subject to semantic-field and page budgets; context recovery keeps its separate diagnostic projection.

Each page uses a committed byte-length boundary. Concurrent appends become visible to later page requests; file replacement or truncation returns a history-change error. Page scans allow history writes to continue, and both unary and streamed history queries keep the Front event loop responsive.

When the SDK emits usage first, the adapter retains at most one usage event until call-end. Missing call-end events drain at the next call, answer, or stream completion.

When an output consumer is cancelled or closed, pending usage is saved to the session audit. Normally delivered usage follows the existing history writer.

Externalized tool results retain known rich-display fields (`skill_tree`, `beam_search`, `planned_graph`, `graph_status`, and `graph_build`) within the existing 1 MiB raw-output budget; MCP Apps keep their existing projection. Complete originals remain in `payload_refs`. Live delivery and history replay preserve these references in the current product session, including forked sessions.

For a successful `symphony_compose_graph` call with completed Beam progress, the tool result includes the final `raw_output.beam_search` snapshot alongside `planned_graph`. Web can restore the Beam card from the saved result even when it missed the live `chat.tool_update` events.

For Gateway routes that forward history cursors, clients may request `history.get` with `cursor: "history-artifact:v1:<sha256>:<offset>"` and `limit: 1`. The response contains one `history.artifact` record with the same chunk fields as unary artifact retrieval, followed by the normal history done frame. Each cursor request reads at most 8 KiB on a UTF-8 boundary. Invalid or missing artifacts return `HISTORY_ARTIFACT_FAILED`; no arbitrary file path is accepted. Ordinary history subscribers ignore these artifact cursors. The unary `artifact_sha256` interface remains available.

Web loads originals only on request, retains one window of at most 64 KiB locally, and offers previous/next parts. Closing the view or changing its session/reference aborts pending reads and releases the displayed original; full originals are not copied into the chat store.

## Model call status and incremental history

`chat.llm_call_start` and `chat.llm_call_end` record the model call lifecycle with
member and role attribution. Start events are durable even with empty content.
Each call start assigns `llm_start_ts` to associate its start and usage events.

A Team leader reply uses a `team-leader-segment-` ID to match live output to
history. Web `chat.delta` carries this ID as `output_phase_id`, and `chat.final`
carries it as `segment_id`. When the previous reply has only streamed text, the
next `chat.llm_call_start` carries its `segment_id`. The server saves the previous
reply before recording the call start, and the Team round continues. In
`history.get`, `chat.final` records retain the segment identity as
`team_output_segment_id` so clients can match them to live replies.

Session history appends new messages and events. Main-agent and sub-agent call
events omit the input prompt and its artifact reference. User messages, tool calls,
tool results and replies are persisted through their respective events. Clients must
accept an absent `prompt` and degrade the full-input details view accordingly.

`chat.usage_metadata` continues to report input, output and cache tokens, costs and
latencies. Context occupancy uses `context.usage`, and cumulative usage uses the
existing session usage snapshot. Readers continue to accept older records with
`prompt` fields.

## Automatic recovery of session snapshots and model lists

`session.get_metadata` queries runtime snapshots over the shared Worker IPC connection. If the send wait times out or connection retirement cancels the send, the metadata request still returns `runtime.recovery_pending=true`, with `recovery_reason` set to `snapshot_transport_timeout` or `snapshot_transport_cancelled`, respectively. Such responses preserve the persisted `is_processing` and `status` metadata; an unavailable snapshot does not imply an idle session. An observer timeout does not cancel the shared pipe write. Connection retirement remains responsible for cancelling and cleaning up the send task.

A new chat sent while a replacement Worker is starting waits for its IPC handshake. If this wait expires, the request returns `RUNTIME_WARMING` before dispatch. A cold session can return `HISTORY_RESTORE_BUSY` when recovery capacity is exhausted or its queue deadline expires. Clients may retry after either error. A `HISTORY_RESTORE_LIMIT` during history migration indicates that a recovery budget was exceeded. Repeating the same request against unchanged history can reach the same limit.

If history recovery rejects a Team chat before dispatch and no other Team work is active, the client receives `chat.processing_status` with `is_processing=false` and `is_complete=true` before the request error. The error carries the recovery code. If other Team work is active, the request returns the same error and the session keeps its processing state.

While connected and active, the model settings page automatically retries `models.list` after `WORKER_CLOSED`, `WORKER_UNSTABLE`, `RUNTIME_WARMING`, `RUNTIME_FAILED`, or `SERVICE_UNAVAILABLE`: after 1, 2, and 4 seconds, then every 10 seconds. `RUNTIME_FAILED` may also represent a backend waiting for automatic recovery, so this code alone does not stop observation. Success refreshes the list, clears the temporary error, and enables the add button. Disconnecting or leaving the page clears the retry timer. This recovery flow requires no manual reload control.
