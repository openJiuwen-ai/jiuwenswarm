# Agent Memory

Recall and capture memories for main Work and Code Agents, with Provider memory tools.
Swarm automatically installs and loads this built-in package. It is hidden from the ordinary plugin list. Automatic memory defaults to on. Set `memory.plugin.default_enabled` for new sessions or use `/memory toggle memory_enabled` in the TUI for a session override.

`turn.start` recalls once, `prompt.compose` injects the cached memory, and a successful
`turn.complete` queues capture. Disable and Worker shutdown wait for accepted writes,
then remove owned tools and close Providers. Subagents, the independent Team flow and
unsupported background turns do not duplicate this plugin's automatic memory.

The first upgrade backs up the old file and switches legacy `sdk` and `http` modes to Worker-managed Local. Keep `memory.builtin.jiuwen.transport_migrated: true` so later mode changes survive restarts. Deployments can enable external HTTP with `JIUWEN_MEMORY_EXTERNAL_ENABLED=true`.
Local requires agent-memory support for `local.swarm.SwarmLocalService`. Setting `managed: true` lets Swarm create or repair its dedicated installation and save user prompts and final answers under the memory policy.
If `home` is omitted, Worker uses `memory/agent-memory` under the workspace. External instances remain under deployment ownership.
Worker-owned services clean up when ownership is released; shutdown verifies both
the instance acknowledgement and actual process exit. On timeout the Worker kills its own surviving LocalServer through the original process handle and waits for exit. Forced termination can lose pending writes.
