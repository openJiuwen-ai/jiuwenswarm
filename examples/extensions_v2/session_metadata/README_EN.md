# Session metadata query example

Install and activate the ZIP, then send `/session_metadata` in an existing session. The command calls no-argument `await ops.session.metadata()` and returns `{"session_id":"bound session","metadata":{...}}`. The host supplies SessionContext; the package neither collects identity nor selects another session. No model or ui.render call is involved.

Put manifest.json, extension.py, README.md and README_EN.md at the ZIP root and use the existing AgentServer extension installer. The package subscribes to `server.run_command` (matching session_metadata) and `session.metadata`. The query Handler forwards the unchanged event to the platform default CORE.

The public view has 13 fields: session_id, title, type, mode, work_mode, project_id, created_at, last_message_at, last_user_message_at, message_count, pinned, pin_order and tags. Times are Unix seconds. message_count is the saved message counter, not the user-turn count. Missing tags become []; unavailable, deleted, archived or metadata-less sessions return null. Ownership mismatch, corruption and read failures are errors, not null.

The result is an independent dict/list; local changes do not update metadata.json. Tags are read-only here; use the tag feature for updates. Use dedicated Ops for workspace, model and runtime state. Credentials, delivery targets, checkpoints and raw channel metadata are excluded.

`tests/unit_tests/extensions_v2/test_session_metadata.py` verifies real ZIP installation, Registry/Ops/EventBus round trips and existing platform readers using isolated metadata files. It does not claim live-model or browser evidence.
