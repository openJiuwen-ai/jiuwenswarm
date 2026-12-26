# Application role sessions

Text-only NPCs can use a lightweight conversation profile. It retains a compact base system prompt, application character instructions, and the role's own dialogue, without developer-assistant prompts, project instructions, personal memory, skills, or tools.

Create a session through the existing Gateway Web `/ws` endpoint with `execution_profile: "app_role"` and non-empty `role_instructions` (up to 12000 characters). Include `create_token`, `persist_session: false`, `mode: "agent"`, a title, and the source session's `project_id` and `work_mode`.

## Team NPCs

Choose a Team at app creation when several characters should speak independently. Use `mode: "team"` with the same creation parameters and a fixed roster:

```json
"npc_team": {"members": [{"name": "fisherman", "title": "Fisherman", "role_instructions": "Speak as the old fisherman.", "desc": "Knows the sea"}]}
```

The primary NPC is the Team leader. Its instructions and display name come from `role_instructions` and `title`. The one to five supporting NPCs run in native member sessions with their own personas. The host assembles the Team on the first chat turn. Verify the response includes the profile, session ID, and a Team mode (`team.work.normal` or `team.code.normal`). Submit player text or serialized scene JSON only to that Team session, using its returned mode.

The leader assigns each teammate a speaking task for the turn. Each non-empty `chat.final` contains the producing character's own final text in `content`, with `member_name` and `display_name`. Match the session and turn (prefer `turn_request_id`) and render each utterance with its speaker's name. End the turn on `chat.processing_status` with `is_processing:false` and check that all expected characters spoke. The app UI displays final speech and essential status. The host retains internal context, reasoning, tool calls, and task events. Delete the Team session through the standard session deletion flow.

## Legacy lightweight consultations

Existing `mode:"agent"` requests with a roster retain independent role sessions and the `ask_<name>` consultation protocol. Use Team mode above for new apps with independent character speech. The roster is fixed at creation.

In personal edition, set `tools` and `mcp` alongside `npc_team` in `session.create.params`. The leader and all teammates share the selection. File read history is separate for each member and turn. For example, `"tools":["fetch_web","read_file"],"mcp":[]` enables two built-ins without MCP. For either a standalone role or a native Team, pass a valid `app_instance` and omit `mcp` to inherit the app defaults. An explicit list selects only those services. Deselecting an inherited service blocks subsequent calls in existing sessions.

### Select tools per session

Personal edition supports the following built-ins in `session.create.params` without search settings, API keys or MCP servers. Choose only the tools the role needs.

```json
{"tools":["fetch_web","list_files","read_file","write_file","edit_file"]}
```

`fetch_web` (aliases `fetch_webpage`, `mcp_fetch_webpage`) reads up to 12,000 characters from a known public HTTPS `url`. It does not search by keyword. Built-ins remain available when selected alongside disabled search tools.

Use absolute paths in any directory allowed by host and OS permissions. Pass `path` to `list_files` and `file_path` to the other tools. Use `read_file` in the same turn before modifying existing files. Use `edit_file` with `old_string` and `new_string` for exact replacements. Use `write_file` with `content` to create files or overwrite them after reading the entire file. Omit write tools for read-only tasks.

Select these additional built-ins by name in `tools`. Use absolute paths. Existing host tool restrictions apply.

| Name | Arguments and behavior |
| --- | --- |
| `glob`, `grep` | Pass `path` and `pattern` to match filenames or search file contents with a regular expression, respectively. Some advanced search options require ripgrep. |
| `diff_files` | Compare workspace files with `file_a` and `file_b`, or text with `text_a` and `text_b`. |
| `read_spreadsheet` | Pass `file_path` for Excel or CSV. Optionally select `sheet_name`, `start_row` and `max_rows`. |
| `read_pptx` | Pass `file_path` and optionally `slides`, such as `"1-3,5"`. |
| `inspect_archive` | Preview entries and sizes in `archive_path` without extracting. |
| `extract_archive` | Extract `archive_path` to a new or empty `target_dir`. The default is a sibling directory with the suffix `_extracted`. When the host sets a workspace, the destination must be inside it. |

For search and configured MCP services, include either or both optional lists in the `session.create` parameters. Replace the example MCP name with an enabled service.

```json
{
  "execution_profile": "app_role",
  "mode": "agent",
  "role_instructions": "Check the weather and reply briefly.",
  "tools": ["web_search"],
  "mcp": ["weather"]
}
```

`web_search` uses enabled free search. You may also select `mcp_free_search` or a configured `mcp_paid_search` explicitly. Only MCP tools visible to both the app and model are exposed. Forks inherit the selection. Create a new session to change it. Send only conversation input through `chat.send`. The session feeds tool results back to the model and the app consumes `chat.final` or handles `chat.error`.

In personal edition, a standalone role or native Team can call a selected tool without a second tool-level prompt. Host denials, path checks and argument checks still apply. Calls requiring additional approval stop. No permanent grant is saved. Enterprise sessions retain host policy. MCP services must resolve to a unique instance. If a reply is lost, check the outcome before retrying. The session does not replay the call. When tools are available, the session buffers each round and emits only the final answer through `chat.delta` and `chat.final`.

Every market app needs an available project before it can start. The market tries to link a project after installing a Hub app. The app stays installed if linking fails or is cancelled. The market links any unbound app to a project before launch. Read `WORKSWARM_APP_PROJECT_ID` and `WORKSWARM_APP_WORK_MODE` together. On older hosts, a local app can query `session.get_metadata` using `WORKSWARM_SOURCE_SESSION`. NPC sessions appear under the resolved project and can use a separate execution profile.

The creation response includes `execution_profile: "app_role"`, `npc_session: true`, and the actual session ID. If the host lacks the lightweight profile, report that it needs an upgrade. Create a new session to change the character rules.

Swarm labels NPC conversations and shows their history in a read-only view. Players continue the conversation inside the application. Existing `app_role` conversations are recognized automatically. When a character needs host tools and uses the default execution profile, include `npc_session: true` at creation.

When Swarm opens or reconnects to a Team NPC conversation, the read-only event subscription uses the mode established at session creation. Older Swarm clients can continue to view existing Team NPC conversations.

Send only current player input or scene JSON through `chat.send`. Reuse one session per stable role. Wait for `chat.final`; acceptance is not an answer. The host restores recent complete dialogue pairs from that session's history. Model input is bounded to 48000 characters; oldest pairs are omitted without modifying persisted history. Oversized fixed instructions plus current input produce an explicit error. Existing default-model selection applies.

The base system prompt identifies the assistant as an application character, requires following character rules and the application output format, treats player and scene values as input data, and states its capability boundaries. By default the role has no host tools, project-file access, private memory, or access to other characters' conversations. In the lead-and-members form the lead prompt lists the member roster and consultation rules, while member prompts answer only the lead's consultations.

The legacy consultation form adds `npc.member` events (`phase: started | finished`, with member name, member session id, and an answer summary) alongside the existing `chat.delta`/`chat.final`; members never stream incremental text. Every consultation is persisted into the member session's own history.

Streaming, usage events, cancellation, forks, and deletion are supported. Forking the lead cascades fresh member sessions (member history is not copied); forking a single member detaches it into an independent NPC session. The lightweight consultation path does not support changing tools during chat, pause/resume, cron execution, persistent memory, and explicit enhanced agent execution. Sessions without this profile retain existing behavior.

Deploy and restart the host to use the new behavior. Older character sessions created with the default profile need to be recreated with `npc_session: true` to gain the NPC label. Application restart may delete old NPC conversations according to the application's lifecycle.

Before consulting, the host verifies that the member still belongs to the lead and is executable. A missing, deleted, or rebound member produces a consultation error without creating a general assistant. Gateway preserves the complete `npc.member` payload and includes the lead request ID.
