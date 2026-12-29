# Session

Sessions are the core mechanism in JiuwenSwarm for managing conversation history and context.

---

## Concepts

### What is a Session

A **Session** is a data unit in JiuwenSwarm used to record and manage single or multiple continuous conversation interactions. Each session contains:

- **Conversation History**: Complete message exchanges between user and AI
- **Context Information**: Current task status, execution progress, intermediate results, etc.
- **Metadata**: Session ID, creation time, last update time, and other identifiers

> **Tip**: Session and Memory are two different concepts:
> - **Session**: Temporary conversation history, disappears when closed or cleared
> - **Memory**: Persistently stored important information, retained across sessions

### Session File Structure

JiuwenSwarm session data is stored in the local workspace with the following structure:

```
.jiuwenswarm/
└── agent/
    └── sessions/
        ├── sess_19ddd41cbc0_fd1e4d/    # Regular session directory
        │   ├── metadata.json          # Session metadata
        │   └── history.jsonl          # Conversation history
        ├── cron_19ddd5cc729_09bb02/   # Cron session
        │   ├── metadata.json
        │   └── history.jsonl
        └── ...
```

**Session directory prefix description:**

| Directory Prefix | Type | Description |
|------------------|------|-------------|
| `sess_` | Regular Session | Conversation sessions initiated via Web, TUI, etc. (default prefix) |
| `cron_` | Cron Session | Scheduled task sessions (`cron_id` is non-empty in `metadata.json`) |
| `heartbeat_` | Heartbeat Session | One-shot heartbeat tasks, generally not shown in `session.list` |
| `feishu_` / `wechat_` / `tui_`, etc. | Channel Session | Sessions from specific channels (Feishu/WeChat/TUI, etc.); historical data may retain channel prefixes |

> **Note**: In the current code, Web/TUI channels generate `sess_`-prefixed sessions by default; earlier versions or different channels may use `web_`, `tui_`, etc. The system recognizes all of them. The session list UI auto-categorizes by prefix.

**Session type distinction:**

- **Regular sessions**: `cron_id` is empty; retrieved via `project.get_sessions`
- **Cron sessions**: `cron_id` is non-empty (set to the `CronJob.id`); retrieved via `project.get_cron_sessions`, supports filtering by `cron_id` for all historical runs of a task
- The two types are mutually exclusive in project view; `project.list` `session_count` only counts regular sessions
- **Heartbeat jobs**: resume the regular session in which the job was created and do not create a separate heartbeat session directory

One-shot heartbeat dates, times, and expiry checks use the timezone selected in the form (`Asia/Shanghai` by default; `UTC` is also available), independently of the operating system timezone. Automated tests must generate future dates and times in that same timezone rather than entering a UTC runner's local time into a Shanghai-time form.

If a daylight saving transition skips the selected time, the form asks you to choose another time. For example, New York clocks jump from 01:59 to 03:00 on March 14, 2027. With `America/New_York` selected, you cannot save 02:30 on that date. To run the task at 03:30, select 03:30 explicitly.

You can change a cron heartbeat's timezone while it is paused. The new timezone is saved immediately and takes effect when the job is re-enabled. An explicit `null` or empty timezone in an update resets it to `Asia/Shanghai`.

**metadata.json File Content:**

![metadata.json Example](../assets/images/session/jiuwenclaw_session_history_metadata.png)

| Field | Description | Example |
|-------|-------------|---------|
| `session_id` | Unique session identifier | `sess_19ddd41cbc0_fd1e4d` |
| `channel_id` | Session source channel | `web`, `feishu` |
| `user_id` | User identifier | Empty or user ID |
| `created_at` | Session creation time (Unix timestamp) | `1716249600.732591` |
| `last_message_at` | Last message time | `1716253200.865117` |
| `title` | Session title (usually first message summary) | `Help me write a technical document` |
| `message_count` | Total message count | `15` |
| `mode` | Execution mode | `agent` (normal agent), `code.normal` (coding mode), `team` (cluster mode), `unknown` (uninitialized) |
| `project_id` | Project ID the session belongs to | `proj_abc123` (empty string = default project) |
| `cron_id` | Source cron job ID | Empty for regular sessions; non-empty for cron-triggered sessions |

**history.jsonl File Content:**

history.jsonl is a JSONL-format file (one JSON object per line) that records the complete conversation history. Each message contains the following fields:

![history.json Example](../assets/images/session/jiuwenclaw_session_history_json.png)

| Field | Description | Example |
|-------|-------------|---------|
| `id` | Unique message identifier, suffix `user` indicates user query, suffix `assistant` indicates agent response | `req_mol5noj7_22:user` |
| `role` | Message role | `user` (user), `assistant` (AI response), `leader` (cluster leader), `teammate` (cluster member) |
| `request_id` | Request identifier | `req_mol5noj7_22` |
| `channel_id` | Message source channel | `web` |
| `timestamp` | Message timestamp | `1777533730.7309785` |
| `content` | Message content | User input or AI response text |
| `event_type` | Event type | `chat.delta` (streaming increment), `chat.final` (final response), `chat.reasoning` (reasoning process), `chat.tool_call` (tool call), `chat.tool_result` (tool result), `chat.usage_summary` (usage stats), `chat.file` (file attachment) |
| `tool_call` | Tool call information (only in assistant messages) | Contains tool name, parameters, etc. |

> **Tip**: Agent response messages also contain `tool_call` and other fields for recording tool call information.

When a session waits for a user answer, permission confirmation, or plan approval, the streamed text and reasoning are saved before the pause. Reasoning without accompanying text is stored as a `chat.reasoning` record with `reasoning_content`; team members retain their own identity. A paused tool does not produce an empty completion result. Replaying an unfinished tool call during resume does not repeat its `chat.tool_call` and initial `chat.tool_update`, and calls with the same ID in different sessions are tracked independently. These rules apply to new records; previously lost content cannot be recovered from the history file.

### Why Sessions are Needed

The session mechanism plays an important role in JiuwenSwarm:

1. **Context Continuity**
   - Maintains conversation coherence, AI can understand previous exchanges
   - Supports information reference and supplementation in multi-turn conversations

2. **Task State Tracking**
   - Records task planning, execution progress, and intermediate results
   - Supports task interruption, resumption, and adjustment

3. **History Review**
   - Users can view previous conversation records
   - Facilitates review and problem-solving process tracing

4. **Resource Management**
   - Reasonably manages conversation context, avoids information overload
   - Supports context compression mechanism, optimizes token usage

### Session Use Cases

| Scenario | Description |
|----------|-------------|
| **Daily Conversation** | Q&A, consultation, content creation with AI |
| **Task Execution** | Execute complex tasks, track progress, adjust plans |
| **History Review** | View previous conversations, resume interrupted work |
| **Problem Investigation** | Trace issues through session records, analyze execution process |
| **Multi-task Switching** | Switch between different sessions, handle multiple independent tasks |
| **Cron Task Execution** | Scheduled tasks automatically trigger sessions, execute periodic work |
| **Multi-channel Conversation** | Conversations from different channels (Web, Feishu, WeChat, etc.) |

---

## Feature Demo

### View Session Chat History

You can view complete chat history of all sessions to understand past conversation content.

**Steps:**

1. **Via Web Interface**
   - In JiuwenSwarm Web interface, click **Tasks** in the left navigation
   - In the session list on the left side of the Tasks page, you can see the sessions under the current project (including regular sessions and pinned sessions; pinned sessions are shown in a separate "Pinned" group at the top of the list)
   - Click any session to view its complete chat history

2. **Via Local Files**
   - Navigate to session storage directory: `.jiuwenswarm/agent/sessions/`
   - Enter the corresponding session directory (e.g., `sess_19ddd41cbc0_fd1e4d/`)
   - View conversation content in `history.jsonl` file

### Restore Session

Restoring a session syncs historical session content to the frontend to continue previous work.

**Steps:**

1. In the session list on the left side of the Work page, find the session to restore
2. Click the session entry
3. System will load all historical messages for that session
4. After restoration, you can see complete conversation history in the chat page
5. Continue entering new content, AI will respond based on historical context

**Use Cases:**

| Scenario | Description |
|----------|-------------|
| **Interruption Recovery** | Previous work was interrupted, need to continue |
| **Task Continuation** | Complex task completed in multiple sessions, continue from last progress |
| **Content Supplement** | Not satisfied with previous results, need to add requirements or adjust |

**Notes:**

- After restoring a session, new messages will be appended to the original history
- If the session contains incomplete tasks, the system will attempt to restore task state
- When the conversation history is long, the system will summarize and compress the context sent to the LLM (this only affects model input, not storage; `history.jsonl` always retains the complete original history)

### Delete Historical Session

If a session is no longer needed, you can delete it directly in the Work page to free storage and keep the list tidy.

**Steps:**

1. In JiuwenSwarm Web interface, click **Work** in the left navigation
2. In the session list on the left side of the Work page, select the session to delete
3. Right-click or use the session operation menu to select "Delete"
4. In the popup confirmation dialog, click "Confirm"
5. After successful deletion, the session will be removed from the list

> **Tip**: Please make sure the selected session is no longer needed. Deleted sessions may not be recoverable.

---

## FAQ

### Q1: What's the difference between session and memory?

**Session** is temporary conversation history, storing all messages during the current conversation, disappears when cleared or closed. **Memory** is persistently stored important information like user preferences, key knowledge points, retained across sessions.

### Q2: How much storage space do sessions use?

Session data is usually small, each message is about a few KB. But if containing many file uploads or long conversations, a single session can reach several MB. It's recommended to periodically clean up unneeded historical sessions.

### Q3: Will previous task state be preserved after restoring a session?

Yes, when restoring a session, the system will attempt to restore previous task state including task list, execution progress, etc. However, some tasks that were being executed may need to be re-triggered.

### Q4: Where is session data stored?

Session data is stored in the `.jiuwenswarm/agent/sessions/` directory of the local workspace. Each session is an independent directory containing `metadata.json` and `history.jsonl` files.

### Q5: How to backup important sessions?

You can:
1. Directly copy session JSON files to another location
2. Export session content as Markdown or text format
3. Write important information to memory for cross-session retention

---

## Related Links

- [Quick Start](Quickstart.md) - Learn JiuwenSwarm basics
- [Memory System](Memory.md) - Learn about persistent memory mechanism
- [Task Planning](TaskPlanning.md) - Learn about task management mechanism
- [Page Overview](Page-Overview.md) - Learn about interface layout
- [Agent Tutorial](Agent.md) - Learn about conversation features

---

*Document Version: v1.0*  
*Target Audience: JiuwenSwarm Users*  
*Last Updated: 2026-05-05*
