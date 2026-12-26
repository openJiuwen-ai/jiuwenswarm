# Agent Memory

Recall and capture memories for main Work and Code Agents, with Provider memory tools.
Swarm automatically installs and loads this built-in package. It is hidden from the ordinary plugin list. Automatic memory defaults to on. Set `memory.plugin.default_enabled` for new sessions or use `/memory toggle memory_enabled` in the TUI for a session override.

`turn.start` recalls once, `prompt.compose` injects the cached memory, and a successful
`turn.complete` queues capture. Disable and Worker shutdown wait for accepted writes,
then remove owned tools and close Providers. Subagents, the independent Team flow and
unsupported background turns do not duplicate this plugin's automatic memory.

Personal installations use the built-in HTTP listener by default. Deployments can configure an external HTTP service.
