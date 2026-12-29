# Replacing a local plugin with a marketplace plugin

When a marketplace package has the same plugin ID as an existing local package, installation first asks for confirmation. Cancel preserves the local package. Replace local version overwrites it with the marketplace package, including local edits, regardless of version ordering.

Replacement is rejected while the previous plugin is executing or closing resources. Retry and confirm again when it is idle. Replacement preserves the plugin ID and experience data outside the package; a failed commit restores the previous package, installation records, and the previous plugin selections in live sessions. Matching display names alone do not authorize replacement.

Ordinary local and built-in plugin installs use existing definitions without querying the marketplace, so they remain available when the marketplace is offline. When a streaming consumer task ends or is cancelled, the host closes any abandoned streams and releases their plugin reservations after resource cleanup finishes.

If a confirmation-required error appears without a dialog, ensure the frontend build is up to date and hard-refresh the browser page.

## Installing a system plugin from the terminal

Run `jiuwenswarm extension install "<absolute path to ZIP>" --json` in a terminal connected to the running Swarm instance.
Pass the plugin ZIP for a standalone backend or WebUI plugin. For a bundle, pass the complete ZIP once. The CLI reads the member manifests to route the request. Bundles support AgentServer and Gateway members.

A `verification_status` of `SUCCESS` confirms that the host activated the requested version. Check the page separately to verify the UI. If installation reports a conflict, resolve it on the System Plugins page before trying again.

## Resolving a system plugin dependency cycle

New system plugins start enabled by default. The workspace stores each switch in the installation record. Changing the legacy `enable` field in a ZIP file does not change an installed plugin's switch.

If a chart needs a statistics plugin that also needs the chart, changing the order cannot help. Use versions that fix the dependency cycle.

- When both plugins try to start, the dialog shows the cycle and lists other affected plugins separately. The disable button shows how many plugins will be turned off together. Their files stay installed.
- If both are off and you try to enable the chart, the dialog shows both plugins. You can keep the chart off or uninstall it. The statistics plugin stays off.
- To remove selected versions, choose **Select to uninstall**, check the items and confirm. Other affected plugins are disabled. Selecting a bundle member removes the entire bundle version shown. For a pending upload, this cancels installation of that version.
- If you disable or uninstall a conflicting Gateway plugin version, an older version that is already running keeps running. An older version on standby stays off.

The dialog returns when you reopen the page until the conflict is resolved.

## Creating, editing or porting a system plugin

Describe the behavior you want in chat, share an existing system plugin, or provide the name, link or files of a DeepSeek Harness (DSH) plugin to port. WorkSwarm Built-in Capabilities (`workswarm-builtin`) routes all three tasks to `jiuwen-system-plugin-dev`. No separate converter is required.

The agent checks the requested behavior and packages the plugin. If an existing plugin excludes your host version, the agent asks before editing it. Continuing in this case produces an unverified ZIP without installing it.

If you have not specified whether to install the result, the agent asks after packaging. Once a UI change is active, try it and describe any adjustments. The agent reloads the current version during this review. Later upgrades keep the plugin ID and increase the version.
