# Auto Memory

Auto Memory is JiuwenSwarm's post-conversation memory extraction feature. After each conversation ends, it automatically analyzes the dialogue content, extracts information worth retaining long-term, and writes it to memory files with project-isolated storage.

---

## Overview

- **Automatic Extraction**: After conversation ends, the system automatically analyzes and extracts key information without user intervention
- **Project Isolation**: Each project stores memory independently, avoiding cross-project information confusion
- **Configurable Toggle**: Flexible enable/disable via config file or TUI command

---

## Enabling

### Config File

The config key is mode-aware:

- **agent mode**: global `auto_memory_enabled` (top-level in `config.yaml`);
- **code mode**: `modes.code.memory.auto_coding_memory` (under the `modes.code.memory` section).

```yaml
# agent mode — global toggle
auto_memory_enabled: true

# code mode — per-mode toggle under modes.code.memory
modes:
  code:
    memory:
      auto_coding_memory: true
```

> 💡 **Prerequisite**: besides the mode toggle above, the memory master switch for that mode (`modes.<mode>.memory.enabled`; `true` for both agent and code in the shipped configuration) must also be `true`. When the Agent Memory plugin owns memory for the session (the default for single-agent Work/Code sessions), auto memory extraction does not run — see [Coding Memory](CodingMemory.md).

### TUI Command

Open the tabbed console via `/memory` command in TUI terminal:

```
/memory          # Open memory management tabbed console
/memory toggle   # Switch to toggle tab
```

The tabbed console provides 4 tabs: edit / status / toggle / open, with the **edit** tab selected by default. Interaction keys: ←/→ switch tabs, ↑/↓ move within the list, Enter execute the selected item, Ctrl+O toggle full path (edit/open tabs; resets to relative path when switching tabs), Esc close the console.

---

## Storage Path

Auto Memory stores memories per project under `coding_memory/` in the agent workspace:

```
<agent workspace>/coding_memory/<project>-<12-char path hash>/
├── MEMORY.md      # Memory index, created on the first write
└── <topic>.md     # Topic memory files written by coding_memory_write
```

- `<agent workspace>` defaults to `~/.jiuwenswarm/profile/agent/workspace` in the personal edition.
- The project key is the directory name plus the first 12 hex characters of the SHA-256 of the normalized absolute path, so projects with the same name in different locations stay apart; `default` is used when no project is given.
- The directory is shared with Coding Memory, which writes it the same way.
- `consolidated_*.md` files come from Dreaming in code mode and are not auto memory files.

---

## How It Works

### Extraction Timing

Auto Memory triggers at the following moments:

1. **Conversation End**: after each turn the system checks whether extraction is needed
2. **Non-streaming Turn**: triggers once the reply of the turn is returned
3. **Streaming Turn**: triggers when the streaming reply of the turn ends

Extraction runs asynchronously in the background and does not hold the conversation response.

### Extracted Content

The system analyzes conversation content through a sub-Agent, extracting the following types of information:

| Information Type | Description | Example |
|-----------------|-------------|---------|
| User Preferences | Preferences or habits explicitly expressed by user | "User prefers pytest framework" |
| Project Decisions | Technical choices, architecture decisions | "Project adopts FastAPI as backend framework" |
| Key Facts | Facts that need long-term retention | "Database connection string stored in .env file" |
| Problem Solutions | Debugging process, root causes | "Login failure caused by JWT expiry time misconfiguration" |

### Extraction Flow

```mermaid
flowchart TD
    A[Conversation End] --> P{Memory owned by the Agent Memory plugin?}
    P -->|Yes| C[Skip Extraction]
    P -->|No| M{memory.enabled and auto_memory_enabled both true?}
    M -->|No| C
    M -->|Yes| D[Create Extraction Sub-Agent]
    D --> E[Analyze Conversation History]
    E --> F[Extract Key Information]
    F --> G[Write to Memory Files]
    G --> H[Cleanup Resources]
```

---

## Configuration

| Config Item | Description | Default Value |
|------------|-------------|---------------|
| `auto_memory_enabled` | Auto memory extraction toggle (agent mode, top-level) | `false` |
| `modes.code.memory.auto_coding_memory` | Auto coding memory extraction toggle (code mode) | `false` |
| `modes.<mode>.memory.enabled` | Memory master switch of the mode; when off, auto memory does not run either | agent `true` / code `true` |

> 💡 This page is the reference for the three switches above. [Configuration](Configuration.md) covers `memory.*` settings such as memory filtering, not these auto memory switches.

---

## TUI Interaction

### `/memory` Command

Enter `/memory` command in TUI to open the memory management tabbed console (the **edit** tab is selected by default):

```
Memory
[edit] [status] [toggle] [open]
  ↑
  ←/→ switch tabs | ↑/↓ move list | Enter execute | Ctrl+O toggle full path (edit/open) | Esc close

--- toggle tab ---
Switches adapt to the current mode. Each row shows the key (padded), a ✓ on / ✗ off marker, and a Chinese description (separated by spaces, no ·):

agent mode:
  memory_enabled              ✓ on   记忆功能总开关
  memory_forbidden_enabled    ✗ off  过滤敏感信息

code mode:
  memory_enabled              ✓ on   记忆功能总开关
  auto_coding_memory          ✓ on   每轮对话后自动提取记忆（需总开关开启）
  memory_forbidden_enabled    ✗ off  过滤敏感信息
```

The switches in the toggle tab adapt to the current mode (agent mode / code mode). Toggle the corresponding switch to enable/disable the respective memory feature.

The edit tab and `/memory edit <path>` behave as follows:

- a file listed in the edit tab that does not exist on disk is created as an empty file and then opened;
- a path typed by hand that is not in the tab list only opens existing files and does not create anything.

Runtime auto/coding-memory files remain read-only.

---

## Notes

1. **First Enable**: After first enabling auto memory, restart the session for it to take effect
2. **Storage Space**: Long-term use accumulates memory files; recommend periodic cleanup of outdated content
3. **Sensitive Information**: memory does **not** filter sensitive information by default. To filter, set `enabled: true` under `memory.forbidden_memory_definition` and configure `patterns` (defaults are `false` and an empty list); see the memory filtering section of [Configuration](Configuration.md)
4. **Performance Impact**: Extraction runs asynchronously in background, does not affect conversation response speed

---

## How It Differs from Dreaming

Auto Memory and Dreaming both extract content automatically, but they trigger differently and write elsewhere:

| Mechanism | Trigger | Written to | Default |
|-----------|---------|------------|---------|
| Auto Memory | immediately after each turn | project `coding_memory/` | off, enable the mode switch |
| Dreaming | idle scans of past sessions at an interval (4 hours by default) | `<agent workspace>/memory` in agent mode, `coding_memory/` in code mode | off, must be enabled explicitly |

Dreaming also does not start in sessions whose memory is owned by the Agent Memory plugin (single-agent Work/Code). See the Dreaming section of [Memory](Memory.md) for its mechanism and configuration.

---

## See Also

- [Configuration](Configuration.md) — Config file details
- [Coding Memory](CodingMemory.md) — memory owned by the Agent Memory plugin
- [Memory](Memory.md) — memory model and Dreaming
- [Quick start (TUI)](Quickstart_tui.md) — TUI command usage
