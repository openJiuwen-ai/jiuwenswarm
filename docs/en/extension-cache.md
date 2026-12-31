# Extension metadata and on-demand MCP connections

## Local extension metadata

Personal workers reuse parsed local skill headers, plugin manifests, expert version cards and small team templates by default. Each process keeps its own bounded cache. A restart clears it. Sessions still apply their own selection, language and permissions. Messages, live agents and connections are never part of the cache.

Each lookup checks readability, file identity, modification and change times, and size. Team templates also track nested members. A result is published only if the source is unchanged across the read. Limits are 512 entries and 16 MiB of source data. Files or bundles larger than 1 MiB, bundles with links and packages with more than 128 entries bypass caching. Core still scans skill directories. Restricted filesystems, remote sandboxes and enterprise deployments retain the original skill reader.

## Trying on-demand MCP connections

Registration is unchanged by default. Before starting the personal server, list trusted connector names in the environment and restart. For example, in PowerShell run

```powershell
$env:JIUWENSWARM_MCP_ON_DEMAND = "calendar,notes"
```

This applies to built-in Web single agents with standard progressive tool search. Teams, enterprise, alternative search implementations, dynamic tokens and managed OAuth retain their regular flow.

- The session switch determines availability. Explicit connection checks, background prewarming and parallel registration remain available.
- Successful discovery stores the connector configuration digest, timestamp, tool names, descriptions and argument schemas under the profile's `mcp_discovery` directory. Filenames are hashes of connector names. Service-provided examples and defaults may contain sensitive information. Enable only for trusted servers.
- On a hit, search can return argument schemas immediately. The first call claims a warm connection or connects. Core still checks live cards and permissions. A changed schema requires a new search.
- With missing, invalid, mismatched or expired data (24 hours), the model sees the selected service and can search for the exact `mcp_<server>` name. That search waits for discovery. Remote changes alone may leave old descriptions visible until successful discovery or expiry.
- First use can still incur startup latency. Deselecting removes availability on the next turn. Earlier tool calls may remain in history. Other sessions and background warmup manage their own connections.

## Rollback

Unset `JIUWENSWARM_MCP_ON_DEMAND` and restart to restore eager registration. Independently set `JIUWENSWARM_EXTENSION_CACHE=0` and restart to disable in-memory metadata reuse. Apply both to disable both features. Existing MCP definition files remain on disk.
