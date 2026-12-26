# Coding Memory

The built-in AgentServer plugin `agent-memory` handles Work and Code turns and eligible Team member turns.

## Configuration

Swarm registers the built-in package at startup and asynchronously warms an enabled Swarm-managed memory service without delaying Worker readiness. Toggle it under **Extensions → My Extensions → Plugins**; turning it on starts the service immediately. The first memory request and managed Portal reuse the background preparation. Set `memory.plugin.default_enabled` for new sessions or use `/memory toggle memory_enabled` in the TUI for a session override.

Built-in or deployment-managed HTTP remains the default. A separate LocalService uses `memory.builtin.jiuwen.mode: local` and requires an agent-memory version providing `local.swarm.SwarmLocalService`.

```yaml
memory:
  builtin:
    jiuwen:
      mode: local
      home: D:/JiuwenData/swarm-memory
      managed: true
      allow_capture_all: true
```

`managed: true` requires a dedicated home and refuses to adopt an existing service or independent configuration. New initialization and installation require explicit `allow_capture_all: true`. With `managed: false`, Swarm only releases its connection and lease at shutdown. Stored data is not migrated or deleted automatically.

`turn.start` recalls once per turn and `prompt.compose` reuses the cache across model calls. Successful `turn.complete` queues capture. Provider schemas remain model tools. Turning off the plugin for the whole app or exiting the Worker drains accepted captures, removes owned tools and stops the managed service. Worker `server.end` completes before handlers are withdrawn. Local shutdown verifies both the instance acknowledgement and actual process exit. On timeout, the Worker can terminate its own surviving LocalServer through the original process handle. Forced termination can lose pending writes.

`modes.code.memory.enabled` still controls the separate `ProjectMemoryRail`; the Portal option only controls its management page.

## Tools and Call Flow

| Route | Tool | Main arguments and purpose |
|---|---|---|
| Jiuwen | `agent_memory_coding_memory_read` | `md_filename`, optional `offset/limit`; read `USER.md`, `MEMORY.md` or a dated file |
| Jiuwen | `agent_memory_coding_memory_write` | `content`; extract and classify durable facts, without a topic file path |
| Jiuwen | `agent_memory_coding_memory_edit` | `md_filename/old_text/new_text`; replace a unique match after reading |
| Jiuwen | `agent_memory_coding_memory_search` | `query`, optional `top_k` (default 5, range 1–50); search only the current project |

Normal Jiuwen turns read the user profile and retrieve project memories. Empty results or search failures fall back to reading the project's `MEMORY.md`. The Code plugin mounts on the main Agent only. When both the user message and assistant reply are nonempty, the completed turn queues `sync_turn`. Heartbeat and cron tasks skip this extraction.

Work and Code system-plugin shutdown waits for accepted background writes before closing Providers, within the Worker's total shutdown budget. The Team Rail retains its existing write-drain budget. An accepted but unconfirmed write is not reported as successful.

Call write or edit tools only when the user explicitly asks to save or change memory. A write response of `{"success": true}` means the service completed the call, including when extraction found no new entries. Successful searches return a list of hits, which can be empty. Failed calls return `success: false` with a reason.

## Identity and Storage

The Jiuwen route uses `memory.builtin.jiuwen.agent_id` for Work, Code and Team, defaulting to `main_agent`. Runtime Agent names do not override it. Work and Code share the built-in library; project facts use project keys and team conclusions use team keys.

The default `main_agent` retains the previous default memory identity. An explicit `agent_id` still takes precedence; change it to `main_agent` if access to that legacy identity is required. Existing data is not migrated or merged automatically.

Work and Code use the same project key: the canonical path's directory name plus a 12-character digest. Same-named projects at different paths remain separate; no project means `default`. Both modes can share project memories when connected to the same memory store, permitted by the identity filters, and using the same project path. Code tools cannot override this key. Work tools default to the current project and retain explicit coordinates for accessing existing memories.

| Route | Location |
|---|---|
| Native and AutoMemory | `{agent_workspace}/coding_memory/{project_key}/`: topic Markdown and the `MEMORY.md` index |
| Jiuwen profile | `{root}/USER.md` |
| Jiuwen project | `{root}/memory/{project_key}/MEMORY.md`, `daily_memory/YYYY-MM-DD.md` |
| Jiuwen shadow index | `{root}/memory/.shadow/shadow.db` |

`{root}` is `agent/memory/managed-http` under the Swarm data directory. Existing data from the built-in service is reused. Old SDK and external HTTP libraries are not automatically migrated or deleted.

## Relationship to legacy memory

Disabling session memory stops recall and capture and removes memory tools on the next turn. Independent MCP connections are unaffected.

- [Modes](Modes.md)
- [Task Memory](TaskMemory.md)
- [Documentation home](../README.md)

With Jiuwen Team selected, the entry agent does not load project instructions. Coding responders may retain `ProjectMemoryRail`. Switching back to single-agent Code restores entry-level project instructions according to the existing memory switch.
