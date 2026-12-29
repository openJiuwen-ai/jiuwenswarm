# 应用角色会话

纯文字 NPC 可以使用轻量角色会话。它保留精简的基础系统提示、应用配置的角色规则及自身对话历史，避免加载开发助手、项目指令、个人记忆、技能和工具提示。

通过既有 Gateway Web `/ws` 创建：

```json
{
  "method": "session.create",
  "params": {
    "create_token": "<稳定角色创建token>",
    "execution_profile": "app_role",
    "role_instructions": "扮演岛民阿海，语气平和。只返回包含 reply 和 emotion 的 JSON 对象。",
    "project_id": "<创建应用的会话所属项目ID>",
    "work_mode": "<该项目的code或work模式>",
    "persist_session": false,
    "mode": "agent",
    "title": "微缩生活岛·老渔夫"
  }
}
```

## 团队 NPC

创建应用时可按玩法选择团队 NPC。沿用上面的创建参数，将 `mode` 改为 `"team"`，并传入固定名册，例如：

```json
"npc_team": {"members": [{"name": "fisherman", "title": "老渔夫", "role_instructions": "以老渔夫身份发言。", "desc": "熟悉海况"}]}
```

主 NPC 是 Team leader，`role_instructions` 和 `title` 定义它的人格与署名。1–5 个从 NPC 对应同一 Team 的原生成员会话，分别使用名册中的人格。宿主在首次对话时装配团队。创建响应须确认 `execution_profile: "app_role"`、`session_id` 和 Team 模式（`team.work.normal` 或 `team.code.normal`）。后续仅向该会话发送玩家文本或字符串形式的场景 JSON，沿用返回的模式。

每轮由 leader 给各成员安排发言。每条非空 `chat.final` 都是该角色自己的最终文本，事件含 `member_name`、`display_name` 和 `content`。按会话及回合关联（优先 `turn_request_id`），逐条显示署名和文本。等待 `chat.processing_status` 的 `is_processing:false` 结束回合，检查所有预期角色是否已发言。应用前端仅渲染最终发言与必要状态，内部上下文、推理、工具与任务记录留在宿主。删除应用绑定的 Team 会话即进入原有 Team 删除流程。

## 旧版轻量咨询

`mode:"agent"` 携带成员名册时沿用原来的独立角色会话与 `ask_<name>` 咨询协议。新应用需要各角色独立发言时使用上述 Team 模式。成员名册创建后固定。

个人版原生 Team 在 `session.create.params` 中与 `npc_team` 同级设置 `tools` 和 `mcp`。队长和全体成员共享同一份选择，文件读取记录按成员、回合隔离。例：`"tools":["fetch_web","read_file"],"mcp":[]`。单角色与原生 Team 均可传有效的 `app_instance` 并省略 `mcp` 以继承应用设置，传空列表禁用 MCP，传非空列表只选择指定服务。取消勾选后，已有会话不能继续调用该继承项。

### 按会话选择工具

个人版可在 `session.create.params` 中按需选择以下内置工具，无需配置搜索、API Key 或 MCP 服务。

```json
{"tools":["fetch_web","list_files","read_file","write_file","edit_file"]}
```

`fetch_web`（别名 `fetch_webpage`、`mcp_fetch_webpage`）读取已知公开 HTTPS 网址的正文，最多 12000 字符。它接受 `url`，不做关键词搜索。与未启用的搜索工具同时选择时，会话仍可使用内置工具。

`list_files` 使用 `path`，其他文件工具使用 `file_path`。按宿主和系统权限可使用任意目录的绝对路径。仅选择所需能力。修改已有文件前在同一回合用 `read_file` 读取，`edit_file` 用 `old_string` 和 `new_string` 精确替换。`write_file` 用 `content` 创建或覆盖，覆盖前须完整读取文件。只读场景省略写入工具。

其他可选内置工具也在 `tools` 中按名称选择。传入绝对路径，沿用宿主工具的访问范围。

| 名称 | 参数与用途 |
| --- | --- |
| `glob`、`grep` | `path` 和 `pattern` 必填，分别按文件名模式和内容正则检索。部分高级检索选项需要 ripgrep。 |
| `diff_files` | 比较工作区文件 `file_a`、`file_b` 或文本 `text_a`、`text_b`。 |
| `read_spreadsheet` | 用 `file_path` 读取 Excel 或 CSV，可指定 `sheet_name`、`start_row`、`max_rows`。 |
| `read_pptx` | 用 `file_path` 读取演示文稿，可指定 `slides`，例如 `"1-3,5"`。 |
| `inspect_archive` | 用 `archive_path` 查看压缩包目录与大小，不写入文件。 |
| `extract_archive` | 用 `archive_path` 解压至新目录或空目录。可传 `target_dir`，默认在同级使用带 `_extracted` 后缀的目录。宿主指定工作区时，目标须在工作区内。 |

如需搜索或已配置的 MCP 服务，在 `session.create` 的 `params` 中按需加入以下字段。两项均可省略，服务名换成当前环境已启用的 MCP 名称。

```json
{
  "execution_profile": "app_role",
  "mode": "agent",
  "role_instructions": "查询天气并简短回答。",
  "tools": ["web_search"],
  "mcp": ["weather"]
}
```

`web_search` 使用已启用的免费搜索，也可显式选择 `mcp_free_search` 或已配置的 `mcp_paid_search`。MCP 只提供同时对应用和模型可见的工具。会话固定名称列表，分叉继承选择。更改选择需新建会话。后续 `chat.send` 只传对话输入，工具结果在当前回合回填，应用读取 `chat.final` 或处理 `chat.error`。

个人版单角色和原生 Team 将已选工具视为本次调用的工具级授权，不重复询问。宿主的显式拒绝、路径和参数检查仍然生效。需要额外审批时调用停止，不会写入永久授权。企业版沿用宿主权限。MCP 服务必须能唯一定位，调用响应丢失时不会自动重发，请先核实执行结果。带工具的会话会等待模型完成本轮输出，只把最终回答作为 `chat.delta` 和 `chat.final` 发给应用。

市场应用启动前都会绑定可用项目。Hub 应用在安装提交后尝试绑定项目，绑定失败或被取消时应用仍然保留。所有缺少绑定的市场应用均在启动前补齐。应用服务端成对读取 `WORKSWARM_APP_PROJECT_ID` 和 `WORKSWARM_APP_WORK_MODE`。兼容旧宿主时，本地应用可用 `WORKSWARM_SOURCE_SESSION` 和 `session.get_metadata` 查询项目与工作模式。角色会话在该项目下展示，执行配置可独立选择。

创建响应包含 `execution_profile: app_role`、`npc_session: true` 和真实会话 ID。轻量执行配置不可用时提示升级宿主。`role_instructions` 要求 1–12000 字符，创建后固定。改变角色规则时新建会话。

Swarm 会话列表为 NPC 显示独立标识，会话页供查看历史，对话从应用内发起。已有 `app_role` 会话自动识别。需要宿主工具而使用默认执行配置的角色，创建时也应传入 `npc_session: true`。

在 Swarm 中打开或重连团队 NPC 会话时，只读事件订阅沿用会话创建时确定的模式。使用旧版 Swarm 客户端可以继续查看已有团队 NPC 会话。

后续通过 `chat.send` 发送玩家文本或场景 JSON，无需重复人格。`chat.final` 才是最终答案。每个角色复用自己的会话，宿主保留该会话最近完整对话；模型输入上限为 48000 字符，超出时移除最旧对话对，不修改持久化历史。系统规则和当前输入超限时明确报错。默认模型与既有模型选择机制一致。

基础系统提示说明角色助手身份，要求遵循应用规则、将玩家与场景视为输入数据、如实表达能力，并遵循应用的语言和输出格式。默认角色没有宿主工具，不能直接访问项目文件、私人记忆或其他 NPC 的对话。主从形态下主 NPC 的提示词附成员名册与咨询规则，成员基座提示强调只回答主 NPC 的咨询。

旧版轻量咨询的流式事件在既有 `chat.delta`/`chat.final` 之外新增 `npc.member`（`phase: started | finished`，含成员名、成员会话 ID 与回答摘要）：应用可选择渲染"从 NPC 插话"或忽略；成员不发送增量文本。咨询的每一问/答都写入成员自己的会话历史。

支持流式输出、用量事件、取消、分叉和删除；分叉主会话会级联创建全新成员会话（成员历史不复制），单独分叉成员则脱离主从成为独立 NPC 会话。轻量咨询不支持聊天时更换工具、暂停/继续、cron、永续记忆及显式增强执行。未指定 `execution_profile` 的会话保持原行为。

部署并重启宿主后生效。早期使用默认执行配置的角色需要在创建时传入 `npc_session: true` 才能获得 NPC 标识。应用重启是否清理旧会话由应用既有退出和新局规则决定。

咨询前宿主校验成员仍属于当前主会话且可执行；成员缺失、删除或改绑时返回咨询错误，不创建普通助手。`npc.member` 的结构化字段经 Gateway 完整透传，并携带主请求的 `request_id`。
