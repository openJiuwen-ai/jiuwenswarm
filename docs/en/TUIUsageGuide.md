# JiuwenSwarm TUI Usage Guide

> Full walkthrough (CLI flags, tools, keyboard shortcuts, Code mode): Chinese [TUI 使用指南](../zh/TUI使用指南.md). Install and first run: [Quick start (TUI)](Quickstart_tui.md).

---

## Slash command reference

When a pending question is longer than the terminal can show, use **Page Up** and **Page Down** to read the full question before answering. Resizing the terminal can reveal more answer choices without discarding your selection.

Top-level commands from `createBuiltinCommands()` in `jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/`. Gateway-side slash behavior: [Slash Commands Reference](SlashCommands.md).

### Command table

| Command | Aliases | Purpose | Example | Modes |
|------|------|------|------|----------|
| `/help` | - | List registered slash commands | `/help` | All |
| `/keybindings` | `/keybind` | View / edit / reset TUI keybindings | `/keybindings`, `/keybindings list` | All |
| `/hooks` | - | Browse configured hooks (read-only) | `/hooks` | All |
| `/exit` | `/quit` | Exit the TUI | `/exit` | All |
| `/clear` | `/reset` | New session ID, clear transcript (rejected while busy) | `/clear` | All |
| `/copy` | - | Copy the Nth most recent assistant reply to clipboard | `/copy` or `/copy 2` | All |
| `/theme` | - | Switch dark / light theme | `/theme dark` | All |
| `/color` | - | Set prompt accent color | `/color blue` | All |
| `/compact` | - | Compact context, keep summary | `/compact` | All |
| `/config` | `/settings`, `/setting` | View / set backend config | `/config`, `/config get`, `/config set key value` | All |
| `/context` | - | Context window and token usage | `/context` | All |
| `/diff` | - | Interactive turn diffs + uncommitted working tree | `/diff` | All |
| `/evolve` | - | Start a Skill evolution review | `/evolve myskill fix error handling` | `agent.work.plan` and the whole team family only |
| `/evolve_list` | - | List evolution entries for a Skill | `/evolve_list myskill` | `agent.work.plan` and the whole team family only |
| `/evolve_rebuild` | - | Rebuild SKILL.md from archive and evolution records | `/evolve_rebuild myskill strengthen errors` | `agent.work.plan` and the whole team family only |
| `/evolve_simplify` | - | Organize / merge evolution notes for a Skill | `/evolve_simplify myskill merge duplicates` | `agent.work.plan` and the whole team family only |
| `/init` | - | Initialize `JIUWENSWARM.md` / `JIUWENSWARM.local.md` in **Code mode** | `/init` | **`code.*` only** |
| `/mcp` | - | Manage MCP servers | `/mcp list`, `/mcp add ...` | All |
| `/mode` | - | Switch or view mode | `/mode`, `/mode agent`, `/mode team` | All |
| `/permissions` | - | Set allow / ask / deny for tools in `permissions.tools` | `/permissions ask write_file` | All |
| `/plan` | - | Enter agent planning mode or send a planning request | `/plan`, `/plan open`, `/plan migration steps` | Not `team` |
| `/rename` | - | View / rename / clear session title | `/rename`, `/rename title`, `/rename clear` | All |
| `/review` | - | Review a PR (TUI sends chat; Gateway injects prompt) | `/review`, `/review 123` | All |
| `/resume` | `/continue` | List or restore sessions; bare `/resume` / `/continue` opens the interactive picker | `/resume list`, `/resume <id>` | All |
| `/skills` | - | Skills and marketplace sources | `/skills`, `/skills install ...` | All |
| `/teamskills` | - | TeamSkills Hub (init, validate, pack, search, install, …) | `/teamskills list` | All |
| `/model` | - | View / add / switch models | `/model`, `/model add name k=v` | All |
| `/workspace` | `/workspace_dir`, `/workspace-dir` | Manage trusted directories for file ops | `/workspace add .` | All |
| `/export` | - | Export current session to file or clipboard | `/export`, `/export my-chat` | All |
| `/status` | - | Runtime overview, usage, config | `/status`, `/status usage` | All |
| `/agents` | - | Agent config (list, get, create, update, enable, disable, delete) | `/agents list`, `/agents get Explore` | All |
| `/branch` | `/fork` | Branch session from current conversation point | `/branch fix-login-bug` | All |
| `/btw` | - | Side-channel quick question without interrupting main chat | `/btw what does git status do?` | All |
| `/rewind` | `/checkpoint` | Rewind conversation before a given turn | `/rewind 2` | All |
| `/memory` | `/mem` | Memory management (status, files, toggle, dirs) | `/memory status` | All |
| `/sandbox` | - | Sandbox mode / excluded_commands / files | `/sandbox enable`, `/sandbox status`, `/sandbox files allow ./tmp/` | All |
| `/security-review` | - | Security review of pending branch changes | `/security-review`, `/security-review focus on auth` | All |
| `/simplify` | - | Code simplification review (reuse, quality, efficiency) with auto-fix | `/simplify`, `/simplify src/auth/` | **`code.*` only** |
| `/swarmflow` | - | SwarmFlow toggle / status / budget (`on` / `off` / `--budget`) | `/swarmflow on` | **Recommended `team`** |
| `/swarmflows` | `/swarmworkflows` | Full-screen SwarmFlow run tree | `/swarmflows` | **Recommended `team`** (requires `/swarmflow on`) |
| `/new` | - | Create and switch to a session (standalone, not a `/clear` alias) | `/new`, `/new --work`, `/new --code [directory]`, `/new --persist` | All |
| `/persist` | - | Start a Persist session and send its first task | `/persist fix login bug` | All |
| `/recap` | - | Generate a one-line session recap now | `/recap` | All |
| `/cron` | `/crontab` | Manage scheduled cron jobs | `/cron list`, `/cron add ...` | All |
| `/statusline` | `/sl` | Configure the custom status line footer | `/statusline set ...` | All |
| `/auto-harness` | - | Auto-Harness task management (run / schedule / issue) | `/auto-harness schedule list` | All |
| `/autofix-pr` | - | Fix the open PR of the current branch until checks and review comments are resolved | `/autofix-pr 123`, `/autofix-pr --watch` | **`code.*` only** |
| `/debug` | - | Turn on the debug dump for this turn | `/debug <prompt>` | All |
| `/usage` | - | Show session token usage (hidden from `/help`) | `/usage` | All |
| `/session` | `/remote`, `/sessions` | Show the remote session URL and QR code (hidden from `/help`) | `/session` | All |
| `/plugin` | `/plugins`, `/marketplace` | Manage plugins (list / install / uninstall / enable / disable / marketplace; hidden from `/help`) | `/plugin list` | All |
| `/reload-plugins` | - | Activate pending plugin changes (hidden from `/help`) | `/reload-plugins` | All |

> SwarmFlow walkthrough: **[TUI SwarmFlow Guide](TUISwarmFlowGuide.md)**.


## JiuwenMemory, environments and session commands

TUI defaults to Code. `/mode agent` and `/mode team` preserve the current work/code environment and plan state. Explicit cross-environment switches are rejected: use `/new --work` or `/new --code [directory]`. `/plan` keeps the same memory scene. TUI carries role selection in the next chat request; it does not use Web's `mode.set`.

`/new`, `/clear` and `/reset` share environment arguments. No arguments inherit the current binding; `--work` does not bind the startup directory. Invalid arguments, inaccessible directories or failed creation leave the current session intact. `/persist --code "directory" -- <task>` creates a persistent coding session and preserves the task text after `--`. Restoring a session restores its saved mode, project and plugin selection, regardless of startup cwd. If session details cannot be loaded, restoration reports a failure; `/persist` reports that the first task was not sent. Reconnect or resume the session before retrying. `/init` and `/simplify` require a coding session; use `/new --code [directory]` from a work session.

`/workspace set <directory>` updates local state only after the server rebinds the project, retaining role and plan state. `add/remove/clear` only change trusted directories, not memory ownership.

`/memory` (alias `/mem`) supports individual/team work and code scenes with the managed JiuwenMemory service:

| Tab / command | Behavior |
| --- | --- |
| `edit` | Edit the current user profile, project documents and diaries; teams also expose their team document. Missing allowed files can be created. Memory's watcher updates the index after saving. |
| `status` | Show provider, session plugin selection, document root, project/team keys and file counts. |
| `toggle memory_enabled` | Select or deselect `agent-memory-plugin` for this session, preserving other equipment. Applies to the next turn; disabling does not fall back to legacy memory. |
| `toggle memory_forbidden_enabled` | Keep the existing sensitive-content filter setting. |
| `open` | Open the relevant directories, or show paths when no graphical file manager is available. |

Document management for the Local connection is not supported yet. `/memory` management requests report this limitation instead of accessing the legacy managed-service directory. Local memory in conversations keeps its existing integration.

The default document root is `<data-root>/profile/agent/memory/managed-http/`. `USER.md` contains the profile. The selected project can have individual documents in `memory/<project>/` and shared documents in `memory/team_memory/projects/<encoded-project>/`; both are listed. Team documents are selected from `memory/team_memory/teams/` using the server-bound team key. Client-supplied project/team keys cannot expand this scope. Existing instruction files remain editable; legacy automatic-memory files are neither migrated nor deleted. Native memory retains its existing management RPCs and Code extraction switch.

IM keeps its existing session/mode commands and gains no project selection or `/memory` console. In group digital-avatar mode, `enable_memory=true` allows reads only; false blocks reads and writes. Write tools and automatic writes are blocked before queue admission. Ordinary single chats and normal teams retain their existing access.
