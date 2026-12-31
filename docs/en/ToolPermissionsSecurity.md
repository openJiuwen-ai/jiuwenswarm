# Tool Permissions & Security

This document explains how JiuwenSwarm **tool call permissions** (`allow` / `ask` / `deny`) take effect, how they relate to **workspace-external paths**, **built-in security rules**, **user approval persistence**, and what the **CLI `/add-dir`** command changes in configuration.

The main configuration file is typically `~/.jiuwenswarm/config/config.yaml`; you can override this via the `JIUWENSWARM_CONFIG_DIR` environment variable (consistent with [Configuration](Configuration.md)).

---

## 1. Overview

**Windows administrator consent (UAC):** Allowing a tool in the app does not grant Windows
administrator rights. Check the target first. Group only related changes explicitly authorized
by the user. The local shell limits recognized elevated launches to one per request.
Confirm only in the Windows dialog, never by sharing a password in chat. Stop on cancellation.
If the result is uncertain, check the target read-only instead of retrying via other tools,
registry edits or scheduled tasks. Each new request requires its own authorization.

| Capability | Description |
|-----------|-------------|
| **Three-tier actions** | `allow` executes directly; `ask` requires user confirmation (Web/CLI, etc.); `deny` rejects. |
| **Master switch** | `permissions.enabled`; when disabled, the engine returns `allow` for all tool calls (still recommended to keep enabled in production). |
| **Policy mode** | When `permissions.schema: tiered_policy` (and compatible aliases), **tiered policy** is enabled; otherwise, legacy tool-level matching is used. |
| **Channels subject to checks** | Only when `channel_id` belongs to the engine's约定 set (`web` / `acp` / `cli`, etc.) are tool permission checks performed; others may skip. |

In a Web chat with manual approval enabled, a general-purpose subagent sends tool approval requests to the active parent chat. The subagent waits for each answer and checks the current permissions before executing an approved call. If the parent cannot display the request or the approval times out, the tool call is declined. When the parent turn ends, it withdraws its outstanding approval cards and cancels its queued approval requests.

In digital persona and group chat scenarios, `ask` may be downgraded to `deny` — see [Channels](Channels.md) for `owner_scopes` details.

---

## 2. Tiered Policy Resolution — How a Tool Call Gets Its Level

This corresponds to `evaluate_tiered_policy()` in the `openjiuwen` harness SDK. Parameters are the current `tool_name` and `tool_args` (e.g. bash `command`, file-read `path`, etc.). The tiered policy engine is part of the `openjiuwen.harness.security` module shipped with the harness SDK.

### 2.1 Setup: `permission_mode` and `severity`

- `permissions.permission_mode`: `normal` (default) or `strict`.
- If a parameter-level rule (built-in or user) specifies an explicit **`action: allow|ask|deny`**, that action is used **directly** — `severity` is not consulted.
- Without an explicit `action`, **`severity`** is mapped to an action based on `permission_mode`:

| severity | normal mode | strict mode |
|----------|-------------|-------------|
| LOW | allow | allow |
| MEDIUM | allow | **ask** |
| HIGH | **ask** | **ask** |
| CRITICAL | **ask** | **deny** |

Unknown `severity` is treated as **HIGH**.

### 2.2 How Parameter-Level Rules "Match"

- A rule must list the current **`tool_name`**, **or** list the category token **`shell`** while the tool is in the host-injected `permissions.categories.shell` list. All names on one rule must belong to the **same category** (shell / path / network); mixed lists such as `[shell, read_file]` are skipped.
- **Shell category**: `pattern` matches the full `command` / `cmd` string (supports glob and `re:` regex). Package builtin command rules use `tools: [shell]` and hit every name compose injects (`bash`, `cmd`, `powershell`, `mcp_exec_command`, `create_terminal`). User rules may still name concrete tools.
- **Grep is not a command channel**: it builds a quoted `rg`/`grep` line for `execute_cmd`, but it is not in `categories.shell` and is not command-matched.
- **Path category**: `pattern` matches path-like strings extracted from `tool_args` (common key names + path-like values); `re:` patterns normalize `\` → `/` before matching.
- **Network category**: Currently not matched by parameter rules per product design (see code comments).
- Local `execute_cmd` / `mcp_exec_command` **no longer** hard-block overlapping items such as `rm -rf` or `shutdown` at the execution layer (Engine ASK/DENY owns those). Product self-protect still blocks `pkill`/`killall`/`kill` targeting `jiuwenswarm` / `jiuwenclaw`.
- A single call can **match multiple** parameter rules; the **strictest** result wins (see §2.4).

### 2.3 `evaluate_tiered_policy` Step-by-Step (Core Logic)

1. **Whole-tool baseline** `_baseline_level`: reads `permissions.tools.<tool_name>`.
   - If **`deny`**: **immediately return DENY** — no parameter rules, overrides, or defaults are consulted.
   - If `allow` / `ask` / unconfigured: noted for later use when no parameter-level match occurs.

2. **Collect built-in parameter rule hits** `builtin_hits` (from `builtin_rules.yaml` via `get_builtin_security_rules()`).
   - If **any** hit is **DENY**: **immediately return** (finalized from built-in hits only; built-in **DENY takes precedence over same-level other results**).

3. **Collect user parameter rule hits** `user_hits` (from `permissions.rules`).
   - If **any** hit is **DENY**: **immediately return** (user parameter-level **DENY takes effect at this stage**).
   - Note: this happens **before** `approval_overrides`, so a user rule `deny` can block an override that would otherwise match (the override is never evaluated).

4. **`approval_overrides`** (only `action: allow` entries participate):
   - If **at least one** matches the current `tool_name` + `tool_args`: **immediately return ALLOW**, with `matched_rule` prefixed `tiered_policy:approval_overrides:...`.
   - Does **NOT** override step 2's built-in DENY (never reached). Does **NOT** override step 3's user parameter DENY.

5. **If not returned by override**: if **`builtin_hits` is non-empty**, **`_finalize_hits(builtin_hits)` is returned** — **`user_hits` are NOT used** for final level merging.
   - Meaning: if built-in has any parameter-level hit (and no deny or override has triggered), **only built-in hits determine the result**; user `rules` hits on the same call do not participate in cross-layer "strictest" merging.

6. **If `builtin_hits` is empty** and **`user_hits` is non-empty**: `_finalize_hits(user_hits)` is returned.

7. **If no parameter-level matches at all**: if the tool baseline **`bl` is configured** (`allow`/`ask`), return that level and `tools.<name>`.

8. Otherwise, if **`defaults."*"`** exists, parse it as a level and return.

9. Otherwise return **ASK** with `matched_rule` = `tiered_policy:fallback(no_config)` (the engine may treat this as "no configuration").

`_finalize_hits`: if the hit list contains **DENY**, result is **DENY**; otherwise, take the **strictest** of `allow/ask` hits (strictness order: `deny > ask > allow`).

### 2.4 What the Engine Does After `tiered_policy`

In `PermissionEngine.evaluate_global_policy_directly`, after getting the `evaluate_tiered_policy` result:

1. **`maybe_escalate_shell_operators`**: if the result is **NOT** from `approval_overrides`, and the tool is shell-type, **allow** may be escalated to **ask** if the command contains chaining/injection-risk characters.
2. **`external_directory` (optional)**: if `include_external_directory=True`, `ExternalDirectoryChecker` evaluates paths outside the workspace; the result is **strictest-merged** with the current level. `matched_rule` may get `|external_directory.*` appended.

On the `check_permission` path, tiered results are typically computed **without** external-directory first, then merged separately — this is equivalent to "compute in one step" from the user-visible perspective (see `core.py` for details).

---

## 3. Built-in Security Rules `builtin_rules.yaml`

- **Package default (evaluation source)**: agent-core `openjiuwen/harness/resources/builtin_rules.yaml` (command rules + `sensitive_paths` + `net_urls`). Compose injects it by default; the Engine also backfills it for legacy hosts.
- **Host switch**: `permissions.package_builtin_rules` (Global / host config only). Missing or invalid values mean **true**. Set **false** to skip the package floor; User / Session cannot override it. Product `rules` / `file_guard.paths` / `net_guard.urls` in `config.yaml` still apply.

Built-in rules mostly cover **shell high-risk commands** (deletion, formatting, download-and-execute, privilege escalation, etc.), some with explicit `action: deny`. User `rules` cannot override built-in denials (built-in deny returns first).

---

## 4. `external_directory` (Workspace-External Paths)

When a tool call involves **paths outside the agent workspace**, `ExternalDirectoryChecker` applies an additional check based on `permissions.external_directory`:

- Configured as a **dict**: `"*": ask` means default to asking for external paths; **specific prefixes** can be set to `allow` / `deny` / `ask`.
- **Keys** are path prefixes (use forward slashes, e.g. `C:/Users/me/data`); **overly short keys** (e.g. just a drive letter without `/`) may be skipped in implementation to avoid matching entire drives.
- **Tools subject to checking** include:
  - **Shell**: `bash`, `mcp_exec_command`, `create_terminal` (path extraction from command strings per rules).
  - **Path tools**: same set as in tiered path-tool matching (`read_file`, `write_file`, `list_dir`, `grep`, etc. — paths collected from arguments).

With a Core version that provides POSIX path analysis, Smart approval can show explicit
path candidates for a local shell, including targets reachable only after a prior
directory change fails. Native FileGuard checks confirmed candidates. When structured
analysis is unavailable, Smart approval marks the compatibility evidence incomplete.


Configuring `approval_overrides` without `external_directory` may still result in `ask` on the external-directory dimension; they are commonly used together.

**FileGuard template defaults.** When no more specific path rule applies, reads and execution default to `allow`, and writes default to `ask`. This reduces fallback path prompts for installed programs such as Git Bash and their dependencies. The defaults apply to each execution mode that uses the main template. Migration preserves existing explicit values. Workspace execution still uses `workspace.exec: ask`, and command and sensitive-path rules still apply.

**Two accesses the path guard does not ask about.** A read of a file under a folder of the agent's loaded skills (the folders the skill rail lists), and a write to `/dev/null` (such as `ls 2>/dev/null`). Each is exempt only when the path guard would ask because no path rule matched it and it fell back to `file_guard.defaults`. A rule in `file_guard.paths` (such as `**/.env*` or `**/.ssh/**`) and every `deny` keep their answer, and so do writes and executions under a skill folder. Paths are resolved first, so `..` and a symbolic link that leaves a skill folder are not exempt. Manual and Smart (auto) modes behave the same.

---

### 4.3 Windows DLL Guard and soft deletion

In the user directory's `config/config.yaml`, set `sandbox.enabled: true`, `sandbox.startup_mode: dll`, and `permissions.enabled: true` to enable local DLL interception and permission checks on Windows x64. Restart Swarm to apply the sandbox mode.

- `permissions.always_on_components` defaults to `[host_guard]` in the shipped template, so the host_guard always-on check is on by default; set it to an empty list to keep no always-on component. When `permissions.enabled` is off, explicitly listed components continue to check tool calls and DLL runtime operations. Supported entries are `host_guard`, `file_guard`, `deletion_guard`, and `high_risk_command`. Each component still follows its own settings.
- `permissions.high_risk_command` asks the user before account and privilege commands run. It is disabled
  by default, so the default configuration behaves as before. Set `enabled: true` to turn it on. A shell
  command matching `patterns` then asks first, whether or not the master switch is on. The patterns cover
  two kinds of operation:
  - running an account command on Linux or Windows, also when it is called by full path or through `sudo`
    (with or without options), `env`, `nohup` and the like, or from inside quotes or backticks;
  - writing to `/etc/sudoers`, `/etc/shadow`, `/etc/passwd` or `/etc/gshadow`, whether with a redirection
    or with `tee`, `cp`, `mv`, `install`, `chmod`, `chown`, `sed -i` or an editor. Extra slashes or `./`
    in the path still count.

  An account command, or a command that writes these files, counts only when it is run. Listing the
  command or its file, mentioning these words in text, and reading or backing up the account files do
  not trigger a confirmation. As long as
  `always_on_components` is not an empty list, the component is added to it when permissions are composed,
  so the list does not need editing. Scheduled tasks in the community edition skip permission checks unless
  A4P pre-authorization is on, so the rule does not apply to them there; the enterprise edition is
  unaffected.
- `permissions.host_guard.enabled` defaults to enabled. Use `protected_patterns` to replace the built-in process-name rules.
- `permissions.net_guard` defaults to enabled. Unmatched requests use `defaults: allow`. Configure domain or URL rules under `urls`.
- `permissions.soft_delete.enabled` defaults to disabled. When enabled, file deletions by DLL-guarded commands still go through permission checks. After approval, the DLL tries the Recycle Bin first. If the Recycle Bin is unavailable, it tries an archive on the same volume. Set `archive_dir` to choose the archive or leave it empty to use `.trash` in the session workspace. If both recovery methods fail, the source is kept. `batch_delete_threshold` defaults to `100`. Set it to `0` to disable count-based approval.

## 5. `approval_overrides` (User "Always Allow" Persistence)

When the user selects **"Remember this rule"** or equivalent persistence logic during approval, an entry is appended to `permissions.approval_overrides`. Fields typically include:

- `id`, `tools`, `match_type` (`path` / `command`), `pattern`, `action` (e.g. `allow`), `source` (e.g. `user_approval`, `cli_add_dir`).

**Shell-type** `pattern` prefixed with `re:` is a regex matching the **entire command string**.
**Path-type** `re:` patterns normalize `\` → `/` in path strings before matching.

---

## 6. `/permissions` Command Usage Guide

The TUI `/permissions` command is a quick interface for managing tool permissions and rules. It supports **viewing** all permissions, **setting tool-level permissions**, and **creating parameter-level rules**.

### 6.1 View All Permissions (No Arguments)

```
/permissions
```

Called without arguments, it requests both `permissions.tools.get` and `permissions.rules.get`, outputting two sections:

```
── Tool Permissions ──
  bash          →  ask
  write_file    →  ask
  read_file     →  allow
  mcp__context7 →  allow

── Rules ──
  [cli_rule_bash_ls_*]  bash  pattern: ls *  action: allow
  [rule_001]  write_file  pattern: re:.*\.env$  action: deny
```

### 6.2 Set Tool-Level Permissions

```
/permissions <allow|ask|deny> <tool_name>
```

Calls `permissions.tools.update` to write the specified tool into `permissions.tools`. Tool names are normalized to lowercase.

**Examples:**

| Command | Effect |
|---------|--------|
| `/permissions ask write_file` | Requires confirmation before writing files |
| `/permissions allow bash` | Allows bash to execute directly |
| `/permissions deny bash` | Rejects all bash calls (highest priority — skips parameter rules) |

### 6.3 Create Parameter-Level Rules (with Pattern)

```
/permissions <allow|ask|deny> <tool_name>(<pattern>)
```

Calls `permissions.rules.create` to create a parameter-level rule. If a rule with the same ID already exists (ID collision), it automatically falls back to `permissions.rules.update`.

**Pattern syntax:**

- Plain text: literal match, e.g. `ls *` (glob-style wildcard).
- Regex: prefixed with `re:`, e.g. `re:.*\.env$` (matches the full command string).

**Direct `action` field (no severity mapping):**

The `/permissions` command writes the user's `allow/ask/deny` choice **directly into the rule's `action` field**, rather than indirectly mapping through `severity`. When the engine resolves a parameter-level rule, if an explicit `action` is present, it **uses that action directly — bypassing the severity mapping table** (see §2.1).

This means:
- `/permissions deny bash(re:.*rm -rf.*)` → `action: deny` → **rejects in any mode** (independent of `permission_mode`).
- `/permissions ask write_file(re:.*\.env$)` → `action: ask` → **always requires confirmation**.

> **Why not severity?** The previous implementation mapped `deny` → `severity: CRITICAL`, but in `normal` mode CRITICAL resolves to `ask`, not `deny` — contradicting the user's intent. Writing `action` directly ensures the user's `allow/ask/deny` intent is faithfully expressed.

**Rule ID generation:** Format is `cli_rule_<tool>_<pattern-escaped>`, e.g. `cli_rule_bash_ls_*`.

**Examples:**

| Command | Generated rule |
|---------|---------------|
| `/permissions allow bash(ls *)` | tools: `[bash]`, pattern: `ls *`, action: `allow` |
| `/permissions deny bash(re:.*rm -rf.*)` | tools: `[bash]`, pattern: `re:.*rm -rf.*`, action: `deny` |
| `/permissions ask write_file(re:.*\.env$)` | tools: `[write_file]`, pattern: `re:.*\.env$`, action: `ask` |

### 6.4 Error Messages

| Condition | Message |
|-----------|---------|
| Level not in allow/ask/deny | `无效级别 "xxx"，仅允许：allow、ask、deny` |
| Empty tool name | `工具名不能为空。` |
| API request failure | Shows the specific RPC method name and error message |

### 6.5 Mapping to Configuration

| Command action | Config path written | RPC method |
|---------------|---------------------|------------|
| `/permissions ask bash` | `permissions.tools.bash = "ask"` | `permissions.tools.update` |
| `/permissions allow bash(ls *)` | New entry in `permissions.rules` array | `permissions.rules.create` |
| View without arguments | Reads `permissions.tools` + `permissions.rules` | `permissions.tools.get` + `permissions.rules.get` |

> **Note:** `/permissions` sets global tool permissions. For digital persona / group chat scenarios, `owner_scopes` permissions must be configured separately via the channel panel — see [Channels](Channels.md).

---

## 7. CLI: `/add-dir` and `persist_cli_trusted_directory`

In the terminal TUI, `/add-dir <path>` sends a `command.add_dir` request. The server calls `persist_cli_trusted_directory`. Key behaviors:

1. **`external_directory`**: writes an `allow` entry for the resolved directory path (keyed by normalized path with forward slashes).
2. **If `schema` is `tiered_policy`**: appends or updates two **`approval_overrides`** entries (one for **path tools**, one for **shell tools**), with `source` = `cli_add_dir`.
3. **Shell-side pattern**: currently generates a literal match fragment using **forward-slash paths** (e.g. `re:.*C:/Users/me.*`), avoiding `C:\Users` in YAML double-quotes which would cause regex `\U` illegal escape and invalidate the entire rule.
   At runtime, command text has `\` → `/` normalization applied before matching, ensuring compatibility with Windows command syntax.

If not using `tiered_policy`, typically **only** `external_directory` is updated; `approval_overrides` is not written (log will explain).

---

## 8. Related Files (Developer Reference)

| Module | Path |
|--------|------|
| Tiered policy | `openjiuwen.harness.security` (harness SDK) |
| Permissions persistence | `jiuwenswarm/agents/harness/common/rails/permissions/permissions_persist.py` |
| Owner scopes | `jiuwenswarm/agents/harness/common/rails/permissions/owner_scopes.py` |
| Tool permission RPC | `jiuwenswarm/agents/harness/common/rails/permissions/permissions_config_rpc.py` |
| Tool permission context | `jiuwenswarm/agents/harness/common/rails/permissions/tool_permission_context.py` |
| TUI `/permissions` | `jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/permissions.ts` |

---

## 9. JiuwenMate Tool Approvals in Feishu and DingTalk

When a tool needs human confirmation, JiuwenMate sends an approval notice to the original conversation. Only the original initiator can decide through the original application and conversation:

- For one pending approval containing one tool call, reply `approve` or `reject` (Chinese equivalents are supported).
- For multiple calls, copy a complete command from the notice. Only the selected call is approved; all remaining calls are rejected. `reject APPROVAL_ID` rejects the entire batch.
- Invalid, missing, processed and expired approvals receive explicit feedback. Approvals expire after 15 minutes and are rejected on expiry.
- Approval replies bypass the business queue. Other business messages remain queued with a reminder to resolve the pending approval.
- Redelivery of an approval message cannot execute the operation twice or approve a later interruption.

In Feishu and DingTalk groups, you may mention the employee before the command, for example `@employee approve APPROVAL_ID`. For a single call, `APPROVAL_ID` alone also approves that exact operation. `APPROVAL_ID TOOL_CALL_ID`, `approve TOOL_CALL_ID` or `TOOL_CALL_ID` select one call; a tool-only reference requires one unambiguous pending approval. If several employees have pending approvals, mention the intended employee or include the approval ID. Other employees do not send a “no pending approval” reply to an unaddressed group command. These shortcuts retain all initiator, application, conversation and expiry checks; cross-group disclosure still needs the owner's Web approval.

Reference-only shortcuts are recognized only when the current initiator and route have a pending approval, the message matches a saved approval-reply record, or the platform confirms a mention of the receiving employee. Otherwise, text such as `123456abcdef` or `call-me-later` follows the normal business-message path, including group archiving.

Group messages older than the employee's current readable-history boundary are ignored before they become tasks or approval decisions. If access is lost while an accepted request waits or resumes, the request ends with a specific permission/history notice, retained in its WorkSwarm request view even if delivery to the original channel fails. Ordinary group traffic refreshing membership verification does not itself revoke access.

Publishing a permission profile affects new requests only. Switching to full access does not approve an existing paused operation. Explicit approval or rejection resumes the original request with its original configuration. Tool execution confirmation is separate from Feishu or DingTalk application permissions and user OAuth authorization.

## 10. JiuwenMate cross-group sharing approval

Searching another group's messages creates a private approval in the **Agent owner's Web workspace → Private chat → Cross-group sharing approvals**. The card shows the requester, sources, destination, query and proposed content. The original IM conversation receives only a waiting notice; its requester cannot approve their own disclosure.

- **Approve once** releases only the frozen result for this request and query, excluding later messages and other queries.
- **Always approve** permits future sharing from those sources to the same group or private recipient. The owner can revoke it in the grants table below the cards.
- **Reject** shares none of the proposed content. Pending approvals expire after 15 minutes and are rejected.

Approval resumes the original request. Source access changes, message edits or recalls and revoked grants are rechecked before reading and delivery; blocked content and files are not sent. Full tool access and ordinary tool approvals do not replace owner consent.

This gate protects group search and the associated request's delivery. It does not erase previously disclosed history or turn unrestricted Bash into an OS sandbox.

For Feishu and DingTalk, a confirmed platform delivery stays delivered when consent later expires. Local archive reconciliation preserves an existing bot message with the same platform, group and receipt ID, including platform edits; it does not resend or overwrite that message. If consent is no longer valid and no platform record is available, the archive keeps a restricted-content notice stating that the message was previously delivered. A notice actually sent instead of blocked content remains unchanged. New reads, sharing and handoffs still require valid authorization.

## 11. See Also

- [Configuration](Configuration.md): `JIUWENSWARM_CONFIG_DIR`, configuration file location.
- [CLI Commands](CLI.md): CLI/TUI entry points (including slash commands).
- [Channels](Channels.md): `owner_scopes`, digital persona, and `ask` downgrade.
