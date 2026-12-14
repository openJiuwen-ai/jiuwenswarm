# Coding Memory

The bundled **Agent Memory** plugin provides memory for single-agent Work and Code sessions. It is enabled by default for new sessions and can be turned off in the session’s extensions panel. Turning it off preserves stored memories and stops recall and writeback. The legacy route does not take over.

## Configuration

The WorkSwarm personal-edition memory plugin defaults to the agent-memory Local service. Run `uv sync` to install dependencies. JiuwenMemory is pinned to `4455e918216da24173f9b88f05a33a5b13d17fc6`, which provides Local credential validation, connection repair and model synchronization.

New user configuration files set the following YAML boolean to `true`, enabling automatic connection. **This saves user prompts and final answers**, including ordinary conversations while the memory plugin is enabled. Set it to `false` to opt out. Existing user configuration values are preserved. Turning off the session's memory plugin stops recall and writeback for that session.

```yaml
memory:
  builtin:
    jiuwen:
      mode: local
      allow_capture_all: true
```

`allow_capture_all` must be the YAML boolean `true`; the string `"true"` does not authorize capture. When the installation ID or valid credentials are missing, startup initializes an empty memory home, creates or repairs the JiuwenSwarm installation, and merges `connection: local`, `install_id` and `project` into the user configuration, preserving other settings and comments. Existing valid credentials need no new consent; startup still validates them and completes the connection fields. Service outages and filesystem permission errors are reported as failures and do not trigger credential replacement.

Automatic initialization requires a nonexistent or completely empty memory home. If any file, hidden file or empty subdirectory exists but `service.yaml` is missing, initialization stops. Restore the original `service.yaml` or point `JIUWEN_MEMORY_HOME` to a new empty directory; keep existing data. The default home is `%LOCALAPPDATA%\jiuwen-memory` on Windows and `~/.jiuwen-memory` elsewhere; `JIUWEN_MEMORY_HOME` overrides it. Automatic initialization stores documents under `memory/` within that home and uses local hashing embeddings.

You can also initialize agent-memory manually, run `jiuwen-memory connect jiuwenswarm`, and apply its connection settings. Set `JIUWEN_SWARM_CONFIG` to your Swarm user configuration file to let that command write it directly. The installation ID identifies the authorized memory space. Without consent or a dependency supporting Local, chat continues and startup logs and the plugin detail page explain the required setup. The plugin discovers or starts the Local service when first used and releases its connection when closed.

The first automatic initialization uses a lexical index. It includes hashing embedder configuration, with vector indexing disabled and no embedder injected into the SQLite index. Existing services retain their vector settings.

Local memory uses the registered installation token and project. Automatic recall, writeback, and task tools share the current conversation ID. The legacy HTTP listener uses the configured `user_id` and `session_id`.

`memory.plugin.default_enabled` controls the default for new sessions; existing sessions keep their saved choice. New sessions default to on regardless of legacy memory settings such as `memory.engine: none`. The listener starts independently of this setting. `modes.code.memory.enabled` still controls the separate `ProjectMemoryRail`. In `team.work` and `team.code`, `memory.builtin.provider=jiuwen` selects the plugin route and the session extension switch controls its use. `team.design` and an empty provider retain their original behavior.

After the first Local connection and when the global default model changes, Swarm sends the default model name, endpoint, provider type and credentials to the Local service. Memory encrypts the credentials; explicit Portal overrides retain priority. Incomplete model settings skip synchronization. A synchronization failure keeps the valid memory connection; saving model settings again retries it. Session model selections do not trigger synchronization. Embeddings remain service-managed and are not rebuilt when the chat model changes.

The legacy HTTP listener reads model settings from `memory.builtin.jiuwen.sdk`, with overrides under `plugins.agent-memory-plugin.sdk`. The Swarm template for that listener uses local hashing for embeddings and the default Swarm model when no LLM credentials are configured.

## Tools and Call Flow

| Route | Tool | Main arguments and purpose |
|---|---|---|
| Jiuwen | `agent_memory_coding_memory_read` | `md_filename`, optional `offset/limit`; read `USER.md`, `MEMORY.md` or a dated file |
| Jiuwen | `agent_memory_coding_memory_write` | `content`; extract and classify durable facts, without a topic file path |
| Jiuwen | `agent_memory_coding_memory_edit` | `md_filename/old_text/new_text`; replace a unique match after reading |
| Jiuwen | `agent_memory_coding_memory_search` | `query`, optional `top_k` (default 5, range 1–50); search only the current project |

Normal Jiuwen turns read the user profile and retrieve project memories. Empty results or search failures fall back to reading the project's `MEMORY.md`. The Code plugin mounts on the main Agent only. When both the user message and assistant reply are nonempty, the completed turn queues `sync_turn`. Heartbeat and cron tasks skip this extraction. In Local mode, task-bound turns save task events and unbound turns save ordinary memory. The model can use `agent_memory_continuity_task` to find, view, create, bind, or unbind tasks.

When a Work, Code, or Team memory plugin closes, it waits up to 10 seconds for background writes. It then cancels local tasks and waits for them to exit before closing the provider. Writes accepted by the built-in HTTP service can still finish. New plugin writes to the same memory scope wait for them.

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

Work and Code main agents no longer start the legacy Rail, AutoMemory extraction, or Dreaming. This avoids duplicate writes. If the built-in HTTP listener is offline, the turn continues and the session keeps its memory selection. Goal reattachment does not switch mounted plugins; memory can be reattached on the next ordinary turn. Other plugin load errors are reported. Team members use the same plugin settings and the Team Rail. Team membership operations are skipped while the built-in service is offline rather than using an older store. Turning the plugin off disables Team recall and writeback without starting the native Team memory manager. Independently enabled MCP connectors remain available.

- [Modes](Modes.md)
- [Task Memory](TaskMemory.md)
- [Documentation home](../README.md)

With Jiuwen Team selected, the entry agent does not load project instructions. Coding responders may retain `ProjectMemoryRail`. Switching back to single-agent Code restores entry-level project instructions according to the existing memory switch.
