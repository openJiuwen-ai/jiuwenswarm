# Replacing a local plugin with a marketplace plugin

When a marketplace package has the same plugin ID as an existing local package, installation first asks for confirmation. Cancel preserves the local package. Replace local version overwrites it with the marketplace package, including local edits, regardless of version ordering.

Replacement is rejected while the previous plugin is executing or closing resources. Retry and confirm again when it is idle. Replacement preserves the plugin ID and experience data outside the package; a failed commit restores the previous package, installation records, and the previous plugin selections in live sessions. Matching display names alone do not authorize replacement.

Ordinary local and built-in plugin installs use existing definitions without querying the marketplace, so they remain available when the marketplace is offline. When a streaming consumer task ends or is cancelled, the host closes any abandoned streams and releases their plugin reservations after resource cleanup finishes.

If a confirmation-required error appears without a dialog, ensure the frontend build is up to date and hard-refresh the browser page.

## Chat mode options

In personal WebSocket sessions, system plugins can add options to the chat mode menu. Select an option to include it with ordinary messages. Each queued message keeps the option selected when you submitted it, even if you change the menu selection later. Sending an individual queued message also includes its option. Plugins may ignore it for messages that supplement a running task. Select Cluster or Agent to return to manual control. Disabled or removed options are omitted from subsequent messages.

## Installing a system plugin from the terminal

Run `jiuwenswarm extension install "<absolute path to ZIP>" --json` in a terminal connected to the running Swarm instance.
Pass the plugin ZIP for a standalone backend or WebUI plugin. For a bundle, pass the complete ZIP once. The CLI reads the member manifests to route the request. Bundles support AgentServer and Gateway members.

A `verification_status` of `SUCCESS` confirms that the host activated the requested version. Check the page separately to verify the UI. If installation reports a conflict, resolve it on the System Plugins page before trying again.

## Uploading a disabled system plugin

A system plugin with `enable=false` in its manifest stays off after upload. You will only see “Enable multiple system plugins” when you turn it on and another system plugin is already enabled. The same rule applies to bundles with all members turned off. Uploading a plugin that starts enabled still prompts for confirmation if another system plugin is already enabled.

## Creating, editing or porting a system plugin

Describe the behavior you want in chat, share an existing system plugin, or provide the name, link or files of a DeepSeek Harness (DSH) plugin to port. WorkSwarm Built-in Capabilities (`workswarm-builtin`) routes all three tasks to `jiuwen-system-plugin-dev`. No separate converter is required.

The agent checks the requested behavior and packages the plugin. If an existing plugin excludes your host version, the agent asks before editing it. Continuing in this case produces an unverified ZIP without installing it.

If you have not specified whether to install the result, the agent asks after packaging. Once a UI change is active, try it and describe any adjustments. The agent reloads the current version during this review. Later upgrades keep the plugin ID and increase the version.
