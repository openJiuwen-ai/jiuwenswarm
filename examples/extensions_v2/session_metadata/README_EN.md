# Session properties example

Place `manifest.json`, `extension.py` and both README files at the root of a ZIP archive. Install and enable the package through AgentServer extension management. Send `/session_metadata` in the current session.

The command handler calls four zero-argument Ops. `id()` reads the bound session ID. `metadata()` triggers `session.metadata` and the sample query handler calls `next_handler(event)` to obtain the public fields. `surfaces()` lists attached surface types. `version()` returns the host version.

1. Run the command in A. Check that `session_id` matches `metadata.session_id`. An attached Web view reports `desktop`.
2. Switch to B and verify its own ID and tags. Switch back to A. With the session tags example installed, try `/session_tag add review` in A and remove it with `/session_tag remove review` after the test.
3. Missing stored metadata yields `null`. No attached surfaces yields `[]`. Hosts without a build date omit `version.builtAt`.
4. If another plugin denies the query, the command returns `{"error":"DENIED"}`. If the read fails or a field is malformed, it returns `{"error":"METADATA_UNAVAILABLE"}`. The plugin handles both cases without sending the command to the model.

`metadata` contains 24 standard public fields. In addition to the title and tags, it includes the saved channel, project directory, model settings, team and template, round ID, status, persistence option and scheduled task ID. An unset `model_mode` is `null`.

The command also returns `metadata.extension_data` when the session has saved extension fields. For example, install the [session creation example](../session_create/README_EN.md), create a session and run `/session_metadata` to see `pending` in `extension_data.review_stage`. Check plugin data and local paths in `project_dir` before sharing the output.

The default query reads saved metadata without querying history, Git or the live session runtime. Use `ops.session.cwd()` for the current working directory, `ops.session.model()` for the effective model, `ops.session.turns()` for committed user turns and `ops.session.state()` for live state.

Changes to the returned copy stay local. See the [session properties contract](../../../.agents/agent-docs/specs/jiuwenswarm/extensions_v2/S_27_session-metadata.md).
