# Agent Memory

Recall and capture memories for main Work and Code Agents, with Provider memory tools.
Swarm automatically installs and loads this built-in package. It is hidden from the ordinary plugin list. Automatic memory defaults to on. Set `memory.plugin.default_enabled` for new sessions or use `/memory toggle memory_enabled` in the TUI for a session override.

`turn.start` recalls once, `prompt.compose` injects the cached memory, and a successful
`turn.complete` queues capture. Disable and Worker shutdown wait for accepted writes,
then remove owned tools and close Providers. Subagents, the independent Team flow and
unsupported background turns do not duplicate this plugin's automatic memory.

Existing built-in or external HTTP configuration remains the default. A separate
LocalService uses `memory.builtin.jiuwen.mode: local` and requires the updated
agent-memory Local Hook and ownership APIs. Set `home` and `managed: true` to let
the Worker start its dedicated instance. Enabling memory authorizes first-time setup of the Swarm-owned Local installation and automatic capture; no extra setting is required. External instances are never adopted or stopped.
Worker-owned services clean up when ownership is released; shutdown verifies both
the instance acknowledgement and actual process exit. On timeout the Worker kills its own surviving LocalServer through the original process handle and waits for exit. Forced termination can lose pending writes.
