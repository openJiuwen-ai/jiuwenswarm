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
