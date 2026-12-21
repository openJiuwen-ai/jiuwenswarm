# Session properties example

Place `manifest.json`, `extension.py` and both README files at the root of a ZIP archive. Install and enable the package through AgentServer extension management. Send `/session_metadata` in the current session.

The command handler calls four zero-argument Ops. `id()` reads the bound session ID. `metadata()` triggers `session.metadata` and the sample query handler calls `next_handler(event)` to obtain the public fields. `surfaces()` lists attached surface types. `version()` returns the host version.

1. Run the command in A. Check that `session_id` matches `metadata.session_id`. An attached Web view reports `desktop`.
2. Switch to B and verify its own ID and tags. Switch back to A. With the session tags example installed, try `/session_tag add review` in A and remove it with `/session_tag remove review` after the test.
3. Missing stored metadata yields `null`. No attached surfaces yields `[]`. Hosts without a build date omit `version.builtAt`.
4. If another plugin denies the query, the command returns `{"error":"DENIED"}`. If the read fails or a field is malformed, it returns `{"error":"METADATA_UNAVAILABLE"}`. The plugin handles both cases without sending the command to the model.

Changes to the returned copy stay local. See the [session properties contract](../../../.agents/agent-docs/specs/jiuwenswarm/extensions_v2/S_27_session-metadata.md).
