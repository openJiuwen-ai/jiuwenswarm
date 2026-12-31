# Smart Approval

Smart Approval reduces repetitive permission prompts for tool use in single-agent sessions and supported Team sessions. It first applies your existing permission rules, then reviews eligible tool requests in the context of the current task. For each request, it can:

- allow it once;
- deny it; or
- ask you to decide.

Smart Approval never grants lasting access to a tool and cannot override an explicit `deny` rule.

A denied tool call does not run. If the agent can remove the unsafe part within your existing instructions, it can propose a narrower action. Each new call goes through the permission checks again. Changing tools does not authorize the same denied action. If you asked to confirm first, the agent must still wait.

## Where it applies

| Scenario | Smart Approval | Notes |
| --- | --- | --- |
| Web, single-agent Work mode | Supported | This is the primary supported experience. |
| Single-agent Code normal and Code plan | Supported | Root agent only. Plan write restrictions and plan approval remain effective; subagents do not inherit Smart Approval. |
| Personal Web, native Work/Code normal Team | New sessions | Autonomous Teams with an in-process native Leader and native teammates. Mixed Teams use their existing permission profiles. |
| Scheduled, Plan/Design, external or distributed Team; clusters | Not supported | Start a supported session before selecting Smart Approval. |

At Team startup, the server evaluates the final Team specification, including scheduling, runtime placement, roster, and available capabilities. The draft picker saves your preferred profile. If the final specification is ineligible, the Team starts with ordinary approval and a notice, with its configured capabilities intact. The approval mode set at startup applies to the first tool call.

“Not supported” refers only to Smart Approval; the underlying mode remains available.

Each Smart Approval session is bound to one primary project or workspace. Start a new session before switching to a different directory.

## How it differs from other permission profiles

The permission menu next to the Web message box offers these profiles:

| Profile | Behavior |
| --- | --- |
| **Default** | Applies your existing tool and path rules to allow, ask, or deny. A Permission card appears when confirmation is required. |
| **Smart Approval** | Applies your existing rules and reviews eligible requests in the context of your task. It asks you whenever your judgment is needed. |
| **Full Access** | Disables the tool-permission boundary, allowing tools to run without approval. This carries significantly more risk and is not Smart Approval. |

### When permission profile changes take effect in the WebUI

- **Single agent**. A profile change applies on the next conversation turn.
- **New personal Work/Code Team in normal mode**. Choose Default, Smart Approval, or Full Access before sending the first message. Full Access requires confirmation. The server determines Smart Approval eligibility from the final Team specification.
- **Existing Team**. The picker stays visible after the first message. Its label shows the profile this browser recorded when the conversation was created. All three options are disabled, even when the Team is idle. Sessions without a saved choice show **Profile not recorded**. To choose a different profile, start a new Team in normal mode. The picker is also read-only for Plan and scheduled Teams.

Team permission cards identify the member, show the tool parameters, and offer **Allow once** and **Reject**. Smart Approval uses your answer to the specific card. A Leader's message or approval tool call cannot authorize a teammate's Smart Approval request. New user messages update the shared task intent and invalidate earlier approvals that no longer match it.

Members sharing a workspace can use evidence of completed native file writes in that workspace. For supported local foreground Bash calls, Smart Approval can analyze explicit paths with an empty environment overlay or with only the platform-generated Git identity. Other custom overlays retain partial path evidence.

Smart Approval also works without JiuwenBox. Local execution uses the same approval logic; it does not add a Team-specific requirement for human approval. When JiuwenBox is enabled, its existing protection against falling back to host execution remains effective. Pausing expires outstanding cards. A new message can resume the same Team in the running server. After a worker restart, send a new message to continue the same native Smart Team. Coordination tools keep their fast path. Calls that need the earlier user intent require a new approval card because the recovered context can omit later instructions.

With Smart Approval, native Team setup, member registration (including installed native experts), task creation, viewing, claiming and verification, and normal teammate shutdown use the fast path by default. The fast path also covers named in-team messages, title or description edits and standalone additions of prerequisites to a single task, expert catalog queries, workspace lock listings and local file history, and listing, reading, or cancelling the Leader’s own background tasks. For local team workspaces, the default fast path also lets a member request a lock or release their own lock using a relative key or an absolute key within the current team workspace. Conflicts return to the member. Explicit approval rules still apply. A lock grants no file access. Forced shutdown, broadcasts, and task cancellation from the team board follow the regular approval policy. When any member runs Bash or writes a file, Smart Approval evaluates that tool call separately against its permissions and the user’s task.

In a running Team, a confirmed answer closes only the card it belongs to. If delivery is explicitly rejected and the original card is still pending, the card stays open.

Exception: delegating a task to the desktop automation subagent `cua_agent` shows a confirmation card under every profile, including Full Access, unless `react.subagents.cua_agent.require_approval` is `false`. See [Desktop Automation](DesktopAutomation.md).

## How to use it

### Enable it in the WebUI

1. Open a single-agent Work/Code session, or select a new supported Work/Code normal Team conversation.
2. Open the permission menu next to the message box.
3. Choose **Smart Approval**.
4. Send your next message to continue.

When Smart Approval needs your judgment, JiuwenSwarm displays the standard Permission card. You can allow the request once, deny it, or use an existing option such as remembering your decision for the session.

Remember options apply to single-agent sessions. Team cards retain the original card's available **Allow once** and **Reject** actions. Team and single-agent cards use the same bounded, redacted preview; truncation or redaction does not remove an available approval action. Your answer remains bound to the complete original call stored by the server.

**Reject** and **Allow once** apply only to the current tool call. A new call with the same tool and arguments in the same session is evaluated against the current rules and shows another card if human approval is still required. **Remember permanently** and **Remember for this session** reuse allow rules within their existing scopes and cannot override an explicit `deny`.

If an approved command cannot be represented by a safe reusable rule, as with some complex shell commands, the current invocation can still be allowed without remembering the permission. The approval reason explains this outcome, and future calls follow the current permission rules. Approval invalidation caused by changed arguments, scope, or effective policy still rejects execution.

### Enable it in configuration

By default, the configuration file is `~/.jiuwenswarm/config/config.yaml`. If `JIUWENSWARM_CONFIG_DIR` is set, use the `config.yaml` file in that directory instead.

Minimal configuration:

```yaml
permissions:
  enabled: true
  mode: auto
```

To switch back to the Default profile:

```yaml
permissions:
  enabled: true
  mode: manual
```

`permissions.mode` sets the runtime profile to `manual` or `auto`. Do not confuse it with `permissions.permission_mode`, described below.

## Settings that affect Smart Approval

Smart Approval works within your existing tool-permission boundary. The following settings directly affect its decisions.

### Tool and argument rules

```yaml
permissions:
  schema: tiered_policy
  permission_mode: normal
  defaults:
    "*": ask
  tools:
    bash: ask
    write_file: allow
  rules:
    - id: deny-dangerous-command
      tools: [bash]
      pattern: "rm *"
      action: deny
```

- `permissions.tools` sets the `allow`, `ask`, or `deny` action for each tool.
- `permissions.rules` defines more specific rules based on commands, paths, or arguments.
- `permissions.defaults` provides the fallback action when no other rule matches.
- `permissions.permission_mode` accepts `normal` or `strict` and controls how severity maps to actions for rules without an explicit `action`.
- `permissions.package_builtin_rules` controls whether to load the security rules bundled with agent-core. It defaults to enabled and can only be set in the Global/host configuration; User and Session settings cannot override it.

An explicit `deny` always takes precedence. Smart Approval does not treat a broad default `allow` as unrestricted access; high-risk or highly flexible tools may still require additional review or your confirmation.

### Path and workspace rules

```yaml
permissions:
  file_guard:
    enabled: true
    defaults:
      read: ask
      write: ask
      exec: ask
    workspace:
      read: allow
      write: allow
      exec: ask
    paths:
      - path: "/data/shared"
        read: allow
        write: ask
        exec: deny
```

- `file_guard` controls read, write, and execute access to the workspace, trusted directories, and external paths.
- More specific path-level `ask` and `deny` rules still restrict Smart Approval.
- `external_directory` is kept for backward compatibility. Use `file_guard` for new configurations.
- Directories added through `/add-dir` remain subject to the existing path rules.

### Remembered approvals and channel rules

- `permissions.approval_overrides` and decisions remembered for the session may reduce later prompts within their existing scope, but they cannot override an explicit `deny`.
- `permissions.owner_scopes` continues to scope tool access by channel and user. It does not expand the supported Team execution modes.

### AutoReviewer options

Most users can leave these options unchanged:

```yaml
permissions:
  auto:
    intent_max_turn_chars: 16000
    intent_max_total_chars: 48000
    reviewer_timeout_ms: 200000
    reviewer_output_format: json_object
    persistent_audit_enabled: false
    bounded_write_max_files: 3
    bounded_write_excluded_paths: []
```

| Setting | Effect |
| --- | --- |
| `intent_max_turn_chars` | Maximum characters per trusted user turn. Defaults to 16,000 and cannot exceed it. |
| `intent_max_total_chars` | Maximum characters across up to 20 trusted turns. Defaults to 48,000 and cannot exceed it. |
| `reviewer_timeout_ms` | Timeout for a single review in milliseconds. Defaults to 200,000 (200 seconds). A timeout sends the request to manual review. Existing explicit values still apply. |
| `reviewer_output_format` | `json_object` (default) requests JSON mode on the built-in OpenAI-compatible Chat transport. Use `prompt` to disable this default. Explicit model formats and other protocols are unaffected. |
| `persistent_audit_enabled` | Defaults to `false`. Set to `true` to also write redacted approval records to `permission_audit/auto_permission.jsonl` under the data root. |
| `bounded_write_max_files` | Maximum number of files eligible for automatic approval in one `send_file_to_user` request. Counts distinct normalized paths. Use a positive integer. Defaults to 3. |
| `bounded_write_excluded_paths` | Additional paths excluded from automatic delivery. The default `[]` keeps all built-in protections. Use absolute paths or relative path segments. Glob patterns are not expanded. |

Both character limits are optional. To tighten automatic review, specify positive integers within the limits above. Invalid values fall back to the corresponding default. The host counts Unicode code points and includes questions, options and answers in structured clarifications. Lower limits preserve stored turns and route over-budget review requests directly to a person.

Required evidence has a separate 64 KiB budget. The JSON containing complete tool arguments, trusted turns and other required evidence such as team identity must fit in UTF-8 both before and after redaction. A long script can still trigger manual review even when the instructions fit.

AutoReviewer may make one additional call to the configured model service. If the service is unavailable, times out or returns an invalid response, the system sends the request to manual review or denies it.

If a request exceeds the file limit or includes any excluded path, the entire batch requires manual review or is denied, even if the model recommends approval. For example, `file_guard` can allow reads of `private/report.pdf` while `bounded_write_excluded_paths: ["private"]` prevents automatic delivery of that file. Neither `bounded_write_*` option restricts ordinary file writes. Use `permissions.file_guard` to control read, write and execute access.

For Web file delivery, the Reviewer receives the requested recipient scope. An omitted target or Web-only target means the current session user. Explicit alternate targets remain subject to authorization checks. A delivery request does not establish that the file was sent.

Persistent auditing is off by default and uses a separate file from `permissions.log`. If the next complete line, including its newline, would exceed 20 MiB, the writer rotates the file before appending. It keeps up to 20 backups, from `auto_permission.jsonl.1` (newest) to `.20` (oldest). The active file and backups total at most 420 MiB. Avoid external rotation and leave the shared `.lock` file in place.

On Linux, new logs and lock files are owner-only (`0600`). Backups retain the original private permissions. Only private Linux files can associate a redacted model recommendation with the Host decision using the same invocation ID. The recommendation stays in the local audit. Other platforms record only standard fields. Existing shared files receive only standard fields until rotation would be required, at which point writing stops.

On Windows, the process user must own the data root, audit directory, logs and lock file. The local Administrators group can also own them if it is the process token’s default owner. Limit access to the process user, SYSTEM and local administrators. The writer accepts `OWNER RIGHTS` after verifying ownership.

Oversized files, incomplete final lines, unsafe permissions and write failures trigger rate-limited warnings. Missed records are not backfilled. Approval decisions and standard permission logging are unaffected. To recover, stop all writers, check ownership and permissions on the data root and audit directory, move affected files to a separate restricted directory, then restart the writers and verify that new records appear.

JSON mode constrains response syntax, not the correctness of the approval decision. An unsupported format or invalid response uses the existing manual-review fallback without retrying. The Reviewer must supply a valid outcome, reason code, and rationale. Host discards fields outside the Reviewer contract and still applies the allowed-outcome and approval checks.

The reviewer returns only `outcome`, `reason_code`, and `rationale`. Manual display details are derived by the existing Host path; complete legacy manual details remain accepted. The generated `confidence` score is no longer requested or used as a threshold: an otherwise valid low-score allow can now allow, and a low-score deny retains its reason. Legacy `confidence` response values and `reviewer_min_confidence` configuration are ignored. JSON syntax, allowed outcomes, explicit manual/deny reasons, and final Host validation remain enforced.

Validated approval reasons are preserved in full, without masking paths or secret values or truncating the text, and displayed as plain text. Session history and denial feedback that share these fields also retain the complete reason. Audit records continue to use their existing independent redaction rules.

Sensitive information is redacted on a best effort basis before review; coverage is not guaranteed. Redaction limitations or markers alone do not force human review. The reviewer still evaluates the concrete action, authorization and remaining risks. Verified Team member and recipient context helps distinguish member-local instructions from global restrictions; shared user instructions remain visible. This context does not grant permission.

A delegated goal can cover related setup, implementation, verification, and cleanup steps with narrow scope and proportionate risk. Explicit confirmation requirements still apply. Smart Approval assesses the command, arguments, working directory and visible effects. Missing script contents alone do not require human review. Routine project edits and cleanup can support a task. Process ownership, destructive scope and sensitive transfers still require separate checks.

In Team Code without a bound project, members have separate working directories and share a deliverables directory. The SDK workspace holds private member data. Displayed paths do not expand file permissions.

Team reviews may include the current assignment title and body for relevance only. Task descriptions cannot grant permission. After best-effort redaction, the body is limited to 4,096 UTF-8 bytes. Longer bodies retain a prefix ending at a complete code point and carry a truncation flag.

Complete normalized call arguments, trusted user intent and Host reviewer context share a 64 KiB UTF-8 JSON budget, checked before and after secret-value redaction. Optional task context uses only the remaining space. The body can be shortened further or optional fields omitted. If required evidence alone exceeds the budget, human review is still required. This budget does not increase the retained intent window; longer accepted requests can add model cost and latency.

## What you will see

- Approved automatically: the tool runs, and the interface displays a Smart Approval badge or reason.
- Needs your input: the standard Permission card asks you to decide.
- Denied: the tool does not run, and the interface displays the reason.
- Multiple pending requests: Permission cards appear one at a time, in order. There is no **Allow all** action.

## Known display limitation

For tasks with multiple subagents, the Web todo panel may show only one item as running while the rest remain pending, even when several subagents are running in parallel. This is a pre-existing status-display issue. Smart Approval does not serialize subagents or extend its authority to them.

## Safety recommendations

- Use Smart Approval instead of leaving Full Access enabled just to avoid prompts.
- Keep `ask` or `deny` rules for shell commands, external paths, and sensitive files.
- Use `file_guard` to define workspace and external-directory boundaries.
- After changing a rule, verify it in a new conversation turn. Start a new session when switching workspaces.
- Periodically review remembered decisions and `approval_overrides`.

For related settings, see [Tool Permissions & Security](ToolPermissionsSecurity.md) and [Configuration](Configuration.md).
