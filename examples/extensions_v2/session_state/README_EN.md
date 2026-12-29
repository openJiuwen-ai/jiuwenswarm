# Session state query example

The package subscribes to the existing `server.run_command` event for `/session_state`
and calls `await ops.session.state()`. The host supplies the bound SessionContext;
the package does not collect context, pass a session ID, create a bus, or start an Agent.
Its `session.state` USER handler obtains the default result through `next_handler`,
without calling the same Ops recursively.

ZIP `manifest.json`, `extension.py`, `README.md`, and `README_EN.md` at the archive
root and install it on AgentServer using the existing `extensions.v2.install` entry.
Source examples are not automatically installed at Worker startup. Enter
`/session_state` in the target Session to receive JSON. The host state reader must
be assembled.

The host must bind trusted `channel_id` and `user_id` consistently with the Session
record. Each field must match when present; omission is compatible only when both
sides omit that field. One-sided omission raises `STATE_ACCESS_DENIED`; the plugin
must not invent identities. A Runtime owned by a replaced manager raises
`STATE_UNAVAILABLE`, without rebuilding it as a query side effect.
Native unary/stream requests bind identity from the host-validated request envelope;
commands inherit that scope and usage notifications copy matching identity before
dispatch. Identity is not supplied through command arguments.

When a query raises `SessionQueryError`, `/session_state` returns only the error
code, such as `{"error":"STATE_ACCESS_DENIED"}`. An explicit denial by a query
handler returns `{"error":"DENIED"}`. The plugin handles both errors without
calling the native command. The response omits session state and the denial reason.

A successful query can return the following snapshot.

```json
{"session_id":"session-a","loaded":true,"generation":1,"state":"ready","executions":[]}
```

An existing unloaded Session returns `loaded=false`, null generation/state, and
an empty executions array. An absent Session returns null. `active` includes queued,
running or waiting work; inspect executions for details. The command itself may
also be a host-tracked execution. Results are point-in-time views, not automatic
change notifications. Reading does not change runtime state or render UI.

Unit acceptance: `tests/unit_tests/extensions_v2/test_session_state.py`. Live-service
acceptance requires installation and invocation through the actual command entry.
