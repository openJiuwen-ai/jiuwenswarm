# E2A（Everything-to-Agent）协议说明

> **实现**：`e2a/`（`models.py`、`adapters.py`、`constants.py`、`__init__.py`）。**版本**：`E2A_PROTOCOL_VERSION`（默认 `1.0`）。**冲突时**：以 `models.py` 中 dataclass 字段为最终实现源，并回头修正本文。请求：`E2AEnvelope`；响应：`E2AResponse`。  
> **English**：[../en/E2A-protocol.md](../en/E2A-protocol.md)

---

## 0. 文档位置与单一真源

| 位置 | 角色 |
|------|------|
| **docs/zh/E2A-protocol.md**（本文，中文） | 规范说明、易混点、示例 |
| **docs/en/E2A-protocol.md** | 同上，英文版 |
| `e2a/models.py` | 请求 `E2AEnvelope`、响应 `E2AResponse` 与子结构；`from_dict` / `to_dict` |
| `e2a/constants.py` | **`E2A_SOURCE_PROTOCOL_*`**、**`E2A_RESPONSE_KINDS`**、**`E2A_RESPONSE_STATUS_*`**、ACP 方法名与 SessionUpdate 字符串（运行时以元组为准） |
| `e2a/adapters.py` | ACP / A2A → E2A；E2A → ACP JSON-RPC；**`E2AResponse` → ACP / A2A 投影**（见 §8） |
| `e2a/__init__.py` | 对外导出 |

---

## 1. 定位与边界

- **经 Gateway 规范化之后**发往 AgentServer 的载荷，用 E2A 表达；通道原始字段在 **Gateway 入口映射**到规范化字段（`user_id`、`message_id`、`params` 等），**不要求**把整包 channel JSON 当作 E2A 主路径。
- **`channel_context`**：可选；仅过渡或无法落入规范化字段的残余键；`from_dict` 可将旧 `metadata` 迁入以兼容历史。
- E2A **不规定**传输层（WebSocket、HTTP 等）。

`config.moa_status` 始终经 E2A 在目标 AgentServer 执行，包括单用户 WebSocket
部署和 AgentOS 路由。Gateway 转发 `params.model_selection` 和已认证用户身份，
不读取本地 MoA 配置。成功响应包含 `configured`，配置就绪时还包含
`aggregator_model_name` 和 `aggregator_alias`，不包含凭据。AgentServer 客户端
缺失或尚未就绪时，Gateway 返回 `SERVICE_UNAVAILABLE`，不在自身目录中回退执行配置检查。

AgentServer 将 Gateway 注入的顶层 `traceparent` 映射到请求 metadata，经 Worker IPC 透传；顶层真值优先于 channel_context 中的同名值，顶层缺失时保留 channel_context 中的同名值（兼容只写 channel_context 的入口）。Worker 仅在请求执行任务内绑定有效的 W3C 父上下文，并在正常结束、异常和取消时恢复原上下文。缺失或无效输入保留 SDK 原有上下文行为；采集开关与 exporter 配置沿用原有优先级。

### 会话选模模式

`session.create` 和 `session.selection.set` 接受可选的 `params.model_mode`，
取值为 `auto` 或 `manual`；显式提供模式时，必须同时提供具体的
`model_selection`（`type: model`）。模式只是客户端选模策略的记录，AgentServer 不据此随机选模。

创建时一次写入模式和模型；选择更新时在同一原子写入中保存二者。
`session.get_metadata`、`session.list` 返回已保存的模式，
`session.selection.set` 在请求携带模式时也返回该模式。省略模式的旧请求和普通
`chat.send` 只更新模型选择，保留已有模式。未传模式的旧请求仍可选择模型组。
Web 或 AG-UI 使用 `create_token` 重试并复用已有会话时，沿用已保存的模式和模型。
需要变更时使用 `session.selection.set`。历史会话缺少模式时，客户端可使用本地会话模式缓存。
非法模式返回 `BAD_REQUEST`。

---

## 2. 易混点：`method` 的两种含义（必读）

同一字段 **`method`** 在不同来源下含义不同，**不是**两套字段，也**不要**与 `request_id` / `message_id` 混用。

| 来源 | `method` 典型取值 | 说明 |
|------|-------------------|------|
| **网关 → AgentServer** | `chat.send`、`history.get`、`chat.interrupt`、… | 项目内 RPC 名；**不在** `constants.ACP_CLIENT_TO_AGENT_METHODS` 中枚举 |
| **ACP 经 `envelope_from_acp_jsonrpc` 转入** | `session/prompt`、`initialize`、… | 与 JSON-RPC `method` 一致；完整列表以 **`constants.ACP_CLIENT_TO_AGENT_METHODS`** 为准 |
| **内部特殊** | `null` | 例如心跳等无 RPC 枚举的场景 |

**出口转 ACP**：`envelope_to_acp_jsonrpc_call` 仅在 `method == "session/prompt"` 时经 `merge_params_to_acp_prompt` 从 **`params`** 补全 `prompt`；若当前 `method` 为 `chat.send`，需**另行**在业务适配层映射为 ACP 的 `session/prompt` 与 `params`，否则生成的 JSON-RPC 对纯 ACP 端无效。

---

## 3. 与 ACP、A2A 的关系（摘要）

| 维度 | ACP | A2A | E2A（对内） |
|------|-----|-----|-------------|
| 角色 | JSON-RPC 会话 | Task / Message / Card | 统一信封；外部经适配器**转入** |
| `method` | JSON-RPC method | 抽象操作（绑定层映射） | 见 **§2** |
| 扩展 | `_meta` | `metadata` | 网关用规范化字段；`a2a_metadata` / `acp_meta` 仅互操作 |

---

## 4. `E2AEnvelope` 字段表

### 4.1 基础与关联

| 字段 | 类型 | 说明 |
|------|------|------|
| `protocol_version` | string | 默认 `1.0` |
| `request_id` | string / null | 网关↔AgentServer 主 id（流式 chunk 对齐） |
| `jsonrpc_id` | string / number / null | ACP 转入时的 JSON-RPC `id` |
| `correlation_id` | string / null | 追踪链，与 `request_id` 分工不同 |
| `task_id` / `context_id` | string / null | A2A 对齐 |
| `session_id` | string / null | 会话 |
| `message_id` | string / null | 平台或 A2A 消息 id；语义勿与 `request_id` 混 |
| `is_stream` | boolean | 是否流式响应 |
| `traceparent` | string / null | Gateway 注入的 W3C 父上下文；AgentServer 将其归一进请求 metadata，顶层真值优先于 `channel_context` 同名值，顶层缺失时保留 channel 值 |

### 4.2 `provenance`（`E2AProvenance`）

| 字段 | 说明 |
|------|------|
| `source_protocol` | `e2a` / `acp` / `a2a`（常量见 `E2A_SOURCE_PROTOCOL_*`） |
| `converter` / `converted_at` / `details` | 转换组件、时间、线索（如 `jsonrpc_method`） |

手工构造且未改默认时 `source_protocol` 为 `e2a`。旧字段 `binding` 会迁入 `provenance.details.migrated_from_binding`（兼容）。

### 4.3 时间、身份、入口

| 字段 | 说明 |
|------|------|
| `timestamp` | **规范**：RFC 3339 UTC 字符串；`from_dict` 可接受 float/int 纪元秒并规范化 |
| `identity_origin` | `system` / `user` / `agent` / `service` |
| `channel` | 入口名；**只写 `channel`**。`from_dict` 可读 `channel_id` |
| `user_id` / `source_agent_id` | 用户或上游 Agent |

`timestamp`（业务时刻）≠ `provenance.converted_at`（转入 E2A 时刻）。

### 4.4 `method`、`params`、桥接

| 字段 | 说明 |
|------|------|
| `method` | 见 **§2**；`from_dict` 可读 `req_method` |
| **`params`** | **唯一业务参数字典**（与 JSON-RPC `params` 对齐）：RPC 选项、用户正文、多模态块、附件等**全部**放在此对象内，**不再**使用顶层 `payload`（见下表约定） |
| `ext_method` | `method == "ext"` 时的真实名 |
| `session_update_kind` | 桥接 ACP `session/update` 时，与 `constants.ACP_SESSION_UPDATE_KINDS` 一致 |
| `expected_output_modes` | A2A `acceptedOutputModes` |

AgentServer 的 Gateway WebSocket 入口将显式传入的方法名转换为本服务的 `ReqMethod`；未知或非字符串方法返回终态错误响应，`payload.code` 为 `METHOD_NOT_FOUND`。未传方法的内部请求保持原有处理路径。

`ReqMethod` 由 `jiuwenswarm.common.schema.message` 本地定义，`common.schema.agent` 复用该枚举，不再重导出或运行时扩展 `e2a` 的请求枚举。现有方法名及字符串值保持不变；新增 AgentServer 方法在本仓维护，无需仅为枚举成员更新协议依赖。`Message` 和 `AgentRequest` 保留共享模型字段，使用本地请求方法类型。出站请求通过 `jiuwenswarm.common.e2a.request_wire` 将枚举转为字符串，入站 E2A 与 Worker IPC 再解析为本地枚举；跨仓通信不依赖 Python 枚举对象身份。

**`params` 常用键约定**（可按业务扩展，以下为与 ACP 桥接协作的推荐名）：

| 键 | 用途 |
|----|------|
| `prompt` | 已是 ACP ContentBlock 数组时直接使用（`merge_params_to_acp_prompt` 不覆盖） |
| `content_blocks` | 与 ACP `Vec<ContentBlock>` 同构的 JSON 数组；在 `method==session/prompt` 且无 `prompt` 时可映射为 `prompt` |
| `text` / `content` / `query` | 纯文本用户输入；无 `prompt`/`content_blocks` 时取第一个非空字符串生成单条 `text` block |
| `files` / `attachments` | 附件列表，元素形状见 **`E2AFileRef`**（`uri` 必填） |
| `mode` | 运行模式，取值与语义见 [模式系统](模式系统.md) |
| `work_mode` | 可选。Web 组合字段，取值 `work` / `code`；与 `mode` 一起决定 work/code profile，以及是否开启硬规划模式。详见 [模式系统](模式系统.md) 中「工作模式（work_mode）」 |
| 其他 | 如 `page_idx`、心跳文案等，随网关 RPC 自由扩展 |

### 4.5 `auth`、扩展槽

| 字段 | 说明 |
|------|------|
| `auth` | `E2AAuth`：凭据引用等 |
| `channel_context` | 可选溢出 / 旧 `metadata` 兼容，见 **§1** |
| `a2a_metadata` | **仅** A2A 互操作（与适配器参数名 `metadata` 对应） |
| `acp_meta` | 在 `merge_params_to_acp_prompt` 中合并入 `params._meta`（见 §7） |

---

## 5. 子结构（摘要）

- **`E2AFileRef`**：附件元素推荐形状（`uri` 必填；`name`、`mime_type`、`size`、`_meta` 可选）；通常出现在 **`params.files`** 或 **`params.attachments`** 数组中。
- **`E2AAuth`**：`method_id`、`bearer_token`、`api_key_ref`、`credential_ref`、`extra_headers`、`_meta`

---

## 6. `constants.py` 中的 ACP 字符串（桥接参考）

以下**仅**用于 ACP 桥接或文档对照，**运行时**以 `e2a.constants` 中元组为准：

- **`ACP_CLIENT_TO_AGENT_METHODS`**：客户端 → Agent 的 JSON-RPC method 名
- **`ACP_AGENT_TO_CLIENT_METHODS`**、**`ACP_NOTIFICATION_NAMES`**：下行 / 通知
- **`ACP_SESSION_UPDATE_KINDS`**：`session_update_kind` 取值
- **`E2A_RESPONSE_KINDS`**、**`E2A_RESPONSE_STATUS_*`**、**`E2A_A2A_STREAM_BRANCHES`**：响应 `response_kind` / `status` / `a2a.stream_event.branch`（见 **§12**）

**网关 RPC**（`chat.send` 等）由项目自行约定，**不**放在上述元组中。

- 普通对话派发时若会话输出已被其他请求占用，AgentServer 返回 `SESSION_BUSY`。流式请求通过 `chat.error` 返回该错误。
- `tts.synthesize` 由网关语音处理器提供。请求落到 AgentServer 时返回 `METHOD_NOT_FOUND`。

---

## 7. `merge_params_to_acp_prompt`

Python：`e2a.merge_params_to_acp_prompt(envelope)`。

当且仅当 **`method == "session/prompt"`** 时：

1. 若 `params` 已有 `prompt`，不覆盖。
2. 否则若 `params.content_blocks` 为非空数组，用作 `prompt`。
3. 否则若 `params.text`、`params.content`、`params.query` 中有非空字符串，生成单条 `{ "type": "text", "text": "..." }` 作为 `prompt`。
4. 若信封有 `session_id` 且 `params` 无 `session_id`，则写入。
5. 将 `envelope.acp_meta` 合并进 `params._meta`。

其他 `method` 直接返回 `params` 的浅拷贝。

---

## 8. 适配器（`adapters.py`）

| 函数 | 作用 |
|------|------|
| `envelope_from_acp_jsonrpc` | ACP JSON-RPC → E2A，`provenance.source_protocol=acp`，`method` 为 ACP method |
| `envelope_from_a2a_send_message` | A2A SendMessage 语义 → E2A；参数 **`metadata`** 写入 **`a2a_metadata`**（A2A 专用，不是网关 `metadata`） |
| `envelope_to_acp_jsonrpc_call` | E2A → JSON-RPC 描述；不修改 `provenance` |
| `e2a_response_to_acp_jsonrpc_response` | **`E2AResponse`** → 单条 JSON-RPC **响应**对象（`result` 或 `error`）；不适用时返回 `None` |
| `e2a_response_to_a2a_stream_payload` | **`E2AResponse`**（`a2a.stream_event`）→ A2A **`StreamResponse`** 形 JSON（四选一）；不适用时返回 `None` |

---

## 9. 序列化与兼容键

- `E2AEnvelope.to_dict()` / `from_dict(data)`
- **只读兼容**：`channel_id`→`channel`，`req_method`→`method`，`metadata`→`channel_context`（仅当 `channel_context` 为空），`binding`→`provenance`（见上）
- **可选**：若 JSON 顶层仍存在旧键 **`payload`**（对象），其键会**合并进 `params`**（不覆盖 `params` 已有键），便于极少数遗留载荷；**新协议不应再发顶层 `payload`**。

---

## 10. 替代 `AgentRequest` 的字段对应

| AgentRequest | E2AEnvelope |
|--------------|-------------|
| `request_id` | `request_id` |
| `channel_id` | `channel` |
| `session_id` | `session_id` |
| `req_method` | `method` |
| `params` | `params` |
| `is_stream` | `is_stream` |
| `timestamp`（float） | `timestamp`（字符串，自动规范化） |
| `metadata` | 目标态：映射进规范化字段；兼容：`from_dict`→`channel_context` |

---

## 11. 示例（JSON 形状）

### 11.1 网关规范化后 → AgentServer（聊天，流式）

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
    "content": "你好",
    "query": "你好",
    "mode": "agent",
    "work_mode": "work"
  },
  "provenance": {
    "source_protocol": "e2a"
  }
}
```

使用 E2A 协议时建议同时发送 `mode` 与 `work_mode`。

`channel_context` 可省略（空对象序列化时可不出现或 `{}`）。

### 11.2 旧 `AgentRequest` 形状（`from_dict` 可读）

```json
{
  "request_id": "req_legacy_1",
  "channel_id": "feishu",
  "session_id": "sess_feishu_1",
  "req_method": "chat.send",
  "is_stream": true,
  "timestamp": 1774524781.15,
  "params": {
    "content": "查桌面文件",
    "query": "查桌面文件",
    "mode": "agent",
    "work_mode": "work"
  },
  "metadata": {
    "feishu_open_id": "ou_xxx",
    "message_id": "om_xxx"
  }
}
```

解析后：`channel`=`feishu`，`method`=`chat.send`，`timestamp` 变为 RFC 3339 字符串；若未单独映射，`metadata` 会进入 `channel_context`（迁移期）。**目标态**应在 Gateway 把 `feishu_open_id` 等写入 `user_id` / `message_id` 等，并尽量清空 `channel_context`。

### 11.3 ACP 转入（逻辑示例，由 `envelope_from_acp_jsonrpc` 构造）

- `method` = `"session/prompt"`
- `jsonrpc_id` = `42`
- `params` = `{ "session_id": "s1", "prompt": [...] }`
- `provenance.source_protocol` = `"acp"`，`details` 含 `jsonrpc_method` 等

### 11.4 导出 ACP JSON-RPC（`envelope_to_acp_jsonrpc_call` 输出形状）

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

仅当信封 `method == "session/prompt"` 且 `params` 中尚无 `prompt` 时，`merge_params_to_acp_prompt` 才会根据 `content_blocks` 或 `text`/`content`/`query` 补全 `prompt`。

### 11.5 `session/prompt` + 多模态（全在 `params`）

```json
{
  "method": "session/prompt",
  "session_id": "s1",
  "jsonrpc_id": 1,
  "params": {
    "content_blocks": [
      {"type": "text", "text": "请描述这张图"},
      {"type": "image", "mime_type": "image/png", "data": "<base64 omitted>"}
    ]
  }
}
```

经 `merge_params_to_acp_prompt` 后，`params` 会多出与 `content_blocks` 等价的 `prompt`（若原本无 `prompt`）。

---

### 11.6 每次请求的 `workspace_dir`

外部客户端可在 `params` 中传入 `workspace_dir`。AgentServer 将路径转为绝对路径并尝试创建，
成功后将它作为当前请求的工作目录；创建失败时沿用已有 cwd/默认目录回退。

对于服务端评测模式 `normal`，首次业务请求必须使用同一份归一化后的项目/工作目录信息完成运行时绑定、
权限和工具装配，以及后续请求校验。创建会话时未传项目目录的旧客户端，可以在首次
`chat.send` 中使用 `workspace_dir`；不能因为默认项目的 `project_dir` 为空而误绑定到另一个临时目录。
裸 `cwd` 不自动提升为项目根目录。会话运行后，其根目录保持不变；需要切换根目录时新建会话。

---

## 12. E2A 响应协议（`E2AResponse`）

Agent → 网关 → 客户端的**每一条**出站记录（含流式多帧）使用 **`E2AResponse`** 表达，与 **`E2AEnvelope`** 字段命名对称（`snake_case`、RFC 3339 `timestamp`、复用 **`E2AProvenance`**）。

### 12.1 三层结构

| 层级 | 名称 | 说明 |
|------|------|------|
| **L1** | 响应信封 | 关联 id、顺序、流结束、状态、出处 |
| **L2** | 判别载荷 | **`response_kind`** + **`body`**（由 kind 约束） |
| **L3** | `projections`（可选） | `acp` / `a2a` 键下存放已组装的对外协议 JSON，**仅辅助**；业务解析**不得**依赖 L3 作为唯一真源 |

### 12.2 `is_final` 与 `status`

- **`is_final`**：`true` 表示同一 **`request_id`** 下**不再**会有后续 **`E2AResponse`** 记录。仅表示传输序列结束，**不**表示业务一定成功（失败帧也可 `is_final: true`）。
- **`status`**：取 **`constants.E2A_RESPONSE_STATUS_*`**（`succeeded` / `failed` / `in_progress`）。当 **`status == failed`** 时，**`response_kind`** 应为 **`e2a.error`**（若同时使用 `acp.jsonrpc_error` 作投影，以本文 **§12.6** 为准）。

### 12.3 不变量（规范）

- 同一 **`request_id`**：**`sequence`** 从 **0** 起严格递增（0, 1, 2, …）。
- 正常结束：**恰好一条**记录的 **`is_final`** 为 **`true`**。
- 异常（对端断连、进程崩溃）：可能**无法**发送 `is_final: true`；实现上应通过超时与连接状态补偿，本文不强制「必须补发结束帧」。

### 12.4 L1：信封字段表

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `protocol_version` | string | 是 | 与请求一致；默认 `1.0` |
| `response_id` | string | 是 | 本记录唯一 id（建议 UUID） |
| `request_id` | string | 是 | 回显请求；流式 chunk 对齐 |
| `sequence` | integer | 是 | 同 `request_id` 下从 0 递增 |
| `is_final` | boolean | 是 | 最后一帧为 `true` |
| `status` | string | 是 | `succeeded` / `failed` / `in_progress` |
| `response_kind` | string | 是 | 见 **§12.5**；运行时以 **`constants.E2A_RESPONSE_KINDS`** 为准 |
| `timestamp` | string | 是 | RFC 3339 UTC；本记录生成时刻 |
| `provenance` | object | 是 | **`E2AProvenance`**（与请求相同结构） |
| `body` | object | 是 | L2 载荷 |
| `jsonrpc_id` | string / number / null | 否 | 回显 ACP JSON-RPC `id` |
| `correlation_id` | string | 否 | 分布式追踪 |
| `task_id` / `context_id` / `session_id` / `message_id` | string | 否 | 与请求信封同义 |
| `is_stream` | boolean | 否 | 是否对应流式请求（回显或推断） |
| `identity_origin` | string | 否 | 默认倾向 **`agent`**（响应来自 Agent） |
| `channel` / `user_id` / `source_agent_id` | 同请求 | 否 | 回显 |
| `method` | string / null | 否 | 回显请求的 `method`（含心跳 `null`） |
| `metadata` | object | 否 | **通道/业务自定义**键值字典；与旧版 **`AgentResponse.metadata`** 对齐；**协议转换失败**时可临时写入兜底。**AgentServer→Gateway WebSocket** 整包旧 JSON 使用 **`constants.E2A_WIRE_LEGACY_AGENT_RESPONSE_KEY`** / **`E2A_WIRE_LEGACY_AGENT_CHUNK_KEY`**（`_e2a_wire_legacy_*`），与业务自定义键建议用通道前缀区分 |
| `projections` | object | 否 | L3：`acp`、`a2a` 可选键，值为任意 JSON |
| `channel_context` / `a2a_metadata` / `acp_meta` | object | 否 | 与请求对称的溢出槽；**注意**：与 **`metadata`** 分工不同——`a2a_metadata` / `acp_meta` 仅 ACP/A2A 互操作，`metadata` 为通用业务与兜底 |

### 12.5 L2：`response_kind` 与 `body` 要点

运行时以 **`constants.E2A_RESPONSE_KINDS`** 为准；`body` 为 **dict**，下列为规范性说明。

| `response_kind` | `body` 要点 |
|-----------------|-------------|
| `e2a.complete` | **`result`**：业务结果对象（与请求的 **`params`** 哲学对称，避免无关键散落 L1） |
| `e2a.chunk` | **`delta_kind`**：`text` / `reasoning` / `tool` / `custom`；**`delta`**：字符串或结构化对象；可选 **`mime_type`** |
| `e2a.error` | **`code`**、**`message`**、**`details`**；可选 **`external`**：`{ "protocol": "acp"\|"a2a", "type": string, "payload": object }` |
| `acp.session_update` | 贴近 ACP `session/update` 通知负载；**`sessionUpdate`** 等字段与 **`ACP_SESSION_UPDATE_KINDS`** 对齐 |
| `acp.prompt_result` | 对应 `session/prompt` 的 JSON-RPC **`result`**（如 `stop_reason`、可选 `usage`、`_meta`） |
| `acp.jsonrpc_error` | 等价 JSON-RPC **`error`** 语义：`code`、`message`、可选 `data`（与 **`e2a.error`** 并存时：**内核**以 **`e2a.error`** 表达失败；**`acp.jsonrpc_error`** 可作 L3 或专用 kind 仅供 ACP 边界） |
| `a2a.task` | A2A **`Task`** 形对象；JSON 键名与官方 proto 的 JSON 映射一致（**snake_case**，与 `spec/a2a.proto` 字段对应） |
| `a2a.message` | A2A **`Message`** 形对象（同上） |
| `a2a.stream_event` | **`branch`**：`task` / `message` / `status_update` / `artifact_update`（常量 **`E2A_A2A_STREAM_BRANCHES`**）；**`payload`**：对应分支对象 |
| `ext` | **`ext_method`** + **`params`**（与请求 `ext` 对称） |

**推荐策略**：网关 / AgentServer **内部**优先使用 **`e2a.complete`** / **`e2a.chunk`** / **`e2a.error`**；在出口适配层生成 **`acp.*`** / **`a2a.*`** 或写入 **`projections`**。

### 12.6 与 ACP / A2A 的映射（摘要）

- **ACP**：JSON-RPC 响应由 **`jsonrpc_id`** + **`acp.prompt_result`**（`result`）或 **`e2a.error`** / **`acp.jsonrpc_error`**（`error`）映射；**`acp.session_update`** 对应 **`session/update`** 通知的 **`params`**。详见 **`e2a_response_to_acp_jsonrpc_response`**（§8）。
- **A2A**：**`a2a.stream_event`** 与 **`StreamResponse`** 四分支一一对应；**`e2a_response_to_a2a_stream_payload`** 产出单事件 JSON。 **`a2a.task`** / **`a2a.message`** 对应 SendMessage 两种返回。

### 12.7 日志建议（如 `E:\logs`）

- **一行一条**完整 **`E2AResponse`** JSON，便于检索与按 **`sequence`** 重放。
- 每条至少含 **`request_id`**、**`response_id`**、**`sequence`**、**`is_final`**、**`response_kind`**、**`timestamp`**。
- 勿记录 **`bearer_token`**、完整模型输出中的敏感内容；大 **`body`** 可将来扩展 **`body_ref`**（本版未定义）。

### 12.8 示例：流式两帧 + 结束帧

```json
{"protocol_version":"1.0","response_id":"r1","request_id":"req_1","sequence":0,"is_final":false,"status":"in_progress","response_kind":"e2a.chunk","timestamp":"2026-03-29T12:00:00+00:00","provenance":{"source_protocol":"e2a"},"body":{"delta_kind":"text","delta":"你好"}}
```

```json
{"protocol_version":"1.0","response_id":"r2","request_id":"req_1","sequence":1,"is_final":false,"status":"in_progress","response_kind":"e2a.chunk","timestamp":"2026-03-29T12:00:01+00:00","provenance":{"source_protocol":"e2a"},"body":{"delta_kind":"text","delta":"世界"}}
```

```json
{"protocol_version":"1.0","response_id":"r3","request_id":"req_1","sequence":2,"is_final":true,"status":"succeeded","response_kind":"e2a.complete","timestamp":"2026-03-29T12:00:02+00:00","provenance":{"source_protocol":"e2a"},"body":{"result":{"content":"你好世界"}}}
```

与 **`E2A-AgentRequest-log-migration.md`** 中的请求日志收编可对照：响应侧将来可同样约定统一前缀与单行 JSON。

---

### 团队暂停被轮次校验拒绝

团队暂停发现当前活动轮次不在暂停快照中时，AgentServer 返回 `e2a.error`，`status` 为 `failed`。`body.details` 保留 `chat.interrupt_result` 的业务字段，其中 `outcome` 为 `round_fence_refused`，`success` 和 `work_stopped` 均为 `false`。Runtime 和 Gateway 保留现有输出流。

## 13. 安全建议

- 优先 `credential_ref` / `api_key_ref`，由网关换票；日志勿完整打印 `bearer_token`。
- 跨域使用 TLS 与最小权限。

---

*本文与 `e2a/models.py`（`E2AEnvelope`、`E2AResponse`）同步维护。*

## 变更记录

- v0.2.4b3：`agent.fast` 与 `agent.plan` 模式合并为 `agent` 模式，新增 `work_mode` 字段；Web 模式下 `agent.plan` + `work_mode` 会开启硬规划模式。
---

## 返回导航

- [返回文档首页](../README.md)
- [返回项目首页](../../README_CN.md)

## 管理端 Hub 专家目录查询

该目录仅包含 Hub 专家模板包（`agent_template`）和专家团队包（`agent_group`），供管理员配置授权。
不包含 plugin、MCP 或本地安装包，也不按用户白名单过滤。已有包目录/生命周期接口族
（包含 `agent_groups.*`、`agent_templates.*` 和 plugin 包查询）继续负责用户侧包发现与操作，
保留其本地状态及权限语义。两族接口按“管理端授权候选目录”与“用户侧包发现/生命周期”
划分用途，不是按互不重叠的包类型划分。

企业管理接口 `GET /api/v1/package-allowlists/catalog` 通过无会话 E2A 方法
`hub.expert_packages.catalog` 查询 Server；对应 Server HTTP 路径为
`GET /api/v1/hub/expert-packages/catalog`。请求参数为空，无需用户或会话，不进行 Runtime
会话分配，也不初始化 Agent 执行。Server 复用现有 Hub 查询、分页、缓存和去重逻辑；
Gateway 保留管理链路鉴权及固定隐藏包过滤，不再导入 Server 的查询实现。

企业 runtime 客户端使用 `GATEWAY_RUNTIME_DEFAULT_HTTP_BASE` 指定默认 Server；
未配置时按既有规则使用 `AGENT_SERVER_HOST`（默认 `127.0.0.1`）与
`AGENT_HTTP_PORT`（默认 `8766`）。分机部署应设置可访问的 Server HTTP 地址；
Server 自己的 `TEAM_SKILLS_HUB_BASE_URL` 决定查询哪个 Hub。WebSocket 客户端使用已有连接。

管理接口保持 `{code: 200, message: "success", data: {items: [...], error: ""}}`
结构；Server 不可用、传输失败或 Hub 查询失败时，返回空 `items` 与错误说明。
不回退到 Gateway 本地查询。缓存冷启动与后台刷新语义沿用 Server 现有实现。
`hub.expert_packages.catalog` 由锁定版本的 `openjiuwen-protocol` 正式定义，无需应用侧临时注册。

## 历史原文引用与分块读取

大型工具结果保留短预览，并可携带 `payload_refs`。每个引用包含 `sha256`、`bytes`、`media_type` 和宿主路径。客户端通过会话和摘要读取原文，已保存的 prompt 引用仍可通过同一接口读取。

通过 `tool_call` 调度工具时，如果目标工具返回的对象明确报告失败，工具结果事件携带 `success: false`、`status: "error"` 和 `is_error: true`。即使调度成功，客户端也会将该工具调用显示为失败。

被渐进式工具 Rail 拒绝的调用也属于失败，不能显示为已执行完成。为兼容旧版 core 和记忆适配器，
仅含非空字符串 `error` 的结果对象也按失败处理；显式结果状态优先，业务对象附带的普通 `error` 字段不单独决定状态。
Web 对缺少状态的旧结构化错误结果采用相同规则，实时消息与历史回放保持一致。

`text/plain` 表示原始字符串，`application/json` 表示完整结构化值。`raw_output_truncated=true` 表示内联预览已缩减，对应的 `payload_refs` 引用用于读取完整工件。工件存储失败时，工具事件仍发送有界预览，不携带不可用的引用，并记录失败日志。已有小结果和内联历史保持原语义。

使用非流式 `history.get` 请求，传入以下 `params`：

```json
{"session_id":"web_example","artifact_sha256":"<64 位小写 SHA-256>","offset":0,"max_bytes":65536}
```

响应 payload 包含 `content`、`offset`、`next_offset`、`eof`、`bytes` 和 `sha256`。会话优先取 `params.session_id`，缺失时使用请求 envelope 的 `session_id`。offset 为 UTF-8 字节位置，必须落在字符边界；每次最多 64 KiB。客户端使用返回的 `next_offset` 继续读取，直到 `eof=true`。摘要限定在该会话目录内，接口不接受任意文件路径。无效摘要、范围、编码边界或缺失工件返回 `HISTORY_ARTIFACT_FAILED`。

省略 `artifact_sha256` 时仍使用原历史分页/流式读取行为；E2A envelope 和协议版本不变。

旧 `page_idx` 分页按块扫描历史，只保留请求页，保持最新到最旧的顺序及准确的 `total_pages`；旧 JSON 数组也使用流式读取。单次扫描最多 8 GiB / 120 秒，请求页保留内容最多 16 MiB；超大诊断字段不会整体加载。预算或内存分配失败返回明确的 `HISTORY_RESTORE_LIMIT`，源文件被替换或截断返回 `HISTORY_RESTORE_CHANGED`，不返回空历史成功。

旧历史的上下文恢复仍使用扫描预算；分批恢复之间等待模型压缩的时间不计入扫描耗时，实际磁盘读取和解析仍受时间限制。

旧历史分页保留 `event_payload`、`usage` 和 `session_usage`，用于恢复工具详情与用量摘要；这些字段仍受语义字段和页面预算限制。上下文恢复继续使用独立的诊断字段过滤规则。

每页使用已提交历史的字节长度边界，并发追加的记录在后续分页请求中可见；文件替换或截断返回历史变更错误。页面扫描期间允许继续写入历史，普通与流式历史查询均保持 Front 事件循环响应。

SDK 先发 usage 时，适配器最多暂存一条用量事件，等待同次调用结束。缺少结束事件时，在下一次调用、回答或流结束时正常输出。

输出消费者取消或关闭时，待发的 usage 保存到会话审计。正常发出的 usage 仍由既有历史写入路径保存。

大型工具结果工件化后，在既有 1 MiB raw_output 预算内保留 `skill_tree`、`beam_search`、`planned_graph`、`graph_status` 和 `graph_build` 等展示字段；MCP Apps 保持既有投影。完整原文仍由 `payload_refs` 引用。实时消息和历史回放均保留引用，并按当前产品会话读取，fork 后使用目标会话范围。

`symphony_compose_graph` 成功且 Beam 搜索完成时，工具结果会同时携带 `planned_graph` 和最终快照 `raw_output.beam_search`。Web 可从已保存的工具结果恢复 Beam 卡片，即使未收到实时 `chat.tool_update` 事件。

对于已转发历史游标的 Gateway 路由，可使用 `history.get`，传入 `cursor: "history-artifact:v1:<sha256>:<offset>"` 和 `limit: 1`。响应包含一条 `history.artifact` 记录，字段与普通工件分块读取一致，随后发送既有历史 done 帧。每次最多读取 8 KiB，并保持 UTF-8 字符边界；非法或缺失工件返回 `HISTORY_ARTIFACT_FAILED`，不接受任意文件路径。普通历史订阅忽略这些工件游标；原 `artifact_sha256` 普通接口继续保留。

Web 仅在用户查看原文时读取内容，本地只保留最多 64 KiB 的当前阅读窗口，支持上一段与下一段。关闭视图或切换会话、引用时取消读取并释放原文，不把完整工件回填到全局聊天状态。

## 模型调用状态与增量历史

`chat.llm_call_start` 与 `chat.llm_call_end` 记录模型调用生命周期，携带成员和角色等关联信息。
调用开始事件可在正文为空时持久化。`llm_start_ts` 在每次调用开始时生成，用于关联开始与用量事件。

Team leader 的回复以 `team-leader-segment-` 开头的标识关联实时输出和历史。Web 的 `chat.delta`
在 `output_phase_id` 中携带该标识，`chat.final` 在 `segment_id` 中携带该标识。
如果上一段只有流式正文，下一次 `chat.llm_call_start` 的 `segment_id` 指向上一段。服务端先写入上一段回复，再写入开始事件，团队轮次继续运行。
`history.get` 返回的 `chat.final` 以 `team_output_segment_id` 保留分段身份，供客户端对齐历史回复与实时气泡。

会话历史按新增消息和事件追加。主智能体与子智能体的调用事件省略输入 prompt 及其工件引用，
用户消息、工具调用、工具结果与回复分别通过各自事件保存。
客户端应允许调用事件缺少 `prompt`，调用详情中的完整输入展示据此降级。

`chat.usage_metadata` 的输入、输出、缓存 token、费用和耗时统计继续上报。
上下文占用使用 `context.usage`，累计用量使用既有 session usage 快照。
历史读取兼容已保存的含 `prompt` 记录。

## 会话快照与模型列表的自动恢复

`session.get_metadata` 的运行时快照通过共享 Worker IPC 查询。等待发送超时或连接回收取消发送时，元数据请求仍返回 `runtime.recovery_pending=true`；对应的 `recovery_reason` 分别为 `snapshot_transport_timeout`、`snapshot_transport_cancelled`。这类响应保留持久化元数据中的 `is_processing` 和 `status`，不能把尚未取得快照解释为会话已经空闲。查询等待超时不会取消共享管道写；连接回收仍负责取消和清理发送任务。

替换 Worker 启动时，新聊天请求会等待该 Worker 完成 IPC 握手。等待超时时，请求在分发前返回 `RUNTIME_WARMING`。冷会话的恢复队列已满或排队超时时，返回 `HISTORY_RESTORE_BUSY`。收到这两种错误时，客户端均可稍后重试。历史迁移返回 `HISTORY_RESTORE_LIMIT` 表示超出了恢复预算，对未变化的历史重复同一请求可能再次触及该限制。

Team 聊天在分发前因历史恢复失败时，如果会话内没有其他进行中的团队任务，客户端会先收到 `chat.processing_status`（`is_processing=false`、`is_complete=true`），再收到带恢复错误码的请求错误。如果还有其他团队任务在执行，本次请求仍会返回该错误，会话继续显示处理中。

模型设置页在保持连接且页面可用时，对 `models.list` 返回的 `WORKER_CLOSED`、`WORKER_UNSTABLE`、`RUNTIME_WARMING`、`RUNTIME_FAILED` 和 `SERVICE_UNAVAILABLE` 自动重试：先等待 1、2、4 秒，之后每 10 秒继续查询。`RUNTIME_FAILED` 也可能表示后端正在等待自动恢复，因此不能仅凭该错误码停止观察。成功后更新列表、清除临时错误并恢复添加按钮；断开连接或离开页面会清理重试定时器。该恢复流程不需要手动重新加载入口。
