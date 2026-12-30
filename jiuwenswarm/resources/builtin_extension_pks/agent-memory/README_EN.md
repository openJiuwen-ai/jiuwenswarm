# Agent Memory

### When memory is active

The built-in plugin is enabled by default. Use **Extensions → My Extensions → Plugins** to turn it on or off for the whole app. The choice persists after restart. When the plugin is off, the managed Portal is offline. Saved memories are available again after you turn it back on. When the plugin is on, each session follows its own setting or the default if no choice has been saved. In the TUI, use `/memory toggle memory_enabled` to change the current session.

### How each turn uses memory

1. **At the start of the turn** (`turn.start`), the plugin looks for memories relevant to the current input. It reuses those results when composing the model prompt (`prompt.compose`).
2. **During the turn**, agents can use memory tools to search or save information. Team leaders and members can use memory within their permissions.
3. **After a successful turn** (`turn.complete`), the plugin extracts and saves reusable information in the background. The Portal shows information once extraction and writing succeed, which may take a moment after the reply. Interrupted or failed turns skip automatic capture.

### Memory service

For personal installations, turning the plugin on starts the built-in memory service. At Worker startup, an enabled service is warmed asynchronously without delaying Worker readiness; the first memory request or managed Portal reuses that preparation. Turning the plugin off or exiting the Worker drains accepted writes and stops the service and any child process owned by Swarm. Deployments manage their own external services.

The first upgrade backs up the old file and switches legacy `sdk` and `http` modes to Worker-managed Local. Keep `memory.builtin.jiuwen.transport_migrated: true` so later mode changes survive restarts. Deployments can enable external HTTP with `JIUWEN_MEMORY_EXTERNAL_ENABLED=true`.
Local requires agent-memory support for `local.swarm.SwarmLocalService`. Setting `managed: true` lets Swarm create or repair its dedicated installation and save user prompts and final answers under the memory policy.
If `home` is omitted, Worker uses `memory/agent-memory` under the workspace. External instances remain under deployment ownership.
Worker-owned services clean up when ownership is released; shutdown verifies both
the instance acknowledgement and actual process exit. On timeout the Worker kills its own surviving LocalServer through the original process handle and waits for exit. Forced termination can lose pending writes.
