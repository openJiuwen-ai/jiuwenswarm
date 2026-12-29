# Memory Portal

Use **Settings → Memory → Memory management** to control only the Portal entry. It is disabled by default.
Memory operations in Work, Code and Team modes retain their existing configuration.
When enabled, open **Memory** from the left navigation or menu. Disabling hides the entry and closes the embedded page;
existing memories are retained.

## Default Personal Edition connection

When the installed JiuwenMemory supports the Portal, it uses the same built-in HTTP listener and store as the memory plugin, even when the legacy built-in mode is set to `sdk`.
The pinned PyPI package `JiuwenMemory==0.2.2` supports the basic Portal but lacks both the Local service and the multimodal model settings API for managed HTTP. Desktop distributions can bundle a different Memory build, so check the capabilities of the installed build.
Displaying the Hashing configuration and activating video and audio models on first save in this mode require a Memory release with the corresponding APIs. See [Coding Memory](CodingMemory.md#configuration) for automatic Local connection and capture consent.
Earlier `0.2.1` builds only supported memory reads and writes through that listener.
No separate memory service, Portal API key configuration, or iframe origin list is needed. The page, assets and API calls use
the Swarm Web same-origin proxy. The browser only needs the Swarm Web address; do not expose or map the Memory loopback port.
The Web service and managed Memory listener must run on the same machine. If the listener is unavailable, the Portal does not fall back to a separate SDK store.
The page shows personal memories permitted by Memory; it does not bypass project or team access rules.
For a Personal Edition Local connection, WorkSwarm issues the local Operator session so the Portal can scan
and connect local Agents. Like other Personal Edition connections, the page uses the Swarm Web same-origin
proxy and initially shows the memory overview. This session is limited to the browser Portal and grants no
local management access to chat Agents.

The following configuration explicitly enables the management page:

```yaml
memory:
  builtin:
    provider: jiuwen
    jiuwen:
      portal:
        enabled: true
```

The switch saves `memory.builtin.jiuwen.portal.enabled`. Disabling hides the entry, unmounts the page
and stops issuing new launch links. Recall, synchronization, tools and session-end extraction remain unchanged.
Saving only this setting does not reload Agents or stop parked teams. Disabling retains the existing Portal instance;
reopening reuses the service and requests a fresh launch link. The Portal does not own the plugin listener. For legacy providers,
connection changes or Swarm shutdown release owned providers; borrowed conversation providers keep running.
Existing browser authorization sessions retain Memory's normal lifetime. Enterprise Edition continues to use its configured provider.

The page obtains a fresh authorized URL on entry or reconnect. URLs are not persisted. Memory owns the inner menus,
data permissions and model management. Swarm does not duplicate these features.

To diagnose shutdown of a Swarm-managed Local service, check `run/swarm-result.json` in the memory home.
A clean exit reports `closed` with an empty `pending` list. After a forced stop, Swarm confirms that the service
has exited, acquires the service lock and verifies the instance identity. If the receipt still says `ready`,
Swarm changes it to `failed` and records the reason. It preserves any `closed` or `failed` receipt and pending
items the service wrote. Swarm removes that instance's `service.json` and `worker-session.json`. Configuration,
stored memory and installation records remain in place. Writes in progress may be incomplete.

In Personal Edition, **Model settings** changes the supported LLMs used by the built-in memory service, not the Swarm chat model.
Saved overrides apply to subsequent model calls and survive restarts. They are stored in Memory's local configuration database,
not written back to Swarm's YAML. Restoring a field removes its override and uses the startup value again.

### Video memory

When Memory reports that video resources are available, the memory repository shows **Video Memory** after **Experience Memory**.
Capability discovery, resource lists, details, covers and clip images use the same Swarm Web same-origin proxy; no separate Memory port needs to be exposed.
Video uploads and media responses are streamed, including range reads. Available operations, upload limits and parsing requirements remain controlled by Memory.
If the service has not enabled video resources, the entry remains hidden; Swarm does not bypass capability or permission checks by forcing it visible.

Submitting a chat attachment in Local mode requires Local service discovery and Portal video uploads. If discovery support is missing, check the bundled Memory build. If the service is unavailable, check the local service and its data directory.

With a compatible Memory release, open **Memory → Settings** to check the embedding model and configure video understanding and audio processing. If the service supports live updates, you can upload videos as soon as both models are configured and enabled. Disabling either pauses new video processing while existing memories remain accessible. After changing the embedding model, restart Memory when prompted. Existing indexes are not rebuilt automatically.

## Optional HTTP deployment

Set `memory.builtin.jiuwen.mode: http` and provide `base_url`, `api_key`, `identity_org` and `identity_user` in the config file.
A nonempty `api_key` takes precedence and is decrypted when possible; decryption failure preserves the original value
for compatibility with existing plaintext settings. A missing or empty value uses `JIUWEN_MEMORY_API_KEY` as plaintext.
Both Swarm and the browser must reach the service. This Portal connection does not change the Personal Edition plugin's own store.
No `http.portal_frame_origins` setting is needed; browser authorization still requires the launch URL issued by Memory.

Saved page-switch changes synchronize both navigation and the visible settings switch across tabs on the same browser origin,
without rebuilding teams or saving the configuration again.

Do not share Portal launch URLs. The iframe sandbox and no-referrer policy do not replace server-side clickjacking protection.
Deployments requiring an embedding restriction should set CSP `frame-ancestors` on the Memory server or reverse proxy,
allowing only trusted Swarm origins.

Saving the page switch does not wait for Portal initialization. Connection changes wait at most one second for the service lock.
If that wait times out, normal configuration reload continues; the next Portal open or reconnect reconciles the latest settings.

## Network waits and errors

A Portal endpoint registration failure does not stop a healthy Memory service. After resolving file permissions
or contention, open the memory page or click Reconnect to retry registration without restarting Memory.

Opening a launch link retains the 45-second frontend limit. The proxy allows 5 seconds to connect to Memory,
30 seconds of network wait for pages and bootstrap, and 300 seconds for Portal business APIs. These are not end-to-end deadlines.
A stopped service returns 503, a connection failure 502, and a network timeout 504. Upstream business and authorization errors
retain their original status. Writes are never retried automatically: refresh and check the result before resubmitting.
Clipboard writes in the same-origin embedded Portal prefer the browser Clipboard API. If unavailable or denied,
Swarm falls back to selecting and copying text in the Portal document, including detail dialogs on plain HTTP.
If both methods fail, the page asks for manual copying. This compatibility layer does not run in cross-origin
standalone Portals or grant clipboard read access.

For a separate Vite development frontend, keep a Python Web service running with the same `JIUWENSWARM_DATA_DIR`
and set `JIUWENSWARM_PORTAL_WEB_TARGET` to its address, for example `http://127.0.0.1:6273`. Run Vite on a different port.
The target is Swarm Web, not the Memory listener. Production Web and desktop launches do not need this development variable.

### Local Agent initialization failures

If several clients cannot initialize or list the read and write tools, inspect the Memory data directory:
`%LOCALAPPDATA%/jiuwen-memory` on Windows, `~/.jiuwen-memory` elsewhere, or the explicit `JIUWEN_MEMORY_HOME`.
Its `run/interpreter` file selects the program used for both the service and client MCP bridges.
Starting Swarm from source does not automatically replace a running desktop Memory service or overwrite this path.

Upgrade an old desktop bundle if it is missing `jiuwen_memory_adapter.continuity.mcp`.
To switch to a source environment, keep the Memory data directory and migrate clients that need a new interpreter
in this order:

1. Back up `run/interpreter` and the client's connection configuration. Record the project, capture and hook settings,
   and close the target client.
2. Keep the original `run/interpreter` value and disconnect the target client in the Memory Portal. Confirm its managed
   configuration was removed. Resolve any edited configuration or cleanup failure before continuing. If the interpreter
   path was already changed, restore its original value from the backup before disconnecting.
3. Stop the local Memory service and replace `run/interpreter` with the absolute path to a virtual environment's Python
   with JiuwenMemory installed.
4. Restart Memory and Swarm, reopen the memory page, reconnect the target client with its original settings,
   then start the client to load the new configuration.

Changing the path alone does not replace a running service. Reconnecting Codex or Hermes after changing the path while
keeping its installation record can still cause a configuration conflict: recovery for removed installations does not
apply to the same installation ID while its directory still exists.
Existing memory data does not need to be deleted or initialized again.

If a connected client has no **Import history** button, check that the installed JiuwenMemory package includes
history import for a Local Operator Portal. Running Swarm from source still uses the package installed in its
virtual environment; pulling the Memory source alone does not update that package. Run `uv sync` in the Swarm repository
after updating the dependency. If a local editable override points to the adjacent `../agent-memory` checkout,
update that source directory as well. Restart Memory and Swarm, then reopen the memory page.
Import also requires a Portal bound to a valid Swarm
installation; an independent management page without a target installation does not offer history import.
