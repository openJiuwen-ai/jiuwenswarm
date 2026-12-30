# A4P 预授权

A4P 预授权功能让用户在 Agent 执行前，集中授权一组操作及其参数范围。用户同意授权后系统签发授权凭证，后续符合范围的工具调用可直接通过校验，减少用户反复审批。

JiuwenSwarm 基于 openJiuwen Agent Protocol 的 A4P SDK 提供该能力，目前支持 **Web 交互会话和定时任务**。

## 适用场景

- **多步骤任务**：当 Agent 执行跨多个工具的复杂任务时，可以申请 A4P 意图授权，用户一次性批准明确的工具调用后，后续匹配的工具调用可通过 intent token 自动放行，避免连续重复审批影响用户体验。若后续出现未覆盖的操作时，再补充授权。
- **定时任务**：当用户不在场 Agent 执行定时任务时，可以预先申请 A4P 意图授权，在定时任务执行过程中可自动放行匹配的工具调用，而无需将该工具持久化设为 allow，引入安全风险。


## 开启与使用

开关按应用生效，可在空白新建会话页打开设置并修改。授权卡按实际会话查询待审批记录。

个人版保存开关后，Code 和 Deep 会话从下一轮请求起使用新设置，无需重启服务。

个人版 Web 单智能体会话以当前会话的权限档位为准。即使全局设置为“完全访问权限”，开启 A4P 后，在当前会话选择“默认权限”即可使用预授权。该选择不会修改全局权限设置。

在 **设置 → 实验功能 → A4P 预授权** 中开启。默认关闭，仅在“默认权限”模式下生效。智能审批和完全访问权限模式不注入 A4P 授权提示词、不提供预授权工具，也不使用 A4P token 放行调用。**企业版**下安全护栏与 A4P 相互独立。定时任务只要开启权限护栏就会接入规则判断，A4P 只影响 `ask` 是否可用 cron intent token 放行。**个人版**定时任务默认仍不挂该权限护栏，开启 A4P 后才会按实验开关接入。也可在 `config.yaml` 中配置：

```yaml
a4p:
  enabled: true
```

会话任务使用流程：

1. 向 Agent 描述任务，明确涉及的文件、目录或操作目标。
2. Agent 只为 A4P 支持的工具申请预授权，卡片展示授权原因、工具和参数范围。其他工具直接调用，接受普通权限护栏检查。
3. 用户可以批准全部或部分操作，也可以拒绝；未选操作不会因本次确认获得授权。
4. 授权通过后，Agent 继续执行，后续自动校验匹配的调用。

定时任务使用流程：

1. 向 Agent 描述任务，明确执行时间、周期、持续时间及操作目标。
2. Agent 创建未启用的定时任务，用返回的任务 ID 作为 `cronJobId`，申请覆盖未来执行所需操作的 A4P 授权。
3. 用户可以批准全部或部分操作，也可以拒绝。只有未来操作全部获批后，Agent 才按普通会话权限申请启用任务。部分批准时，任务保持禁用，系统不返回启用建议 `nextAction`。
4. 定时任务执行时，先按权限规则判断：`allow` 直接放行，`deny` 直接拒绝，`ask` 自动查找该任务绑定的授权并校验工具调用，不弹出交互审批卡片。

## 授权流程

以下流程以权限规则判定为 `ask` 为前提，省略 `allow` 直接放行、`deny` 直接拒绝的分支。

### 会话预授权

#### 阶段一：申请并确认授权

Agent 集中申请当前已明确的操作范围。用户在 Web 卡片中确认后，A4P Server 签发凭证，由 Runtime 保存到当前会话；拒绝或超时则返回失败原因。会话申请会先复用当前会话权限护栏预检具体操作：当前规则允许或已有有效会话 token 覆盖的操作不进入新授权卡片。明确禁止的操作返回 `A4P_ACTION_POLICY_DENIED`，Agent 需调整计划。通配范围、缺少可用护栏或预检失败时保守保留授权申请，不会将通配表达式当作具体调用检查。

接口向 Agent 返回三个操作列表：

- `permittedActions`：规则允许、已有有效 token 覆盖及本次新批准的操作的并集。
- `unapprovedActions`：仍缺少授权的操作，包括用户未选中、拒绝、授权失败，或因存在禁止项而尚未申请的操作。
- `deniedActions`：当前权限规则明确禁止的操作，不能通过 A4P 授权放行。

对于提交给 A4P 的操作，Agent 只能尝试执行 `permittedActions` 中的操作。全部操作均已满足权限时返回 `ok=true`、`authorizationRequired=false`、`approved=false`，不签发新 token。预检结果只反映检查时的状态，实际执行仍使用真实参数重新检查规则和 token。定时任务申请保持完整未来范围，不根据当前会话临时权限或会话 token 过滤。SDK、Runtime 与 Web 卡片的授权协议字段保持不变。


```mermaid
sequenceDiagram
    participant Agent as LLM
    participant Tool as 意图授权工具
    participant Runtime as JiuwenSwarm A4P Runtime
    participant Server as A4P Server
    participant Front as Web 前端
    participant User as 用户

    Agent->>Tool: actions=[{name, params}]
    Tool->>Runtime: request_intent_authorization(session_id, identity, actions)
    Runtime->>Server: prepare_intent_authorization(...)
    Server-->>Runtime: mandate + signingOptions
    Runtime->>Runtime: 校验 mandate 的 Server 签名及信任链
    Runtime->>Front: push a4p.authorization_request
    Front->>User: 展示 A4P Intent 授权卡片
    User->>Front: 授权 / 拒绝
    Front->>Runtime: complete(requestId, session_id) / reject
    alt 用户批准
        Runtime->>Runtime: SDK approve_user_mandate 构造本地用户同意对象
        Runtime->>Server: complete_intent_authorization(signedMandate)
        Server-->>Runtime: intent token
        Runtime->>Runtime: 存入当前 session token 池
        Runtime-->>Agent: {ok, approved, token 摘要}
    else 用户拒绝或超时
        Runtime-->>Agent: {ok, approved=false, rejectReason}
    end
```

#### 阶段二：工具调用时校验

系统自动查找当前会话的凭证，校验身份、有效期及操作参数。新增操作超出已批准范围时，需要补充授权。

```mermaid
sequenceDiagram
    participant Agent as LLM Agent
    participant Rail as PermissionInterruptRail
    participant Runtime as A4P Runtime
    participant Server as A4P Server
    participant Front as Web 前端
    participant User as 用户

    Agent->>Rail: 调用 write_file(file_path, content)
    Note over Agent,Rail: token 对 Agent 透明，由 session_id 关联
    Rail->>Runtime: 查找匹配 intent token(session_id, action, params)
    Runtime->>Server: verify_intent_token(token, expected)
    alt token 命中且 valid=True
        Server-->>Runtime: valid=True
        Runtime-->>Rail: approved=True
        Rail-->>Agent: 工具正常执行
    else 无有效 token 且本轮未申请会话授权
        Runtime-->>Rail: 无匹配 token
        Rail->>Front: 走现有工具护栏 permission interrupt
        Front->>User: 展示普通工具审批卡片
        User-->>Front: 批准/拒绝
        Front-->>Rail: 返回结果
        Rail-->>Agent: 放行或拒绝
    else 无有效 token 且本轮会话授权已拒绝、失败或范围不匹配
        Runtime-->>Rail: 授权状态与失败原因
        Rail-->>Agent: 直接拒绝并返回 A4P 错误
    end
```

### 定时任务预授权

#### 阶段一：创建任务并提前授权

例如，定时向 `1.txt` 写入 `11`，且所有工具均设为 `ask` 时，先通过普通审批调用 `cron_create_job(enabled=false)`。随后用 `cronJobId` 为未来的 `write_file` 申请写入 `1.txt` 的授权。凭证与任务绑定并持久化。授权通过后，再通过普通审批调用 `cron_toggle_job` 启用任务。创建和启用都不提交给 A4P。若用户拒绝启用，任务保持禁用。

**也可以在新会话中给已有任务授权。** 如果只知道任务名称，Agent 会先用 `cron_list_jobs` 确认 ID，再用 `cron_get_job` 确认目标任务的模式和项目归属。新建任务直接使用创建结果中的任务信息。授权前请确保目标任务已禁用。

无项目的单 Agent 任务每次运行可能使用不同目录。如果只指定文件名 `1.txt`，Agent 可以用 `runtime.paths.projectless_tasks_root` 提供的无项目任务根目录，为 `write_file` 或 `edit_file` 申请递归范围。这个根目录与当前会话的 `task_root` 用途不同，即使授权会话绑定了其他项目，Agent 也可以获取它。例如，根目录为 `/projects` 时，Agent 可提交 `/projects/**/1.txt`。**批准后，该任务可以对这个目录下其他会话的同名文件执行获批操作。** 后端不会把 `1.txt` 自动扩展为递归范围。

如需限定到一个固定文件，请提供绝对路径。绑定项目的任务按目标项目定位文件。无法确定目录时，Agent 应先向你确认，避免使用当前会话的目录。

```mermaid
sequenceDiagram
    participant Agent as LLM Agent
    participant Cron as 定时任务工具
    participant Tool as 意图授权工具
    participant Runtime as A4P Runtime
    participant Server as A4P Server
    participant Front as Web 前端
    participant User as 用户
    participant Store as A4P cron token store

    Agent->>Cron: 普通审批通过后调用 cron_create_job(..., enabled=false)
    Cron-->>Agent: job.id
    Agent->>Tool: request_a4p_intent_authorization(cronJobId=job.id, actions=...)
    Tool->>Runtime: request_intent_authorization(session_id, identity, actions, cron_job_id)
    Runtime->>Server: prepare_intent_authorization(...)
    Server-->>Runtime: mandate + signingOptions
    Runtime->>Front: push a4p.authorization_request
    Front->>User: 展示 A4P Intent 授权卡片
    User->>Front: Approve / Reject
    Front->>Runtime: a4p.authorization.complete / reject
    alt 用户批准
        Runtime->>Server: complete_intent_authorization(signedMandate)
        Server-->>Runtime: intent token
        Runtime->>Store: 持久化 job.id -> intentToken
        Runtime-->>Agent: {ok, approved, token 摘要}
    else 用户拒绝或超时
        Runtime-->>Agent: {ok, approved=false, rejectReason}
    end
    alt 授权成功且范围覆盖任务所需操作
        Agent->>Cron: 普通审批通过后调用 cron_toggle_job(job_id=job.id, enabled=true)
        Cron-->>Agent: job enabled
    else 授权拒绝/失败/超时或范围不足
        Note over Agent,Cron: job 保持 disabled，不得启用
    end
```

#### 阶段二：定时执行时校验

执行时，Agent 根据本次运行的目录将目标解析为具体绝对路径，例如 `/projects/2026-12-29/chat-30/work/1.txt`。授权模式中的 `**` 只用于匹配。

定时执行是否允许交互以当前请求的 `metadata.cron` 为准，与 Web 渠道或页面是否在线无关。定时执行不创建 A4P 审批路由、不注册授权申请工具，也不注入普通会话的授权申请提示；保留任务授权范围提示及 token 校验。用户随后在同一会话发送普通消息时恢复交互授权能力。

**企业版**在权限护栏启用时，单 Agent 和团队定时任务均接入权限规则判断：`allow` 直接放行，`deny` 直接拒绝。若同时开启 A4P，只有 `ask` 调用按任务 ID 查找绑定凭证；有效且匹配的调用继续执行，任务 ID 缺失、凭证缺失、过期、不匹配或校验异常时直接拒绝。未开启 A4P 时，`ask` 同样直接拒绝，不再等待交互审批，也不回退使用会话凭证。**个人版**定时任务默认不挂该护栏；开启 A4P 后才按上述规则接入。

```mermaid
sequenceDiagram
    participant Cron as Cron Scheduler
    participant Rail as PermissionInterruptRail
    participant Store as A4P cron token store
    participant Runtime as A4P Runtime
    participant Server as A4P Server
    participant Agent as LLM Agent

    Cron->>Agent: 触发 cron job(metadata.cron.job_id=job.id)
    Agent->>Rail: 调用权限规则判定为 ask 的工具
    Rail->>Runtime: find_valid_cron_intent_token(job.id, identity, action, params)
    Runtime->>Store: 查询 job.id 对应 token
    Store-->>Runtime: intent token / 无 token
    alt cron token 命中且 SDK 校验通过
        Runtime->>Server: verify_intent_token(token, expected)
        Server-->>Runtime: valid=True（含 action/params/agent/expireAt 校验）
        Runtime-->>Rail: approved=True
        Rail-->>Agent: 工具正常执行
    else 无有效 token 或校验失败
        Runtime-->>Rail: 无有效匹配 token / 校验异常
        Rail-->>Agent: 直接拒绝并返回 A4P_CRON_SCOPE_DENIED
        Note over Rail,Agent: 返回 job id、tool 和 scope/过期/身份排查方向，不生成审批卡片
    end
```

## 支持的操作

授权以具体工具和安全关键参数为边界，同一文件的读取、修改等操作分别授权。

| 能力 | 工具 | 授权约束 |
|---|---|---|
| 读取文件 | `read_file` | 文件路径 `file_path` |
| 新建或写入文件 | `write_file` | 文件路径 `file_path` |
| 修改文件 | `edit_file` | 文件路径 `file_path` |
| 浏览目录 | `list_files` | 目录 `path` |
| 搜索文件名 | `glob` | 搜索根目录 `path`，可递归 |
| 搜索文件内容 | `grep` | 文件或目录 `path`，可递归并返回正文片段 |
| 执行命令 | `bash`、`mcp_exec_command` | 命令 `command` |
| 创建终端 | `create_terminal` | 命令 `cmd` |
| 调用其他 Agent | `acp_chat` | 目标 `agent` |

### 文件和目录授权

普通会话仅在任务明确涉及子目录时申请递归范围。授权卡会标明包含子目录的操作。浏览目录、读取、新建或写入、修改各自独立授权，可在同一张卡上逐项确认。

| 工具与参数 | 授权示例 | 覆盖范围 |
|---|---|---|
| `list_files.path` | `/project` | 仅浏览指定目录 |
| `list_files.path` | `/project/**` | 浏览指定目录及所有子目录 |
| `read_file`、`write_file`、`edit_file` 的 `file_path` | `/project/a.md` 或 `/project/*.md` | 指定文件或该目录本层匹配的文件 |
| 同上 | `/project/**` | 指定目录及所有子目录中的文件 |
| 同上 | `/project/**/a.md` 或 `/project/**/*.md` | 指定目录及所有子目录中匹配文件名或模式的文件 |

例如，要求“汇总当前目录下的 Markdown 文件”时，若当前工作目录为 `/project`，Agent 可一次申请 `list_files` 的 `/project` 和 `read_file` 的 `/project/*.md`。如果没有匹配的文件，Agent 应告知结果，不自行扩大到父目录或同级目录。若明确要求包含子目录，可分别申请 `/project/**` 和 `/project/**/*.md`。获批后，Agent 直接使用具体路径执行，无需逐个文件重新申请。

递归范围的 `**` 前须为固定的绝对目录，不能使用文件系统根目录。禁止 `..` 路径段和通过符号链接越界。旧凭证不会自动获得递归权限，需要时请重新授权。文件名模式也可能匹配隐藏文件和授权有效期内新增的文件，确认前请核对目录和操作。

非递归写入和修改仍可使用相对文件路径。搜索工具 `glob` 和 `grep` 保持原有规则，授权时指定明确的搜索路径。批准浏览或文件名搜索不包含读取文件正文的权限。

`read_file`、`list_files`、`glob`、`grep` 在申请和执行时都要求显式绝对路径，不接受省略路径、相对路径、`~` 或 `..` 路径段。搜索关键词、结果数量等未列入授权约束的普通参数可以在获批范围内变化。

## 有效期与保存方式

| 授权类型 | 默认有效期 | 保存方式 |
|---|---|---|
| 会话授权 | 1 小时 | 当前服务进程内保存；重启服务或关闭 A4P 后不保留 |
| 定时任务授权 | 30 天 | 与具体任务绑定并持久化保存。个人版写入本地 `cron_intent_tokens.sqlite3`；企业版写入网关库 `a4p_cron_intent_token`，任意 AgentServer 都能读取 |

申请时可指定有效期，定时任务应覆盖计划执行的持续时间。用户确认等待时间为 3 分钟。

### 刷新页面后继续处理

等待授权时刷新页面，返回原会话后可以继续授权或拒绝。任务在后台结束后，页面会自动补齐历史中的执行结果和最终回复，无需再次发送任务。若同一会话已有新的任务正在执行，历史补齐会等待当前执行结束，避免覆盖实时回复。

## 设计取舍

- **仅采用意图授权**：A4P SDK 的逐次操作授权已有普通工具审批承接，不重复增加一套交互。
- **由系统管理凭证**：用户在 Web 卡片中确认，A4P SDK 负责签发和验证凭证，Agent 调用工具时无需手动携带凭证。
- **区分会话与定时任务**：会话允许随任务推进补充范围；定时任务需要提前准备完整范围，以适应无人值守执行。

## 使用边界

- A4P 与现有权限护栏协作：`allow` 直接放行且不校验 A4P token，`deny` 直接拒绝且不能被 token 覆盖，只有 `ask` 调用进入 A4P 校验。**企业版**关闭 A4P 时定时任务仍保留权限护栏，`ask` 改为直接拒绝；**个人版**关闭 A4P 时定时任务恢复默认不挂该护栏。关闭权限护栏时，A4P 不会单独启用该护栏。ACP、TUI、CLI 的权限行为不变。
- 对于 A4P 支持的工具，Web 会话本轮未申请会话授权且无匹配凭证时，仍可走普通审批。授权被拒绝或失败后，不要原样重复申请。不得改走普通审批绕过拒绝、失败或范围不匹配。定时任务授权与当前会话授权相互独立。
- 误将不支持的工具提交给 A4P 会返回 `A4P_ACTION_SCOPE_UNSUPPORTED`，不改变本轮已有的会话授权决定。这些工具在 Web 会话中仍走普通权限护栏。若未来执行依赖这类工具的 `ask` 审批，任务应保持禁用，因为无人值守时无法交互审批。
