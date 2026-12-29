# A4P Preauthorization

A4P preauthorization lets users approve a group of operations and their parameter scopes in one step before the Agent executes. Once the user approves, the system issues an authorization credential, and subsequent tool calls that match the approved scope pass verification automatically, reducing repeated approval prompts.

JiuwenSwarm provides this capability on top of the A4P SDK from the openJiuwen Agent Protocol. It currently supports **Web interactive sessions and cron jobs**.

## When to Use

- **Multi-step tasks**: When the Agent executes a complex task spanning multiple tools, it can request an A4P intent authorization. After the user approves the clearly specified tool calls once, subsequent matching calls are automatically allowed via the intent token, avoiding consecutive repeated approvals. If uncovered operations appear later, additional authorization can be requested.
- **Cron jobs**: When the Agent runs scheduled tasks unattended, it can request A4P intent authorization in advance. During execution, matching tool calls are automatically allowed without persistently setting the tool to `allow`, which would introduce security risks.

## Enabling and Using

The switch applies to the application and can be changed from Settings on a blank new conversation page. Approval cards load pending requests for the active conversation after it is created.

In the personal edition, Code and Deep sessions use the saved setting from the next turn onward. No service restart is required.

In the personal edition, A4P uses the permission profile you select for each single-agent Web session. Even if the global setting is **Full Access**, you can enable A4P and select **Default** for the current session without changing the global permission setting.

Enable it under **Settings → Experimental features → A4P Preauthorization**. It is off by default and only takes effect in the "default permission" mode. Smart Approval and Full Access do not inject A4P authorization guidance, expose the preauthorization tool, or use A4P tokens to approve calls. **In the enterprise edition**, the permission guardrail and A4P are independent: cron jobs enforce permission rules whenever the guardrail is enabled, and A4P only affects whether `ask` can pass via a cron intent token. **In the personal edition**, cron jobs still skip that permission rail by default and only mount it when A4P is enabled. You can also configure it in `config.yaml`:

```yaml
a4p:
  enabled: true
```

Session task workflow:

1. Describe the task to the Agent, specifying the files, directories, or operation targets involved.
2. The Agent requests preauthorization only for tools that A4P supports. The card shows the reason, tools, and parameter scopes. The Agent calls other tools directly under the ordinary permission guardrail.
3. The user can approve all or selected operations, or reject the request; unselected operations do not gain authorization from this confirmation.
4. After approval, the Agent continues execution, and subsequent matching calls are verified automatically.

Cron job workflow:

1. Describe the task to the Agent, specifying the schedule, recurrence, duration, and operation targets.
2. The Agent creates a disabled cron job and uses the returned job ID as `cronJobId` to request A4P authorization for all operations needed in future runs.
3. You can approve all or selected operations or reject the request. Only after all future operations are approved does the Agent proceed to enable the job under ordinary session permissions. With partial approval, the job stays disabled and the response omits the activation `nextAction`.
4. When the cron job runs, the permission rules are evaluated first: `allow` passes directly, `deny` is rejected directly, and `ask` automatically looks up the authorization bound to the job and verifies the tool call, without popping up an interactive approval card.

## Authorization Flow

The following flows assume the permission rule evaluates to `ask`. They omit the direct `allow` and `deny` branches.

### Session Preauthorization

#### Stage 1: Request and confirm authorization

The Agent requests authorization for the currently known operation scope. After the user confirms in the Web card, the A4P Server issues a credential, which the Runtime saves into the current session; rejection or timeout returns a failure reason. Session requests first preflight concrete actions against the installed session permission rail. Actions allowed by current policy or covered by valid session tokens do not require a new approval card. Explicitly denied actions return `A4P_ACTION_POLICY_DENIED` without opening a card, so the Agent must revise its plan. Pattern scopes, unavailable rails, and failed preflight remain in the approval request; authorization patterns are never checked as literal invocations.

The Agent-facing response contains three action lists:

- `permittedActions`: the union of policy-allowed, existing-token-covered, and newly approved actions.
- `unapprovedActions`: actions still lacking authorization, including unselected, rejected, failed, or not-yet-requested actions when policy denial blocks the request.
- `deniedActions`: actions explicitly prohibited by current policy, which A4P approval cannot override.

Of the actions submitted to A4P, the Agent may only attempt those in `permittedActions`. When all actions already satisfy permissions, the result is `ok=true`, `authorizationRequired=false`, and `approved=false`, without issuing a new token. Preflight reflects the state at check time. Execution always rechecks policy and token coverage using actual arguments. Cron requests retain their complete future scope and are not filtered using interactive session permissions or tokens. SDK, Runtime, and Web card authorization protocol fields remain unchanged.


```mermaid
sequenceDiagram
    participant Agent as LLM
    participant Tool as Intent Authorization Tool
    participant Runtime as JiuwenSwarm A4P Runtime
    participant Server as A4P Server
    participant Front as Web Frontend
    participant User as User

    Agent->>Tool: actions=[{name, params}]
    Tool->>Runtime: request_intent_authorization(session_id, identity, actions)
    Runtime->>Server: prepare_intent_authorization(...)
    Server-->>Runtime: mandate + signingOptions
    Runtime->>Runtime: Verify Server signature and trust chain of the mandate
    Runtime->>Front: push a4p.authorization_request
    Front->>User: Show A4P intent authorization card
    User->>Front: Approve / Reject
    Front->>Runtime: complete(requestId, session_id) / reject
    alt User approves
        Runtime->>Runtime: SDK approve_user_mandate builds local user consent object
        Runtime->>Server: complete_intent_authorization(signedMandate)
        Server-->>Runtime: intent token
        Runtime->>Runtime: Store into current session token pool
        Runtime-->>Agent: {ok, approved, token digest}
    else User rejects or timeout
        Runtime-->>Agent: {ok, approved=false, rejectReason}
    end
```

#### Stage 2: Verification at tool-call time

The system automatically looks up the current session's credentials and verifies identity, validity period, and operation parameters. When new operations exceed the approved scope, additional authorization is required.

```mermaid
sequenceDiagram
    participant Agent as LLM Agent
    participant Rail as PermissionInterruptRail
    participant Runtime as A4P Runtime
    participant Server as A4P Server
    participant Front as Web Frontend
    participant User as User

    Agent->>Rail: call write_file(file_path, content)
    Note over Agent,Rail: token is transparent to the Agent, associated via session_id
    Rail->>Runtime: find matching intent token(session_id, action, params)
    Runtime->>Server: verify_intent_token(token, expected)
    alt token matched and valid=True
        Server-->>Runtime: valid=True
        Runtime-->>Rail: approved=True
        Rail-->>Agent: tool executes normally
    else No valid token and no session authorization request this turn
        Runtime-->>Rail: no matching token
        Rail->>Front: fall back to existing tool guardrail permission interrupt
        Front->>User: show regular tool approval card
        User-->>Front: approve/reject
        Front-->>Rail: return result
        Rail-->>Agent: allow or reject
    else No valid token after session authorization rejection, failure or scope mismatch this turn
        Runtime-->>Rail: authorization status and failure reason
        Rail-->>Agent: reject directly with A4P error
    end
```

### Cron Job Preauthorization

#### Stage 1: Create the job and authorize in advance

Suppose you schedule a job to write `11` to `1.txt` with all tools set to `ask`. First, approve `cron_create_job(enabled=false)` through ordinary tool approval. The Agent then uses `cronJobId` to request authorization for future `write_file` calls targeting `1.txt`. The system persists the credential for that job. After approval, the Agent requests ordinary tool approval for `cron_toggle_job` to enable the job. Neither creation nor activation goes through A4P. If you decline activation, the job stays disabled.

**You can also authorize an existing job from a new session.** If you only know the name, the Agent uses `cron_list_jobs` to find the ID, then calls `cron_get_job` to check the target job’s mode and project binding. For new jobs, the Agent uses the job details returned at creation. Make sure the job is disabled before authorization.

A single-agent job without a project can run in a different directory each time. If you specify only `1.txt`, the Agent can use `runtime.paths.projectless_tasks_root` to request a recursive scope for `write_file` or `edit_file`. This directory covers projectless tasks across sessions. It remains available even if you authorize the job from a different project. The separate `task_root` field describes a single session. For example, with a root of `/projects`, the Agent can submit `/projects/**/1.txt`. **Approval lets the job perform the selected operation on files named `1.txt` in other sessions under that root.** The backend never expands `1.txt` into a recursive grant automatically.

To restrict access to one fixed file, provide its absolute path. For a job bound to a project, the Agent uses that project's directory. If the directory is unknown, the Agent should ask you to confirm the location before proceeding.

```mermaid
sequenceDiagram
    participant Agent as LLM Agent
    participant Cron as Cron tools
    participant Tool as Intent Authorization Tool
    participant Runtime as A4P Runtime
    participant Server as A4P Server
    participant Front as Web Frontend
    participant User as User
    participant Store as A4P cron token store

    Agent->>Cron: Call cron_create_job(..., enabled=false) after ordinary approval
    Cron-->>Agent: job.id
    Agent->>Tool: request_a4p_intent_authorization(cronJobId=job.id, actions=...)
    Tool->>Runtime: request_intent_authorization(session_id, identity, actions, cron_job_id)
    Runtime->>Server: prepare_intent_authorization(...)
    Server-->>Runtime: mandate + signingOptions
    Runtime->>Front: push a4p.authorization_request
    Front->>User: show A4P intent authorization card
    User->>Front: Approve / Reject
    Front->>Runtime: a4p.authorization.complete / reject
    alt User approves
        Runtime->>Server: complete_intent_authorization(signedMandate)
        Server-->>Runtime: intent token
        Runtime->>Store: persist job.id -> intentToken
        Runtime-->>Agent: {ok, approved, token digest}
    else User rejects or timeout
        Runtime-->>Agent: {ok, approved=false, rejectReason}
    end
    alt Authorization succeeded and scope covers the job's operations
        Agent->>Cron: Call cron_toggle_job(job_id=job.id, enabled=true) after ordinary approval
        Cron-->>Agent: job enabled
    else Authorization rejected/failed/timed out or scope insufficient
        Note over Agent,Cron: job stays disabled and must not be enabled
    end
```

#### Stage 2: Verification at scheduled execution

At execution time, the Agent resolves the target to a concrete absolute path in the current workspace, such as `/projects/2026-12-29/chat-30/work/1.txt`. The `**` wildcard is only for scope matching.

The current request’s `metadata.cron` identifies unattended execution, regardless of the Web channel or whether a browser is connected. Cron runs do not create an A4P authorizer route, expose the authorization request tool, or inject ordinary session authorization guidance. They retain the cron scope guidance and token verification. A later ordinary user message in the same session can use interactive authorization again.

**Enterprise edition:** when the permission guardrail is active, both single-Agent and team cron jobs go through permission rule evaluation: `allow` passes directly, `deny` is rejected directly. If A4P is also enabled, only `ask` calls look up the credential bound to the job ID; valid and matching calls continue, while a missing job ID, missing/expired/mismatched credential, or verification failure rejects the call. Without A4P, `ask` is likewise rejected directly — no interactive approval is awaited, and session credentials are not used as a fallback. **Personal edition:** cron still skips that rail by default and only follows the above rules when A4P is enabled.

```mermaid
sequenceDiagram
    participant Cron as Cron Scheduler
    participant Rail as PermissionInterruptRail
    participant Store as A4P cron token store
    participant Runtime as A4P Runtime
    participant Server as A4P Server
    participant Agent as LLM Agent

    Cron->>Agent: trigger cron job(metadata.cron.job_id=job.id)
    Agent->>Rail: call a tool whose permission rule evaluates to ask
    Rail->>Runtime: find_valid_cron_intent_token(job.id, identity, action, params)
    Runtime->>Store: query token for job.id
    Store-->>Runtime: intent token / no token
    alt cron token matched and SDK verification passes
        Runtime->>Server: verify_intent_token(token, expected)
        Server-->>Runtime: valid=True (including action/params/agent/expireAt checks)
        Runtime-->>Rail: approved=True
        Rail-->>Agent: tool executes normally
    else No valid token or verification failed
        Runtime-->>Rail: no valid matching token / verification error
        Rail-->>Agent: reject directly with A4P_CRON_SCOPE_DENIED
        Note over Rail,Agent: returns job id, tool, and scope/expiry/identity troubleshooting hints. No approval card is generated
    end
```

## Supported Operations

Authorization is bounded by the specific tool and security-critical parameters; reading and modifying the same file are authorized separately.

| Capability | Tool | Authorization constraint |
|---|---|---|
| Read a file | `read_file` | file path `file_path` |
| Create or write a file | `write_file` | file path `file_path` |
| Modify a file | `edit_file` | file path `file_path` |
| Browse a directory | `list_files` | directory `path` |
| Search file names | `glob` | search root `path`, recursive |
| Search file contents | `grep` | file or directory `path`, recursive, returns content snippets |
| Run a command | `bash`, `mcp_exec_command` | command `command` |
| Create a terminal | `create_terminal` | command `cmd` |
| Call another Agent | `acp_chat` | target `agent` |

### File and directory authorization

In interactive sessions, request recursive access only when the task explicitly includes subdirectories. The approval card identifies operations that include subdirectories. Browsing, reading, writing, and editing require separate grants. You can review them together on one card.

| Tool and parameter | Example scope | What it covers |
|---|---|---|
| `list_files.path` | `/project` | Browse the specified directory only |
| `list_files.path` | `/project/**` | Browse the specified directory and all subdirectories |
| `file_path` for `read_file`, `write_file`, or `edit_file` | `/project/a.md` or `/project/*.md` | The specified file or matching files directly under the directory |
| Same file tools | `/project/**` | Files in the specified directory and all subdirectories |
| Same file tools | `/project/**/a.md` or `/project/**/*.md` | Files matching the name or pattern in the specified directory and all subdirectories |

For example, if the working directory is `/project` and you ask for a summary of Markdown files in the current directory, the Agent can request `list_files` for `/project` and `read_file` for `/project/*.md` together. If no files match, the Agent should report this result without exploring parent or sibling directories. If you explicitly include subdirectories, the corresponding scopes are `/project/**` and `/project/**/*.md`. After approval, the Agent uses concrete paths without requesting approval for each file.

The directory before `**` must be a fixed absolute path below the filesystem root. Paths containing `..` segments or symlinks that lead outside the approved directory are disallowed. Existing grants do not gain recursive access automatically. Request a new grant if needed. File patterns can also match hidden files and files created during the grant's lifetime, so review the directory and operation before approving.

Nonrecursive writes and edits still support relative file paths. Search tools `glob` and `grep` continue to require explicit search paths. Approval to browse or search file names does not grant permission to read file contents.

`read_file`, `list_files`, `glob`, and `grep` require explicit absolute paths both when requesting and when executing; omitted paths, relative paths, `~`, or `..` path segments are not accepted. Ordinary parameters not listed as authorization constraints, such as search keywords and result limits, may vary within the approved scope.

## Validity and Storage

| Authorization type | Default validity | Storage |
|---|---|---|
| Session authorization | 1 hour | Kept in the current service process; not retained after service restart or disabling A4P |
| Cron job authorization | 30 days | Bound to the specific job and persisted. Personal edition writes local `cron_intent_tokens.sqlite3`; enterprise edition writes Gateway table `a4p_cron_intent_token` so any AgentServer can read it |

A validity period can be specified when requesting; cron jobs should cover the planned execution duration. The user confirmation wait time is 3 minutes.

### Continuing After a Page Refresh

If you refresh while authorization is pending, return to the original session to approve or reject it. Once the background task finishes, the page automatically reloads its execution results and final reply from history; you do not need to submit the task again. If a newer task is running in the same session, history reconciliation waits until that execution finishes to preserve its live reply.

## Design Trade-offs

- **Intent authorization only**: Per-operation authorization in the A4P SDK is already covered by the regular tool approval flow, so no duplicate interaction is added.
- **System-managed credentials**: The user confirms in the Web card; the A4P SDK issues and verifies credentials, and the Agent does not need to carry credentials manually when calling tools.
- **Sessions vs. cron jobs**: Sessions allow the scope to grow as the task progresses; cron jobs require the complete scope prepared in advance for unattended execution.

## Usage Boundaries

- A4P cooperates with the existing permission guardrail: `allow` passes without verifying an A4P token, `deny` is rejected and cannot be overridden by a token, and only `ask` calls go through A4P verification. **Enterprise:** when A4P is disabled, cron still keeps the permission guardrail and rejects `ask` directly. **Personal:** when A4P is disabled, cron restores the default of skipping that rail. When the permission guardrail is disabled, A4P does not enable it on its own. ACP, TUI, and CLI permission behavior is unchanged.
- For A4P-supported tools, ordinary Web approval remains available when no session authorization was requested this turn and no matching credential exists. Do not repeat an unchanged request after rejection or failure. Do not use ordinary approval to bypass rejection, failure, or a scope mismatch. Cron authorization is independent of session authorization.
- Submitting an unsupported tool returns `A4P_ACTION_SCOPE_UNSUPPORTED` and preserves existing session authorization decisions for the turn. These tools still follow ordinary Web session permissions. If future runs depend on `ask` approval for such a tool, keep the job disabled because unattended runs cannot request interactive approval.
